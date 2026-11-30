"""Parse one input privately. Publish its Markdown and sidecars together in the vault."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from django.db import transaction

from second_brain.apps.ingestion.services.source_manifest import Manifest
from second_brain.apps.ingestion.services.source_staging import remove_drop_copy, source_name
from second_brain.apps.jobs.outcomes import CRASH_REASON
from second_brain.apps.library.services.source_files import (
    FileMoves,
    checked_path,
    reversible_moves,
    validate_raw_path,
)
from second_brain.errors import SecondBrainError
from second_brain.pipeline_config import PipelineConfig

logger = logging.getLogger(__name__)
_TEXT_SUFFIXES = (".md", ".txt", ".tex")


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


def _publish(parsed: _Parsed, stage: Path, lane: str, vault: Path, moves: FileMoves) -> str:
    """Publish only checked parser outputs, saving prior files for transaction rollback."""
    for md in dict.fromkeys(parsed.markdown):
        if md.parent != stage or md.suffix != ".md" or Path(lane).name != lane:
            raise SecondBrainError("The parser produced an invalid output path.")
        validate_raw_path(f"{lane}/{md.name}")
        for file in (md, md.with_suffix(".json")):
            checked_path(stage, file.name)
            dest = checked_path(vault, "raw", lane, file.name)
            if dest.exists():
                moves.move(dest, stage.parent / "previous" / file.name)
            moves.move(file, dest)
    return f"{lane}/{parsed.markdown[-1].name}"


def ingest_file(
    file_path: Path, config: PipelineConfig, manifest: Manifest, source_type: str | None = None
) -> bool:
    """Parse a single selected file, recording a user-readable error on failure."""
    if not file_path.is_file():
        return False
    name = source_type or source_name(file_path, config)
    manifest.mark_processing(file_path, name)
    lane = "chatgpt" if file_path.suffix.lower() == ".json" else name
    try:
        with TemporaryDirectory(prefix=".parse-", dir=config.data_dir) as temp:
            stage = Path(temp) / "output"
            parsed = _parse(file_path, stage, config, name)
            with reversible_moves() as moves, transaction.atomic():
                output = _publish(parsed, stage, lane, config.data_dir, moves)
                manifest.mark_complete(file_path, parsed.lane, output, parsed.content_hash)
    except SecondBrainError as exc:
        manifest.mark_failed(file_path, exc.reason)
        return False
    except Exception:
        logger.exception("Failed to ingest %s", file_path)
        manifest.mark_failed(file_path, CRASH_REASON)
        return False
    remove_drop_copy(file_path, config)
    return True
