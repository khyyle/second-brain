"""Parse one input privately. Publish its Markdown and sidecars together in the vault."""

from __future__ import annotations

import logging
import os
import shutil
from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack, nullcontext
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

from django.db import transaction
from django.db.models import Case, Q, QuerySet, Value, When
from django.utils import timezone

from second_brain.apps.ingestion.services.file_imports import drop_path
from second_brain.apps.ingestion.services.source_manifest import Manifest, managed_imports
from second_brain.apps.ingestion.services.source_staging import source_name
from second_brain.apps.ingestion.services.triage.skipped import unconfirmed_skips
from second_brain.apps.library.errors import LibraryError
from second_brain.apps.library.models import Source, TriageDecision
from second_brain.apps.library.services.source_files import (
    checked_path,
    reversible_moves,
    source_locations,
)
from second_brain.django_config.vault_storage import vault_lock
from second_brain.errors import CRASH_REASON, SecondBrainError
from second_brain.file_hashing import hash_file
from second_brain.pipeline_config import PipelineConfig

logger = logging.getLogger(__name__)

# Only single-output text files bypass the serial PDF and chat export queue.
IngestLane = Literal["lightweight", "standard"]
_TEXT_SUFFIXES = (".md", ".txt", ".tex")
# Match any text suffix. The standard lane excludes this same set of files.
_LIGHTWEIGHT_FILES = Q()
for _suffix in _TEXT_SUFFIXES:
    _LIGHTWEIGHT_FILES |= Q(file_path__iendswith=_suffix)


@dataclass(frozen=True)
class _Parsed:
    # Exports have many markdown files; the manifest historically names the last one.
    markdown: list[Path]
    lane: str
    content_hash: str | None = None


def _parse(path: Path, output: Path, config: PipelineConfig, source_type: str) -> _Parsed:
    suffix = path.suffix.lower()
    if suffix == ".json":
        from second_brain.apps.ingestion.services.parsing.chatgpt_parser import (
            process_chatgpt_export,
        )

        return _Parsed(process_chatgpt_export(path, output), "passthrough")
    if suffix in _TEXT_SUFFIXES:
        from second_brain.apps.ingestion.services.parsing.text_handler import process_text_file

        return _Parsed([process_text_file(path, output)], "passthrough")
    if suffix == ".pdf":
        from second_brain.apps.ingestion.services.parsing.pdf_handler import process_pdf_sync

        source = config.sources.get(source_type)
        force_lane = source.force_parse_lane if source else None
        pdf = process_pdf_sync(path, output, config, force_lane=force_lane, manifest=Manifest())
        return _Parsed([pdf.md_path], force_lane or "auto", pdf.content_hash)
    raise SecondBrainError(f"Unsupported file type: {suffix}.")


def _publish(parsed: _Parsed, stage: Path, lane: str, vault: Path, undo: ExitStack) -> str:
    """Publish only checked parser outputs, saving prior files for transaction rollback."""
    skipped_paths = set(
        TriageDecision.objects.filter(
            decision="skip", raw_path__startswith=f"{lane}/"
        ).values_list("raw_path", flat=True)
    )
    # An export can list the same output more than once. Move each staged file only once.
    for md in dict.fromkeys(parsed.markdown):
        if md.parent != stage or md.suffix != ".md" or Path(lane).name != lane:
            raise SecondBrainError("The parser produced an invalid output path.")
        relative = f"{lane}/{md.name}"
        active, skipped = source_locations(vault, relative)
        held = skipped.exists() or relative in skipped_paths
        if held and active.exists():
            # Repair an older re-import that resurfaced a previously skipped chat.
            previous_active = stage.parent / "resurfaced" / md.name
            previous_active.parent.mkdir(exist_ok=True)
            active.replace(previous_active)
            undo.callback(previous_active.replace, active)
        # Triage moves only Markdown; sidecars retain their normal diagnostic location.
        sidecar = md.with_suffix(".json")
        destinations = (
            skipped if held else active,
            checked_path(vault, "raw", lane, sidecar.name),
        )
        for file, dest in zip((md, sidecar), destinations, strict=True):
            checked_path(vault, str(file.relative_to(vault)))
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                # Keep the old inode available for rollback without ever hiding the live file.
                previous = stage.parent / file.name
                previous.hardlink_to(dest)
                undo.callback(previous.replace, dest)
            else:
                undo.callback(dest.unlink, missing_ok=True)
            file.replace(dest)
    return f"{lane}/{parsed.markdown[-1].name}"


def _scratch(vault: Path) -> Path:
    directory = checked_path(vault, ".backend", "parser-output", ".stage").parent
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


def recover_files(vault: Path, *, respawn: bool) -> None:
    """Recover interrupted parses, restore unconfirmed skips and remove scratch files.

    Parameters
    ----------
    vault: Path
        Vault containing the raw sources and parse attempts.
    respawn: bool
        On a supervisor restart, fail the interrupted standard input to prevent
        a crash loop. Retry any text file interrupted alongside it. A lone
        interrupted file fails on respawn; a clean restart requeues everything.

    Notes
    -----
    Recovery needs exclusive access to the ingestion queue because it treats
    every in-progress parse as abandoned.
    """
    with vault_lock("imports"), transaction.atomic():
        interrupted = managed_imports().filter(status="processing")
        if respawn and interrupted.exclude(_LIGHTWEIGHT_FILES).exists():
            interrupted.filter(_LIGHTWEIGHT_FILES).update(
                status="pending", error=None, updated_at=timezone.now()
            )
        interrupted.update(
            status="failed" if respawn else "pending",
            error="The parser stopped unexpectedly while reading this file." if respawn else None,
            updated_at=timezone.now(),
        )
    with vault_lock("raw-sources"):
        for rel in unconfirmed_skips(vault / "raw"):
            try:
                active, skipped = source_locations(vault, rel)
                with reversible_moves() as files:
                    files.move(skipped, active)
            except (OSError, LibraryError) as exc:
                logger.warning("Could not restore interrupted skip for %s: %s", rel, exc)
    # A crash can bypass TemporaryDirectory cleanup. With both lanes stopped,
    # only abandoned attempts remain. Leave symlinks and unrelated files alone.
    for stage in _scratch(vault).glob("attempt-*"):
        if not stage.is_symlink() and stage.is_dir():
            shutil.rmtree(stage)


def _conflicts_with_active_parse(row: Source) -> bool:
    """Serialize identical inputs and direct drops that can publish to the same path."""
    path = Path(row.pk)
    for active in managed_imports().filter(status="processing"):
        # Deduplication can only reuse the other lane's output after it publishes.
        if active.sha256 == row.sha256:
            return True
        other = Path(active.pk)
        # An export's conversation names aren't known until it finishes parsing.
        if path.suffix.lower() == ".json" and active.source_type == "chatgpt":
            return True
        if other.suffix.lower() == ".json" and row.source_type == "chatgpt":
            return True
        if row.source_type == active.source_type and path.stem.casefold() == other.stem.casefold():
            return True
    return False


def _claim_next(lane: IngestLane | None = None) -> Source | None:
    """Claim the head of the lane unless it conflicts with an in-flight file."""
    # SQLite's IMMEDIATE transaction keeps the conflict check and claim together.
    with transaction.atomic():
        pending = managed_imports().filter(status="pending")
        if lane == "lightweight":
            pending = pending.filter(_LIGHTWEIGHT_FILES).order_by("updated_at", "pk")
        else:
            if lane == "standard":
                pending = pending.exclude(_LIGHTWEIGHT_FILES)
            priority = Case(
                When(file_path__iendswith=".json", then=Value(0)),
                When(_LIGHTWEIGHT_FILES, then=Value(1)),
                default=Value(2),
            )
            pending = pending.order_by(priority, "updated_at", "pk")
        row = pending.first()
        if row is None or _conflicts_with_active_parse(row):
            return None
        row.updated_at = timezone.now()
        claimed = pending.filter(pk=row.pk).update(
            status="processing", error=None, updated_at=row.updated_at
        )
        return row if claimed else None


_Version = tuple[int, int, int, int, int]


def _version(path: Path) -> _Version:
    stat = path.lstat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _current_input(
    row: Source, claim: QuerySet, before: _Version | None = None
) -> _Version | None:
    """Return the current file version if it still matches the claim, else None.

    Requeue changed inputs and mark missing or unreadable inputs as failed.
    The imports lock protects the claim check and update from other import operations.
    """
    if not claim.exists():
        return None
    try:
        path = drop_path(row.pk)
        version = _version(path)
        current_hash = hash_file(path)
        if _version(drop_path(row.pk)) != version:
            # A direct writer raced the hash. Never treat those bytes as a stable version.
            claim.update(status="pending", error=None, updated_at=timezone.now())
        elif row.sha256 == current_hash and (before is None or before == version):
            return version
        else:
            claim.update(
                status="pending", sha256=current_hash, error=None, updated_at=timezone.now()
            )
        return None
    except FileNotFoundError:
        reason = "The queued file is no longer available."
    except SecondBrainError as exc:
        reason = exc.reason
    except OSError:
        logger.exception("Could not read queued file %s", row.pk)
        reason = "The queued file could not be read."
    claim.update(status="failed", error=reason, updated_at=timezone.now())
    return None


def _duplicate_output(row: Source, config: PipelineConfig) -> str | None:
    outputs = Source.objects.filter(status="complete", sha256=row.sha256).values_list(
        "raw_output", flat=True
    )
    for output in outputs:
        if output and any(path.exists() for path in source_locations(config.data_dir, output)):
            return output
    return None


def _discard_consumed(path: Path, version: _Version, config: PipelineConfig) -> None:
    # Application writers use imports; Finder doesn't. A stat followed by unlink(path)
    # could delete a replacement. Capture the directory entry before deciding to unlink.
    try:
        if _version(drop_path(str(path))) != version:
            return
        captured = checked_path(config.data_dir, ".trash", uuid4().hex, path.name)
        captured.parent.mkdir(parents=True)
        path.rename(captured)
        # Rename itself can advance ctime; inode, size and mtime survive the move.
        if _version(captured)[:-1] != version[:-1]:
            # Never overwrite a second replacement. If the slot is occupied or restoring
            # fails, the first replacement remains recoverable from the ordinary trash.
            os.link(captured, path, follow_symlinks=False)
        captured.unlink()
        captured.parent.rmdir()
    except (OSError, SecondBrainError) as exc:
        logger.warning("Could not finish cleaning up consumed drop %s: %s", path, exc)


def process_next_file(
    config: PipelineConfig,
    *,
    on_publish: Callable[[], None] | None = None,
    parse_context: Callable[[], AbstractContextManager] = nullcontext,
    lane: IngestLane | None = None,
) -> bool:
    """Claim and attempt one pending drop; return False only when no work was claimed.

    Parameters
    ----------
    config: PipelineConfig
        Vault and current parser preferences.
    on_publish: Callable | None
        Callback invoked after publishing a file in a configured triage lane.
    parse_context: Callable
        Factory for a context manager that wraps parsing only. Publication
        and database updates happen outside this context.
    lane: IngestLane | None
        Restrict claims to one worker lane, or drain all file types in priority order.
    """
    row = _claim_next(lane)
    if row is None:
        return False
    path = Path(row.pk)
    claim = Source.objects.filter(
        pk=row.pk, status="processing", sha256=row.sha256, updated_at=row.updated_at
    )
    before = None
    try:
        with vault_lock("imports"):
            before = _current_input(row, claim)
            if before is None:
                return True
            with vault_lock("raw-sources"):
                if duplicate := _duplicate_output(row, config):
                    if _version(drop_path(row.pk)) != before:
                        claim.update(status="pending", updated_at=timezone.now())
                        return True
                    claim.update(
                        status="duplicate", raw_output=duplicate, updated_at=timezone.now()
                    )
                    _discard_consumed(path, before, config)
                    return True

        output_lane = "chatgpt" if path.suffix.lower() == ".json" else source_name(path, config)
        # Private output lets both lanes parse concurrently without holding the imports lock.
        with TemporaryDirectory(prefix="attempt-", dir=_scratch(config.data_dir)) as temp:
            stage = Path(temp) / "output"
            with parse_context():
                parsed = _parse(path, stage, config, row.source_type)
            # The drop may have been replaced while we parsed. Check again before publishing.
            with vault_lock("imports"), vault_lock("raw-sources"):
                if _current_input(row, claim, before) is None:
                    return True
                with ExitStack() as undo:
                    with transaction.atomic(durable=True):
                        output = _publish(parsed, stage, output_lane, config.data_dir, undo)
                        # A large export can take time to publish. Finder writers do not
                        # acquire our locks: roll back if the input changed during the moves.
                        if _version(drop_path(row.pk)) != before:
                            raise SecondBrainError("The input changed during publication.")
                        committed = claim.update(
                            status="complete",
                            raw_output=output,
                            parse_lane=parsed.lane,
                            content_hash=parsed.content_hash,
                            updated_at=timezone.now(),
                        )
                        if not committed:
                            raise SecondBrainError("The input was replaced during publication.")
                    undo.pop_all()
                _discard_consumed(path, before, config)
    except SecondBrainError as exc:
        reason = exc.reason
    except Exception:
        logger.exception("Failed to ingest %s", path)
        reason = CRASH_REASON
    else:
        if on_publish is not None and output_lane in config.triage.sources:
            on_publish()
        return True
    with vault_lock("imports"):
        if _current_input(row, claim, before) is not None:
            claim.update(status="failed", error=reason, updated_at=timezone.now())
    return True
