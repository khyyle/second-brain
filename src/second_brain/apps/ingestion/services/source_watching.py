"""Discover stable versions of watched originals and files placed directly in drops/."""

import logging
from pathlib import Path
from stat import S_ISREG

from second_brain.apps.ingestion.services.source_manifest import Manifest, raw_output_exists
from second_brain.apps.ingestion.services.source_staging import (
    SUPPORTED_EXTENSIONS,
    remove_drop_copy,
    source_name,
    stage_source_copy,
)
from second_brain.django_config.errors import ConflictError, ServiceError
from second_brain.django_config.vault_storage import vault_lock, work_admission
from second_brain.file_hashing import hash_file
from second_brain.pipeline_config import PipelineConfig

logger = logging.getLogger(__name__)
FileVersion = tuple[int, int, int]  # inode, mtime (ns), byte length
FileVersions = dict[tuple[str, Path], FileVersion]


def _version(path: Path) -> FileVersion | None:
    try:
        stat = path.lstat()
    except FileNotFoundError:
        return None
    if S_ISREG(stat.st_mode):
        return stat.st_ino, stat.st_mtime_ns, stat.st_size
    return None


def source_fingerprint(config: PipelineConfig) -> FileVersions:
    """Read only the versions eligible for their watched folder or drop lane."""
    roots = [(config.drops_dir, None)] + [
        (source.path, name)
        for name, source in config.sources.items()
        if source.enabled and not source.path.is_relative_to(config.drops_dir)
    ]
    versions = {}
    for root, watched_name in roots:
        if not root.is_dir() or root.resolve() != root:
            continue
        for path in sorted(root.rglob("*")):
            if path.suffix.lower() not in SUPPORTED_EXTENSIONS or any(
                part.startswith(".") for part in path.relative_to(root).parts
            ):
                continue
            name = watched_name or source_name(path, config)
            source = config.sources.get(name)
            if source is not None and (
                path.suffix.lower()[1:] not in source.file_types
                or (not source.enabled and source.path.is_relative_to(config.drops_dir))
            ):
                continue
            version = _version(path)
            if version is not None:
                versions[name, path] = version
    return versions


def _discover_drop(
    path: Path, name: str, version: FileVersion, config: PipelineConfig, manifest: Manifest
) -> None:
    entry = manifest.get_entry(path)
    digest = hash_file(path)
    # Finder and other external writers do not take the imports lock. Don't consume
    # or queue a replacement based on the hash of the file it just replaced.
    if _version(path) != version:
        return
    if entry is not None:
        if entry.status == "removed":
            return
        if entry.sha256 == digest:
            if entry.status not in ("complete", "duplicate"):
                return  # In particular, unchanged failures wait for an explicit retry.
            if raw_output_exists(config.raw_dir, entry.raw_output_path):
                remove_drop_copy(path, config)
                return
    manifest.record_pending(path, name, sha256=digest)


class SourceWatcher:
    """A file becomes eligible after two consecutive observations of the same version."""

    def __init__(self) -> None:
        self._previous: FileVersions = {}
        self._staged: FileVersions = {}

    def scan(self, config: PipelineConfig) -> None:
        """Stage stable files individually, without waiting for unrelated writers."""
        current = source_fingerprint(config)
        staged = {}
        manifest = Manifest()
        for key, version in current.items():
            if self._previous.get(key) != version:
                continue
            name, path = key
            if self._staged.get(key) != version:
                try:
                    with work_admission(), vault_lock("imports"):
                        # A removal or another copy can finish while we wait for the lock.
                        if path.resolve() != path or _version(path) != version:
                            continue
                        if path.is_relative_to(config.drops_dir):
                            _discover_drop(path, name, version, config, manifest)
                        else:
                            stage_source_copy(path, name, config, manifest)
                except (FileNotFoundError, ConflictError):
                    # A changing file or an app update can wait for the next scan.
                    continue
                except (OSError, ServiceError) as exc:
                    logger.warning("Could not stage %s: %s", path, exc)
                    continue
            staged[key] = version
        self._staged = staged
        self._previous = current
