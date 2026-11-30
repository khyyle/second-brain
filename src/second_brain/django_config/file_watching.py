"""Discover source files for the lifetime of the backend."""

import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from django.db import close_old_connections, connections

from second_brain.apps.ingestion.services.source_watching import SourceWatcher
from second_brain.apps.preferences.services.user_settings import get_pipeline_config

logger = logging.getLogger(__name__)
SCAN_INTERVAL_SECONDS = 2
SHUTDOWN_TIMEOUT_SECONDS = 10


@contextmanager
def watch_vault_changes() -> Iterator[None]:
    """Scan watched sources with current preferences; retry failures on the next pass.

    Yields
    ------
    None
        Context exit requests a stop and waits up to ten seconds for the current scan.
        The scanning thread owns and closes its database connections.
    """
    stop = threading.Event()
    watcher = SourceWatcher()

    def scan() -> None:
        try:
            while not stop.wait(SCAN_INTERVAL_SECONDS):
                close_old_connections()
                try:
                    watcher.scan(get_pipeline_config())
                except Exception:
                    logger.exception("Source file scan failed")
        finally:
            connections.close_all()

    # Directory scans can block on mounted volumes; process monitoring must stay responsive.
    thread = threading.Thread(target=scan, daemon=True)
    try:
        thread.start()
        yield
    finally:
        stop.set()
        if thread.ident is not None:
            thread.join(timeout=SHUTDOWN_TIMEOUT_SECONDS)
