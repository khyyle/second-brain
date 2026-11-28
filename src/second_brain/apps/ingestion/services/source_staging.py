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
    force: bool = False,
    retry_failed: bool = False,
) -> Path | None:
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
    force: bool
        Copy again for an explicit import or retry, even when unchanged.
    retry_failed: bool
        Restore a missing managed copy after a failed attempt.

    Returns
    -------
    Path | None
        Managed copy to parse, or None when this version was already captured.
    """
    previous = manifest.get_origin_copy(origin)
    if previous is not None and not force and previous.origin_sha256 == hash_file(origin):
        if (previous.status == "failed" and not retry_failed) or Path(previous.file_path).exists():
            return None
        if previous.status in ("complete", "duplicate") and raw_output_exists(
            config.raw_dir, previous.raw_output_path
        ):
            return None
    legacy = manifest.get_entry(origin)
    if (
        previous is None
        and legacy is not None
        and legacy.status in ("complete", "duplicate")
        and not force
        and not manifest.needs_processing(origin, config.raw_dir)
    ):
        return None

    destination = (
        Path(previous.file_path)
        if previous is not None
        else _copy_destination(origin, name, config, manifest, legacy)
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".copy-", dir=destination.parent) as temporary:
        copied = Path(temporary) / origin.name
        shutil.copy2(origin, copied)
        copied.replace(destination)
    manifest.record_pending_copy(destination, origin, name)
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


def stage_watched_folders(
    config: PipelineConfig, manifest: Manifest, *, retry_failed: bool = False
) -> None:
    """Copy supported files from enabled watched folders into drops/.

    Skips hidden paths, symlinks, unsupported extensions, and folders already inside
    drops/. Logs missing watched folders and continues with the rest.

    Parameters
    ----------
    config: PipelineConfig
        Source folders, their enabled state, and accepted extensions.
    manifest: Manifest
        Captured source versions.
    retry_failed: bool
        Restore missing managed copies of failed watched sources.

    Returns
    -------
    None
    """
    for name, source in config.sources.items():
        if not source.enabled:
            continue
        if not source.path.exists():
            logger.warning("Source path does not exist: %s (%s)", source.path, name)
            continue
        if source.path.is_relative_to(config.drops_dir):
            continue
        allowed = {f".{extension}" for extension in source.file_types} & SUPPORTED_EXTENSIONS
        for origin in sorted(source.path.rglob("*")):
            if origin.is_symlink() or not origin.is_file() or origin.suffix.lower() not in allowed:
                continue
            if origin.is_relative_to(config.drops_dir):
                continue
            if any(part.startswith(".") for part in origin.relative_to(source.path).parts):
                continue
            stage_source_copy(origin, name, config, manifest, retry_failed=retry_failed)
