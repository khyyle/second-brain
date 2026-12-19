"""Exercise real API-to-service-to-worker flows in an isolated vault."""

import time
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest
from django.test import Client
from numpy.typing import NDArray

from second_brain.apps.compilation.models import BuildRun
from second_brain.apps.compilation.services import build_runs
from second_brain.apps.inference.catalog import EMBEDDING_MODEL, ModelPurpose
from second_brain.apps.inference.errors import InferenceServerOfflineError
from second_brain.apps.inference.services.worker_client import EmbeddingRole
from second_brain.apps.ingestion.services.file_ingestion import process_next_file
from second_brain.apps.jobs.services import job_progress
from second_brain.apps.jobs.worker import run_attempt
from second_brain.apps.library.models import Source
from second_brain.apps.preferences.services.user_settings import get_preferences
from second_brain.apps.wiki.services.index_watching import WikiIndexWatcher
from second_brain.apps.wiki.services.search_index import SearchIndex
from second_brain.apps.wiki.services.wiki_queries import refresh_index, search_pages
from second_brain.pipeline_config import PipelineConfig


def send(api_client, method, path, body):
    return getattr(api_client, method)(f"/v1{path}", data=body, content_type="application/json")


def test_settings_have_no_runtime_paths_and_patch_preserves_nested_values(api_client, config):
    assert "data_dir" not in api_client.get("/v1/settings").json()
    first = send(api_client, "patch", "/settings", {"compilation": {"max_iterations": 17}})
    assert first.status_code == 200
    second = send(api_client, "patch", "/settings", {"compilation": {"max_cost_per_build_usd": 3}})
    assert second.json()["compilation"]["max_iterations"] == 17
    assert "data_dir" not in (config.data_dir / "config.yaml").read_text()


def test_settings_saves_a_provider_and_the_build_tab_saves_its_model(api_client):
    def save(**compilation):
        response = send(api_client, "patch", "/settings", {"compilation": compilation})
        assert response.status_code == 200, response.content
        saved = response.json()["compilation"]
        return saved["provider"], saved["model"]

    # Any provider in Pi's catalog can be chosen; it starts without a model.
    assert save(provider="new-vendor") == ("new-vendor", "")
    assert save(model="family/model-v2") == ("new-vendor", "family/model-v2")
    assert save(max_iterations=17) == ("new-vendor", "family/model-v2")
    assert save(provider="new-vendor") == ("new-vendor", "family/model-v2")
    # Another provider's catalog does not contain this model.
    assert save(provider="other-vendor") == ("other-vendor", "")
    assert save(provider="new-vendor", model="family/model-v2") == (
        "new-vendor",
        "family/model-v2",
    )


@pytest.mark.parametrize(
    "patch",
    [
        {"data_dir": "/tmp/other"},
        {"triage": None},
        {"compilation": {"max_iterations": 0}},
        {"compilation": {"provider": "vendor/../other"}},
        {"compilation": {"model": " padded "}},
        {"search": {"embedding_dimensions": 128}},
        {"triage": {"model": "my-local-model"}},
    ],
)
def test_invalid_settings_do_not_replace_saved_file(api_client, config, patch):
    send(api_client, "patch", "/settings", {"triage": {"enabled": False}})
    before = (config.data_dir / "config.yaml").read_bytes()
    assert send(api_client, "patch", "/settings", patch).status_code in {400, 422}
    assert (config.data_dir / "config.yaml").read_bytes() == before


def test_preferences_cache_notices_manual_edits_without_mutating_older_snapshot(
    api_client, config
):
    old = get_preferences()
    (config.data_dir / "config.yaml").write_text("triage:\n  enabled: false\n")
    assert api_client.get("/v1/settings").json()["triage"]["enabled"] is False
    assert old.triage.enabled is True


def test_reading_source_does_not_depend_on_valid_preferences(api_client, config):
    source = config.raw_dir / "documents" / "a.md"
    source.parent.mkdir(parents=True)
    source.write_text("Readable without settings")
    (config.data_dir / "config.yaml").write_text("bad: [")
    response = api_client.get("/v1/sources/content", {"raw_path": "documents/a.md"})
    assert response.status_code == 200
    assert response.json()["markdown"] == "Readable without settings"


def test_import_is_queued_then_worker_owns_parsing(api_client, config, tmp_path):
    original = tmp_path / "notes.md"
    original.write_text("# Test\n\nDetailed source notes.")
    response = send(api_client, "post", "/imports", {"paths": [str(original)]})
    assert response.status_code == 202, response.content
    assert not list(config.raw_dir.rglob("*.md"))
    assert not BuildRun.objects.exists()
    assert process_next_file(config)
    assert Source.objects.get().status == "complete"
    assert original.exists()
    assert list(config.raw_dir.rglob("*.md"))
    assert api_client.get("/v1/imports").json()[0]["status"] == "complete"


def test_forget_and_reimport_reuses_the_original_output_name(
    api_client: Client, config: PipelineConfig, tmp_path: Path
) -> None:
    original = tmp_path / "paper.txt"
    original.write_text("Research notes")
    upload = {"paths": [str(original)]}
    assert send(api_client, "post", "/imports", upload).status_code == 202
    assert process_next_file(config)
    raw = config.raw_dir / "documents/paper.md"
    metadata = raw.with_suffix(".json").read_bytes()

    assert api_client.delete("/v1/sources?raw_path=documents/paper.md").status_code == 204
    assert original.read_text() == "Research notes"
    assert send(api_client, "post", "/imports", upload).status_code == 202
    assert process_next_file(config)
    assert Source.objects.get().raw_output == "documents/paper.md"
    assert "Research notes" in raw.read_text()
    (trashed,) = (config.data_dir / ".trash").glob("*/documents/paper.md")
    assert trashed.with_suffix(".json").read_bytes() == metadata


def test_build_does_not_wait_for_or_pick_up_inflight_imports(api_client, config, tmp_path):
    ready = config.raw_dir / "documents/ready.md"
    ready.parent.mkdir()
    ready.write_text("Already staged when Build is pressed")
    incoming = tmp_path / "later.md"
    incoming.write_text("Still waiting for a parser when Build is pressed")
    assert send(api_client, "post", "/imports", {"paths": [str(incoming)]}).status_code == 202

    response = send(api_client, "post", "/builds", {"dry_run": True})
    assert response.status_code == 202
    job = BuildRun.objects.get(pk=response.json()["id"])
    assert process_next_file(config)
    assert (ready.parent / "later.md").is_file()
    run_attempt(build_runs.claim_next_run())
    job.refresh_from_db()
    assert job.result["planned_sources"] == ["documents/ready.md"]


def test_build_captures_bytes_and_preferences_before_worker_runs(api_client, config):
    source = config.raw_dir / "documents" / "a.md"
    source.parent.mkdir(parents=True)
    source.write_text("version one")
    response = send(api_client, "post", "/builds", {"dry_run": True})
    assert response.status_code == 202, response.content
    job = BuildRun.objects.get(pk=response.json()["id"])
    captured = config.data_dir / ".backend" / "jobs" / str(job.pk) / "raw" / "documents/a.md"
    source.write_text("version two")
    send(api_client, "patch", "/settings", {"compilation": {"max_iterations": 7}})
    assert captured.read_text() == "version one"
    assert job.config_snapshot["compilation"]["max_iterations"] == 100
    assert "data_dir" not in job.config_snapshot
    run_attempt(build_runs.claim_next_run())
    job.refresh_from_db()
    assert job.status == "succeeded", job.error
    assert not captured.exists()
    assert source.read_text() == "version two"


def test_queued_cancellation_and_retry_create_distinct_attempts(api_client, config):
    source = config.raw_dir / "documents/a.md"
    source.parent.mkdir()
    source.write_text("original")
    snapshots = config.data_dir / ".backend/jobs"
    response = send(api_client, "post", "/builds", {"dry_run": True})
    first_id = response.json()["id"]
    assert (snapshots / first_id / "raw/documents/a.md").read_text() == "original"
    assert send(api_client, "post", f"/jobs/{first_id}/cancel", {}).json()["status"] == "cancelled"
    assert not (snapshots / first_id).exists()
    source.write_text("revised")
    assert build_runs.claim_next_run() is None
    retried = send(api_client, "post", f"/jobs/{first_id}/retry", {})
    assert retried.status_code == 202, retried.content
    assert retried.json()["id"] != first_id
    assert retried.json()["status"] == "queued"
    assert (snapshots / retried.json()["id"] / "raw/documents/a.md").read_text() == "revised"
    assert BuildRun.objects.get(pk=first_id).status == "cancelled"


def _scan_until(
    watcher: WikiIndexWatcher, config: PipelineConfig, done: Callable[[], bool]
) -> None:
    deadline = time.monotonic() + 5
    while not done():
        assert time.monotonic() < deadline, "Index did not reach the expected state"
        watcher.scan(config)
        time.sleep(0.02)


def test_index_resumes_unfinished_vectors_after_model_outage(
    config: PipelineConfig,
    monkeypatch: pytest.MonkeyPatch,
    publish_ready_model: Callable[[ModelPurpose], None],
) -> None:
    concepts = config.wiki_dir / "concepts"
    concepts.mkdir(exist_ok=True)
    for stem in ("cats", "dogs"):
        (concepts / f"{stem}.md").write_text(f"# {stem}\nPet care")
    requested: list[str] = []
    watcher = WikiIndexWatcher()

    def embed(text: str, role: EmbeddingRole) -> NDArray[np.float32]:
        requested.append(text)
        if len(requested) == 2:
            raise InferenceServerOfflineError("The embedding model stopped.")
        return np.ones(EMBEDDING_MODEL.dimensions, dtype=np.float32)

    monkeypatch.setattr("second_brain.apps.wiki.services.search_index.embed_text", embed)
    refresh_index(config)
    publish_ready_model("embedding")
    _scan_until(watcher, config, lambda: len(requested) == 2)
    assert {hit.stem for hit in SearchIndex(config.search_db_path).search("care")} == {
        "cats",
        "dogs",
    }

    restarted = WikiIndexWatcher()
    index = SearchIndex(config.search_db_path)
    _scan_until(restarted, config, lambda: not index.has_pending_embeddings())
    assert requested[2:] == [requested[1]]
    assert not SearchIndex(config.search_db_path).has_pending_embeddings()
    assert not BuildRun.objects.exists()


@pytest.mark.parametrize("ready_at_restart", [False, True], ids=["offline", "already-ready"])
def test_restart_rebuilds_deleted_index_after_offline_failure(
    config: PipelineConfig,
    monkeypatch: pytest.MonkeyPatch,
    publish_ready_model: Callable[[ModelPurpose], None],
    ready_at_restart: bool,
) -> None:
    (config.wiki_dir / "concepts" / "note.md").write_text("Notes on beekeeping")

    def scan_and_work(watcher: WikiIndexWatcher) -> None:
        watcher.scan(config)
        watcher.scan(config)

    def start_embeddings() -> None:
        publish_ready_model("embedding")
        monkeypatch.setattr(
            "second_brain.apps.wiki.services.search_index.embed_text",
            lambda *args, **kwargs: np.ones(EMBEDDING_MODEL.dimensions, dtype=np.float32),
        )

    scan_and_work(WikiIndexWatcher())
    assert not BuildRun.objects.exists()
    assert search_pages("beekeeping")
    config.search_db_path.unlink()

    restarted = WikiIndexWatcher()
    if ready_at_restart:
        start_embeddings()
    restarted.scan(config)
    restarted.scan(config)
    assert [hit["path"] for hit in search_pages("beekeeping")] == ["concepts/note.md"]
    if not ready_at_restart:
        restarted = WikiIndexWatcher()
        scan_and_work(restarted)
        assert not BuildRun.objects.exists()
        start_embeddings()
        scan_and_work(restarted)

    index = SearchIndex(config.search_db_path)
    _scan_until(restarted, config, lambda: not index.has_pending_embeddings())
    assert [hit.stem for hit in index.semantic_search("hives")] == ["note"]
    attempts = BuildRun.objects.count()
    scan_and_work(restarted)
    assert BuildRun.objects.count() == attempts


def test_recovery_interrupts_only_abandoned_running_jobs(api_client, job_factory):
    running = job_factory(kind="build", status="running")
    queued = job_factory(kind="preview")
    assert build_runs.recover_runs() == 1
    running.refresh_from_db()
    queued.refresh_from_db()
    assert (running.status, queued.status) == ("interrupted", "queued")


def test_progress_and_cancellation_are_attempt_scoped(api_client, job_factory):
    first = job_factory(kind="build", status="running")
    second = job_factory(kind="preview", status="queued")
    try:
        job_progress.bind_job(first.pk)
        job_progress.update_progress(
            phase="compile", current=1, total=4, started_at=job_progress.now_iso()
        )
        build_runs.cancel(second.pk)
        assert not job_progress.stop_requested()
        build_runs.cancel(first.pk)
        assert job_progress.stop_requested()
        second.refresh_from_db()
        assert second.progress == {}
    finally:
        job_progress.bind_job(None)


def test_wiki_read_domain_edit_search_and_history(api_client, config):
    page = config.wiki_dir / "concepts" / "test.md"
    page.write_text("---\ntitle: Test\ntype: concept\ndomains: [old]\n---\n\nSearchable material.")
    assert api_client.get("/v1/wiki/pages").json()[0]["title"] == "Test"
    assert api_client.get("/v1/wiki/content", {"path": "concepts/test.md"}).status_code == 200
    response = send(api_client, "post", "/domains/rename", {"old": "old", "new": "new"})
    assert response.status_code == 200, response.content
    assert response.json()["changed_pages"] == 1
    assert api_client.get("/v1/wiki/search", {"q": "Searchable"}).json()[0]["domains"] == ["new"]
    assert api_client.get("/v1/wiki/history").json()


def test_missing_job_and_unsafe_wiki_path_are_public_errors(api_client):
    assert api_client.get(f"/v1/jobs/{uuid4()}").status_code == 404
    assert api_client.get("/v1/wiki/content", {"path": "../../config.yaml"}).status_code == 400


def test_grouping_preview_without_clustering_needs_no_model(api_client, config):
    source = config.raw_dir / "documents" / "a.md"
    source.parent.mkdir(parents=True)
    source.write_text("A source")
    response = send(api_client, "post", "/grouping-plan/preview", {})
    assert response.status_code == 202
    run_attempt(build_runs.claim_next_run())
    job = BuildRun.objects.get(pk=response.json()["id"])
    assert job.status == "succeeded", job.error
    plan = api_client.get("/v1/grouping-plan").json()
    assert plan["source_count"] == 1
    assert (
        send(
            api_client, "put", "/grouping-plan/overrides", {"split_groups": ["unknown"]}
        ).status_code
        == 400
    )


def test_source_edit_cannot_invalidate_an_active_build(api_client, config):
    path = config.raw_dir / "documents/a.md"
    path.parent.mkdir(parents=True)
    path.write_text("captured")
    assert send(api_client, "post", "/builds", {"dry_run": True}).status_code == 202
    response = api_client.delete("/v1/sources?raw_path=documents/a.md")
    assert response.status_code == 409
    assert path.exists()


def test_wiki_edit_rejects_a_concurrent_writer(api_client, config):
    from second_brain.django_config.vault_storage import vault_lock

    with vault_lock("wiki"):
        response = send(api_client, "post", "/domains/rename", {"old": "a", "new": "b"})
    assert response.status_code == 409


def test_worker_retains_counts_and_marks_failed_results(api_client, monkeypatch):
    monkeypatch.setattr(
        "second_brain.apps.jobs.services.job_execution.execute_job",
        lambda _: {"outcome": "failed", "reason": "Provider unavailable", "completed": 1},
    )
    assert send(api_client, "post", "/builds", {}).status_code == 202
    job = build_runs.claim_next_run()
    run_attempt(job)
    job.refresh_from_db()
    assert job.status == "failed"
    assert job.result["completed"] == 1
    assert job.error == "Provider unavailable"


def test_build_worker_commits_captured_version_and_leaves_newer_version_staged(
    api_client, config, monkeypatch, connected_model
):
    from second_brain.apps.compilation.models import CompiledSource
    from second_brain.apps.compilation.services.agent.loop import RunOutcome, RunResult
    from second_brain.file_hashing import hash_file

    source = config.raw_dir / "documents/a.md"
    source.parent.mkdir(parents=True)
    source.write_text("captured version")
    captured_hash = hash_file(source)
    response = send(api_client, "post", "/builds", {})
    source.write_text("edited after the request")
    observed = []

    def agent(context, sources, **kwargs):
        observed.append((context.raw_dir / sources[0]).read_text())
        page = context.wiki_dir / "concepts" / "built.md"
        page.write_text(
            "---\ntitle: Built\ntype: concept\ndomains: [testing]\n---\n\nCompiled content."
        )
        return RunResult(0.01, RunOutcome.COMPLETED)

    monkeypatch.setattr("second_brain.apps.compilation.services.compiler.run_agent", agent)
    run_attempt(build_runs.claim_next_run())
    job = BuildRun.objects.get(pk=response.json()["id"])
    assert job.status == "succeeded", job.error
    assert job.result["outcome"] == "ok"
    assert observed == ["captured version"]
    assert CompiledSource.objects.get(pk="documents/a.md").content_hash == captured_hash
    assert hash_file(source) != captured_hash
    assert api_client.get("/v1/wiki/history").json()


def test_link_repair_api_passes_detected_renames_and_honors_dry_run(
    api_client, config, monkeypatch
):
    from second_brain.apps.wiki.services import git_history

    page = config.wiki_dir / "concepts" / "references.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("---\ntitle: References\ndomains: []\n---\nSee [[before]].\n")
    monkeypatch.setattr(git_history, "detect_renames", lambda _: {"before": "after"})
    preview = send(api_client, "post", "/wiki/repair-links", {"dry_run": True})
    assert preview.status_code == 200
    assert preview.json() == [{"rel_path": "concepts/references.md", "links_repointed": 1}]
    assert "[[before]]" in page.read_text()
    applied = send(api_client, "post", "/wiki/repair-links", {"dry_run": False})
    assert applied.status_code == 200
    assert "[[after]]" in page.read_text()
