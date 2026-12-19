"""Detect stable wiki edits and update the search index."""

import logging
import threading
from dataclasses import dataclass
from math import inf
from pathlib import Path
from time import monotonic

from second_brain.apps.inference.services.worker_status import read_worker_status
from second_brain.apps.wiki.services.search_index import SearchIndex
from second_brain.apps.wiki.services.wiki_structure import CONTENT_DIRS
from second_brain.django_config.errors import ConflictError
from second_brain.django_config.paths import VaultPaths, get_vault_paths
from second_brain.django_config.vault_storage import vault_lock
from second_brain.pipeline_config import PipelineConfig

logger = logging.getLogger(__name__)
SCAN_INTERVAL_SECONDS = 2
RETRY_SECONDS = 30
WikiFingerprint = tuple[tuple[Path, int, int], ...]


def _wiki_fingerprint(wiki: Path) -> WikiFingerprint:
    files = []
    for directory in CONTENT_DIRS:
        for path in sorted((wiki / directory).glob("*.md")):
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            files.append((path, stat.st_mtime_ns, stat.st_size))
    return tuple(files)


@dataclass
class _EmbeddingPass:
    """Resume after the last attempted page, including pages rejected by the model."""

    after: str | None = None
    next_attempt: float = 0.0

    def step(self, db: Path) -> None:
        try:
            index = SearchIndex(db)
            self.after = index.embed_next_pending(after=self.after)
            if self.after is None:
                # A rejected page stays pending. Revisit it on a timer, not every idle poll.
                self.next_attempt = (
                    monotonic() + RETRY_SECONDS if index.has_pending_embeddings() else inf
                )
        except Exception:
            logger.exception("Could not embed a wiki page; will retry")
            self.next_attempt = monotonic() + RETRY_SECONDS


class WikiIndexWatcher:
    """Track wiki changes across scans and run one background embedding at a time."""

    def __init__(self) -> None:
        self._previous: WikiFingerprint | None = None
        self._synced: tuple[WikiFingerprint, int] | None = None
        self._embed_thread: threading.Thread | None = None
        self._ready_pid: int | None = None
        self._embedding = _EmbeddingPass()

    def scan(self, config: PipelineConfig | VaultPaths) -> None:
        """Sync edits stable across two scans and start a pending embedding if ready.

        Skip the scan if the wiki lock is busy. Embedding runs on a separate
        thread and reads indexed text rather than the live wiki.
        """
        db = config.search_db_path
        try:
            with vault_lock("wiki", blocking=False):
                version = _wiki_fingerprint(config.wiki_dir)
                if version != self._previous:
                    self._previous = version
                    return
                try:
                    inode = db.stat().st_ino
                except FileNotFoundError:
                    inode = None
                if inode is None and not version:
                    self._synced = None
                    return
                if self._synced != (version, inode):
                    SearchIndex(db).sync_from_wiki(config.wiki_dir)
                    self._synced = (version, db.stat().st_ino)
                    self._embedding = _EmbeddingPass()
        except ConflictError:
            return  # An explicit wiki writer owns the current version; retry next scan.

        status = read_worker_status(get_vault_paths().backend_dir, "embedding")
        ready_pid = status.server_pid if status and status.phase == "ready" else None
        if self._ready_pid != ready_pid:
            self._ready_pid = ready_pid
            self._embedding = _EmbeddingPass()
        if not ready_pid or (self._embed_thread and self._embed_thread.is_alive()):
            return
        if monotonic() < self._embedding.next_attempt:
            return

        # The thread reads committed text from search.db, never the live wiki. A change
        # during inference starts a fresh pass without racing the old pass's cursor.
        self._embed_thread = threading.Thread(
            target=self._embedding.step, args=(db,), name="wiki-embedding", daemon=True
        )
        self._embed_thread.start()
