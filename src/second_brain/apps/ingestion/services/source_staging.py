"""Stage external files in drops/ and record which originals the copies came from."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from second_brain.apps.ingestion.services.source_manifest import (
    Manifest,
    ManifestEntry,
    raw_output_exists,
)
from second_brain.apps.library.services.source_files import checked_path, reversible_moves
from second_brain.django_config.errors import ConflictError, ServiceError
from second_brain.file_hashing import hash_file
from second_brain.pipeline_config import PipelineConfig

logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = {".pdf", ".md", ".txt", ".tex", ".json"}


def source_name(file_path: Path, config: PipelineConfig) -> str:
    """Find the source lane for a queued copy or watched original.

    Parameters
    ----------
    file_path: Path
        Absolute input path.
    config: PipelineConfig
        Vault location and registered source folders.

    Returns
    -------
    str
        Source name, falling back to the documents lane for explicit imports.
    """
    if file_path.is_relative_to(config.drops_dir):
        parts = file_path.relative_to(config.drops_dir).parts
        if len(parts) > 1:
            return parts[0]
    for name, source in config.sources.items():
        if file_path.is_relative_to(source.path):
            return name
    return "documents"


def remove_drop_copy(file_path: Path, config: PipelineConfig) -> None:
    """Remove a processed or duplicate copy; leave originals outside drops/ alone."""
    try:
        file_path.relative_to(config.drops_dir)
    except ValueError:
        return
    try:
        file_path.unlink()
    except OSError as exc:
        logger.warning("Could not remove drop copy %s: %s", file_path, exc)


def stage_source_copy(
    origin: Path,
    name: str,
    config: PipelineConfig,
    manifest: Manifest,
    *,
    explicit: bool = False,
) -> Path:
    """Copy a new or changed source version into drops/.

    Parameters
    ----------
    origin: Path
        Absolute original path outside the drop queue.
    name: str
        Source lane and parsing profile.
    config: PipelineConfig
        Vault paths.
    manifest: Manifest
        Ingestion records linking copies to their originals.
    explicit: bool
        An upload or Retry can replace a removed, failed, or in-flight version.

    Returns
    -------
    Path
        Path of the tracked input. Caller holds the imports lock from selection
        of the copy name through recording the new version.
    """
    if not origin.is_absolute() or origin.resolve() != origin or not origin.is_file():
        raise ServiceError("The original is no longer a regular file at its selected path.")
    before = origin.stat()
    previous = manifest.get_origin_copy(origin)
    if previous is not None:
        name = previous.source_type
        checked_path(
            config.data_dir, "drops", str(Path(previous.file_path).relative_to(config.drops_dir))
        )
    if previous is not None and previous.origin_sha256 == hash_file(origin):
        if previous.status in ("failed", "removed", "processing") and not explicit:
            return Path(previous.file_path)
        if previous.status == "pending" and Path(previous.file_path).is_file():
            return Path(previous.file_path)
        if previous.status in ("complete", "duplicate") and raw_output_exists(
            config.raw_dir, previous.raw_output_path
        ):
            return Path(previous.file_path)
    legacy = manifest.get_entry(origin)
    if (
        previous is None
        and legacy is not None
        and legacy.status in ("complete", "duplicate")
        and not explicit
        and not manifest.needs_processing(origin, config.raw_dir)
    ):
        return origin

    destination = (
        Path(previous.file_path)
        if previous is not None
        else _copy_destination(origin, name, config, manifest, legacy)
    )
    destination = checked_path(
        config.data_dir, "drops", str(destination.relative_to(config.drops_dir))
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".copy-", dir=destination.parent) as temporary:
        copied = Path(temporary) / "new"
        shutil.copy2(origin, copied)
        after = origin.lstat()
        if (before.st_ino, before.st_mtime_ns, before.st_size) != (
            after.st_ino,
            after.st_mtime_ns,
            after.st_size,
        ):
            raise ConflictError("The original changed while it was being copied. Try again.")
        with reversible_moves() as files:
            if destination.exists():
                files.move(destination, Path(temporary) / "previous")
            files.move(copied, destination)
            manifest.record_pending(destination, name, origin_path=origin)
    return destination


def _copy_destination(
    origin: Path,
    name: str,
    config: PipelineConfig,
    manifest: Manifest,
    legacy: ManifestEntry | None,
) -> Path:
    destination = config.drops_dir / name
    if legacy is not None and legacy.raw_output_path and origin.suffix.lower() != ".json":
        output = Path(legacy.raw_output_path)
        candidate = destination / f"{output.stem}{origin.suffix}"
        if (
            output.parent == Path(name)
            and not candidate.exists()
            and manifest.get_entry(candidate) is None
        ):
            return candidate

    occupied = manifest.source_stems(name)
    for directory in (destination, config.raw_dir / name, config.raw_dir / ".skipped" / name):
        if directory.exists():
            occupied.update(path.stem.casefold() for path in directory.iterdir())
    candidate = destination / origin.name
    suffix = 2
    while candidate.stem.casefold() in occupied:
        candidate = destination / f"{origin.stem}-{suffix}{origin.suffix}"
        suffix += 1
    return candidate
