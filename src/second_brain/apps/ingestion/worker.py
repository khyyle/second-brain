"""Supervised per-file parse worker with independent, event-driven chat triage."""

from __future__ import annotations

import os
import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from types import FrameType

RESPAWN_ENV = "SECOND_BRAIN_INGEST_RESPAWN"


class _StopParsing(BaseException):
    """Leave a parser without turning a requested shutdown into a file error."""


def main() -> None:
    """Drain the file queue until the launcher requests shutdown or disappears."""
    import django
    from django.db import close_old_connections, connections
    from tqdm import tqdm

    # A killed native parser must not leave a multiprocessing semaphore behind.
    tqdm.set_lock(threading.RLock())
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "second_brain.django_config.settings.runtime")
    django.setup()
    from second_brain.apps.ingestion.services.file_ingestion import (
        process_next_file,
        recover_files,
    )
    from second_brain.apps.ingestion.services.triage.worker import clear_triage_status, run_triage
    from second_brain.apps.preferences.services.user_settings import get_pipeline_config
    from second_brain.django_config.paths import get_vault_paths
    from second_brain.django_config.vault_storage import vault_lock

    stop, wake = threading.Event(), threading.Event()
    stopping = parsing = False
    parent_pid = int(os.environ.get("SECOND_BRAIN_WORKER_PARENT_PID", os.getppid()))

    def request_stop(signum: int, frame: FrameType | None) -> None:
        nonlocal stopping
        stopping = True
        # Never interrupt a committed file move, database transition, or its rollback.
        if parsing:
            raise _StopParsing

    @contextmanager
    def interruptible_parse() -> Iterator[None]:
        nonlocal parsing
        try:
            parsing = True
            if stopping:
                raise _StopParsing
            yield
        finally:
            parsing = False

    def watch_parent() -> None:
        while not stop.is_set():
            if os.getppid() != parent_pid:
                os.kill(os.getpid(), signal.SIGTERM)
                return
            stop.wait(1)

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    with vault_lock("worker-ingest", blocking=False):
        vault = get_vault_paths().data_dir
        recover_files(vault, respawn=os.environ.get(RESPAWN_ENV) == "1")
        triage = threading.Thread(target=run_triage, args=(stop, wake), name="triage", daemon=True)
        triage.start()
        threading.Thread(target=watch_parent, name="launcher-watch", daemon=True).start()
        try:
            while not stopping:
                close_old_connections()
                worked = process_next_file(
                    get_pipeline_config(), on_publish=wake.set, parse_context=interruptible_parse
                )
                if not worked and not stopping:
                    stop.wait(0.5)
        except _StopParsing:
            pass
        finally:
            stop.set()
            wake.set()
            if stopping:
                recover_files(vault, respawn=False)
            triage.join(timeout=0.5)  # A blocked model request must not delay process exit.
            clear_triage_status()
            connections.close_all()


if __name__ == "__main__":
    main()
