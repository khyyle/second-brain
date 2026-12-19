"""Private Markdown copies live only while a build or grouping preview needs them."""

import logging
import shutil
from pathlib import Path
from uuid import UUID

from second_brain.apps.compilation.models import BuildRun
from second_brain.django_config.paths import get_vault_paths
from second_brain.django_config.vault_storage import vault_lock

logger = logging.getLogger(__name__)


def _jobs_dir() -> Path:
    backend = get_vault_paths().backend_dir
    jobs = backend / "jobs"
    if backend.is_symlink() or jobs.is_symlink():
        raise OSError("Refusing to follow a link to the build snapshots directory.")
    return jobs


def snapshot_dir(job_id: UUID) -> Path:
    """Locate one attempt's input directory without following links out of the vault."""
    attempt = _jobs_dir() / str(job_id)
    raw = attempt / "raw"
    if attempt.is_symlink() or raw.is_symlink():
        raise OSError(f"Refusing to follow a link to snapshot {job_id}.")
    return raw


def discard_snapshot(job_id: UUID) -> None:
    """Remove only the private inputs. Cleanup failures must not change the run's outcome."""
    try:
        raw = snapshot_dir(job_id)
        if raw.exists():
            shutil.rmtree(raw)
        if not any(raw.parent.iterdir()):
            raw.parent.rmdir()
    except FileNotFoundError:
        pass  # Already gone.
    except OSError as exc:
        logger.warning("Could not remove snapshot %s: %s", job_id, exc)


def prune_snapshots() -> None:
    """Reclaim old snapshots and copies left by a crash before enqueue or after completion."""
    try:
        jobs = _jobs_dir()
        if not jobs.is_dir():
            return
        # Capture creates the directory before the job row. Take the same lock while
        # identifying abandoned copies, then release it before deleting any files.
        with vault_lock("raw-sources"):
            active = BuildRun.objects.filter(
                status__in=[BuildRun.Status.QUEUED, BuildRun.Status.RUNNING]
            )
            live = {str(pk) for pk in active.values_list("pk", flat=True)}
            unused = [path.name for path in jobs.iterdir() if path.name not in live]
    except OSError as exc:
        logger.warning("Could not inspect build snapshots: %s", exc)
        return

    for name in unused:
        try:
            job_id = UUID(name)
        except ValueError:
            continue
        if name == str(job_id):
            discard_snapshot(job_id)
