"""Validate, queue, retry and remove copies of imported files."""

from pathlib import Path
from uuid import uuid4

from django.db import transaction
from django.utils import timezone

from second_brain.apps.ingestion.services.source_manifest import Manifest, managed_imports
from second_brain.apps.ingestion.services.source_staging import (
    SUPPORTED_EXTENSIONS,
    stage_source_copy,
)
from second_brain.apps.library.models import Source
from second_brain.apps.library.services.source_files import checked_path, reversible_moves
from second_brain.apps.preferences.services.user_settings import get_pipeline_config
from second_brain.django_config.errors import ConflictError, NotFoundError, ServiceError
from second_brain.django_config.paths import get_vault_paths
from second_brain.django_config.vault_storage import vault_lock, work_admission
from second_brain.file_hashing import hash_file


def list_imports() -> list[Source]:
    """List waiting files and recorded outcomes; removal tombstones are not queue items."""
    return list(managed_imports().exclude(status="removed").order_by("-updated_at", "-file_path"))


def import_files(paths: list[str], source_type: str) -> list[Source]:
    """Validate the whole selection, then capture one durable copy at a time.

    Parameters
    ----------
    paths: list[str]
        Absolute local files selected by the user. Originals are never changed.
    source_type: str
        documents, chatgpt, or auto. JSON exports go to the chatgpt lane.

    Returns
    -------
    list[Source]
        Selected inputs with their durable paths and states at submission.
    """
    config = get_pipeline_config()
    selected = []
    for value in dict.fromkeys(paths):
        path = Path(value).expanduser()
        if not path.is_absolute() or not path.is_file() or path.is_symlink():
            raise ServiceError("Import selections must be existing absolute files, not symlinks.")
        path = path.resolve()
        if path.is_relative_to(config.data_dir) or path.name.startswith("."):
            raise ServiceError("Choose a visible original outside the vault to import.")
        suffix = path.suffix.lower()
        lane = "chatgpt" if suffix == ".json" else "documents"
        if suffix not in SUPPORTED_EXTENSIONS or source_type not in {"auto", lane}:
            raise ServiceError(
                "Choose documents for document imports, or a JSON export for chats."
            )
        selected.append((path, lane))

    manifest = Manifest()
    files = []
    with work_admission():
        for path, lane in selected:
            with vault_lock("imports"):
                copy = stage_source_copy(path, lane, config, manifest, explicit=True)
                files.append(Source.objects.get(pk=str(copy)))
    return files


def retry_import(file_path: str) -> Source:
    """Retry one failed input. Prefer a repaired original; otherwise keep the dropped bytes."""
    config = get_pipeline_config()
    manifest = Manifest()
    with work_admission(), vault_lock("imports"):
        path = drop_path(file_path)
        row = Source.objects.exclude(status="removed").filter(pk=str(path)).first()
        if row is None:
            raise NotFoundError("This import is no longer in the queue.")
        if row.status != "failed":
            raise ConflictError("Only a failed file can be retried.")
        if row.origin_path:
            origin = Path(row.origin_path)
            if (
                origin.resolve() == origin
                and origin.is_file()
                and (not path.exists() or hash_file(origin) != row.origin_sha256)
            ):
                stage_source_copy(origin, row.source_type, config, manifest, explicit=True)
                row.refresh_from_db()
                return row
        if not path.is_file():
            raise NotFoundError("Neither the dropped copy nor its original is available.")
        return manifest.record_pending(path, row.source_type)


def drop_path(file_path: str) -> Path:
    """Validate a visible, absolute path beneath this vault's drops/ (no symlinks)."""
    paths = get_vault_paths()
    supplied = Path(file_path)
    if not supplied.is_absolute() or ".." in supplied.parts or "\x00" in file_path:
        raise ServiceError("Use an absolute path inside this vault's drops folder.")
    try:
        relative = supplied.relative_to(paths.drops_dir)
    except ValueError as exc:
        raise ServiceError("Only copies inside drops can be removed or retried.") from exc
    if not relative.parts or any(part.startswith(".") for part in relative.parts):
        raise ServiceError("Choose a visible file inside drops.")
    return checked_path(paths.data_dir, "drops", str(relative))


def delete_import(file_path: str) -> None:
    """Trash the drop and mark its record as removed if it has a tracked original.

    Records without a tracked original are deleted.
    """
    paths = get_vault_paths()
    with vault_lock("imports"), reversible_moves() as files, transaction.atomic(durable=True):
        path = drop_path(file_path)
        if path.exists():
            destination = checked_path(paths.data_dir, ".trash", uuid4().hex, path.name)
            files.move(path, destination)
        rows = Source.objects.filter(pk=str(path))
        if not rows.filter(origin_path__isnull=False).update(
            status="removed", error=None, updated_at=timezone.now()
        ):
            rows.delete()
