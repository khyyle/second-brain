"""Exercise automatic index maintenance with real wiki files, search.db and locks."""

import os
import threading
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from second_brain.apps.compilation.models import BuildRun
from second_brain.apps.compilation.services.build_requests import request_build
from second_brain.apps.compilation.services.build_runs import claim_next_run
from second_brain.apps.compilation.worker import run_attempt
from second_brain.apps.inference.catalog import EMBEDDING_MODEL
from second_brain.apps.inference.services.worker_client import EmbeddingRole
from second_brain.apps.inference.services.worker_status import WorkerStatus, write_worker_status
from second_brain.apps.wiki.services import index_watching
from second_brain.apps.wiki.services.index_watching import WikiIndexWatcher
from second_brain.apps.wiki.services.search_index import SearchIndex
from second_brain.apps.wiki.services.wiki_queries import search_pages
from second_brain.django_config.paths import get_vault_paths
from second_brain.django_config.vault_storage import vault_lock
from second_brain.pipeline_config import PipelineConfig


def page(config: PipelineConfig, text: str, stem: str = "note") -> Path:
    path = config.wiki_dir / "concepts" / f"{stem}.md"
    path.write_text(text)
    return path


def test_offline_edits_deletions_and_missing_db(config: PipelineConfig) -> None:
    watcher = WikiIndexWatcher()
    path = page(config, "Orchids")
    watcher.scan(config)
    path.write_text("Dahlias")
    watcher.scan(config)
    assert not config.search_db_path.exists()  # Don't read unstable content.
    watcher.scan(config)
    assert [hit["path"] for hit in search_pages("Dahlias")] == ["concepts/note.md"]

    config.search_db_path.unlink()
    watcher.scan(config)
    watcher.scan(config)
    assert search_pages("Dahlias")  # Same wiki version, still offline, no restart.
    path.unlink()
    watcher.scan(config)
    watcher.scan(config)
    assert SearchIndex(config.search_db_path).list_pages() == []
    assert not BuildRun.objects.exists()


def test_replacing_a_page_with_a_symlink_reopens_its_gap(config: PipelineConfig) -> None:
    watcher = WikiIndexWatcher()
    path = page(config, "A definition", "basis")
    page(config, "See [[basis]].")
    watcher.scan(config)
    watcher.scan(config)
    index = SearchIndex(config.search_db_path)
    assert index.list_gaps() == []

    moved = path.rename(config.wiki_dir / "basis.md")
    path.symlink_to(moved)
    watcher.scan(config)
    watcher.scan(config)
    assert index.list_gaps() == [("basis", 1)]


def test_wiki_writer_cannot_publish_half_a_page_to_search(config: PipelineConfig) -> None:
    watcher = WikiIndexWatcher()
    watcher.scan(config)
    watcher.scan(config)
    assert not config.search_db_path.exists()
    with vault_lock("wiki"):
        path = page(config, "Unfinished")
        watcher.scan(config)
        watcher.scan(config)
        assert not config.search_db_path.exists()
        path.write_text("Complete")
    watcher.scan(config)
    watcher.scan(config)
    assert search_pages("Complete") and not search_pages("Unfinished")


@pytest.fixture
def ready_embedder(config: PipelineConfig) -> None:
    write_worker_status(
        get_vault_paths().backend_dir,
        WorkerStatus(
            purpose="embedding",
            model=EMBEDDING_MODEL.name,
            phase="ready",
            pid=os.getpid(),
            server_pid=os.getpid(),
            port=50111,
        ),
    )


def test_build_does_not_wait_on_background_inference(
    config: PipelineConfig, ready_embedder: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    page(config, "Holding the model request open")
    in_request = threading.Event()
    release = threading.Event()

    def blocked_embed(text: str, role: EmbeddingRole) -> NDArray[np.float32]:
        in_request.set()
        assert release.wait(timeout=5)
        return np.ones(EMBEDDING_MODEL.dimensions, dtype=np.float32)

    monkeypatch.setattr("second_brain.apps.wiki.services.search_index.embed_text", blocked_embed)
    watcher = WikiIndexWatcher()
    watcher.scan(config)
    watcher.scan(config)
    try:
        assert in_request.wait(timeout=2)
        with vault_lock("wiki", blocking=False):
            pass  # Inference owns neither the worker thread nor the wiki writer lock.
        build = request_build(dry_run=True)
        claimed = claim_next_run()
        assert claimed is not None
        run_attempt(claimed)
        build.refresh_from_db()
        assert build.status == BuildRun.Status.SUCCEEDED, build.error
    finally:
        release.set()
        assert watcher._embed_thread is not None
        watcher._embed_thread.join(timeout=2)


def test_rejected_page_does_not_block_others_and_retries_after_delay(
    config: PipelineConfig, ready_embedder: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    page(config, "Too long for the model", "a")
    page(config, "Fits", "b")
    now = 1.0
    monkeypatch.setattr(index_watching, "monotonic", lambda: now)
    calls = []

    def embed(text: str, role: EmbeddingRole) -> NDArray[np.float32] | None:
        calls.append(text.split("\n")[0])
        if len(calls) == 1:
            return None
        return np.ones(EMBEDDING_MODEL.dimensions, dtype=np.float32)

    monkeypatch.setattr("second_brain.apps.wiki.services.search_index.embed_text", embed)
    watcher = WikiIndexWatcher()

    def idle_pass() -> None:
        watcher.scan(config)
        # No sleep or guessed inference duration: observe one complete worker slice.
        if watcher._embed_thread:
            watcher._embed_thread.join(timeout=1)
            assert not watcher._embed_thread.is_alive()

    for _ in range(6):
        idle_pass()
    assert sorted(calls) == ["a", "b"]
    assert SearchIndex(config.search_db_path).has_pending_embeddings()
    now += index_watching.RETRY_SECONDS
    idle_pass()
    assert calls[2:] == [calls[0]]
    assert not SearchIndex(config.search_db_path).has_pending_embeddings()
