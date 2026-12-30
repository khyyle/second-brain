"""Consume undecided chats in the ingest worker's dedicated database thread."""

import logging
from datetime import datetime
from pathlib import Path
from threading import Event, Lock

from django.db import close_old_connections, connections
from django.utils import timezone
from pydantic import BaseModel, ValidationError

from second_brain.apps.inference.services.worker_status import read_worker_status
from second_brain.apps.ingestion.services.triage.pipeline import (
    find_untriaged_sources,
    triage_source,
)
from second_brain.apps.ingestion.services.triage.triage_decisions import TriageStore
from second_brain.apps.preferences.services.user_settings import get_pipeline_config
from second_brain.django_config.errors import ConflictError
from second_brain.django_config.paths import get_vault_paths
from second_brain.django_config.vault_storage import atomic_write, work_admission
from second_brain.errors import SecondBrainError

logger = logging.getLogger(__name__)

_RESCAN_SECONDS = 30
_MODEL_POLL_SECONDS = 1
_INITIAL_BACKOFF = 5
_MAX_BACKOFF = 300
_status_lock = Lock()


class TriageStatus(BaseModel):
    """The chat being classified or the latest triage error."""

    current_source: str | None
    started_at: datetime | None
    error: str | None


def _status_path() -> Path:
    return get_vault_paths().backend_dir / "ingest-worker.json"


def clear_triage_status() -> None:
    """Remove the triage status file if present and log any removal error."""
    try:
        with _status_lock:
            _status_path().unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not clear triage status: %s", exc)


def _publish_status(stop: Event, status: TriageStatus) -> None:
    try:
        # Don't recreate a stale file after the main thread starts shutdown cleanup.
        with _status_lock:
            if not stop.is_set():
                atomic_write(_status_path(), status.model_dump_json())
    except OSError as exc:
        logger.warning("Could not publish triage status: %s", exc)


def read_triage_status() -> dict[str, str | None] | None:
    """Return the active chat or retry error, or None for idle/missing/invalid status."""
    try:
        status = TriageStatus.model_validate_json(_status_path().read_bytes())
    except (OSError, ValidationError):
        return None
    return status.model_dump(mode="json")


def _model_ready() -> bool:
    status = read_worker_status(get_vault_paths().backend_dir, "generation")
    return status is not None and status.phase == "ready"


def run_triage(stop: Event, wake: Event) -> None:
    """Consume a snapshot of undecided chats, then sleep until publication or rescan.

    Parameters
    ----------
    stop: Event
        Stops processing and interrupts retry backoff. An idle wait ends only
        when its timeout expires or ``wake`` is set.
    wake: Event
        Interrupts the idle wait. A signal during a pass triggers another scan
        without shortening the delay after an inference failure.
    """
    clear_triage_status()
    backoff = _INITIAL_BACKOFF
    try:
        while not stop.is_set():
            wake.clear()  # A subsequent publication, even during inference, wakes the next pass.
            delay = _RESCAN_SECONDS
            try:
                close_old_connections()
                config = get_pipeline_config()
                if config.triage.enabled and not _model_ready():
                    delay = _MODEL_POLL_SECONDS  # Check readiness, not the filesystem queue.
                elif config.triage.enabled:
                    for rel in find_untriaged_sources(config, TriageStore()):
                        if stop.is_set():
                            return
                        config = get_pipeline_config()
                        if not config.triage.enabled:
                            break
                        if rel.partition("/")[0] not in config.triage.sources:
                            continue
                        if not _model_ready():
                            delay = _MODEL_POLL_SECONDS
                            break
                        # Triage has no durable job row. Keep the lock through inference
                        # so a missing status file can’t make an active chat look idle.
                        try:
                            with work_admission():
                                status = TriageStatus(
                                    current_source=rel, started_at=timezone.now(), error=None
                                )
                                _publish_status(stop, status)
                                if triage_source(config, rel, stop) is not None:
                                    backoff = _INITIAL_BACKOFF
                        except ConflictError:
                            break
                clear_triage_status()
            except Exception as exc:
                # A failed pass must not kill the daemon and strand the remaining queue.
                if isinstance(exc, SecondBrainError):
                    error = exc.reason
                    logger.warning("Triage paused: %s", error)
                else:
                    logger.exception("Triage pass failed")
                    error = "Triage failed unexpectedly. Review the backend logs."
                if not stop.is_set():
                    status = TriageStatus(current_source=None, started_at=None, error=error)
                    _publish_status(stop, status)
                    stop.wait(backoff)
                    backoff = min(backoff * 2, _MAX_BACKOFF)
                continue
            if not stop.is_set():
                wake.wait(delay)
    finally:
        clear_triage_status()
        connections.close_all()
