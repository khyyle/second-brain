"""Exercise real API-to-service-to-worker flows in an isolated vault."""

from collections.abc import Callable
from uuid import uuid4

import numpy as np
import pytest
from django.test import Client
from numpy.typing import NDArray

from second_brain.apps.inference.catalog import EMBEDDING_MODEL, ModelPurpose
from second_brain.apps.inference.errors import InferenceServerOfflineError
from second_brain.apps.inference.services.worker_client import EmbeddingRole
from second_brain.apps.jobs.models import Job
from second_brain.apps.jobs.services import job_progress, job_queue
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
    job = job_queue.claim_next_job("ingest")
    assert str(job.pk) == response.json()["job"]["id"]
    run_attempt(job)
    job.refresh_from_db()
    assert job.status == "succeeded", job.error
    assert Source.objects.get().status == "complete"
    assert original.exists()
    assert list(config.raw_dir.rglob("*.md"))
    detail = api_client.get(f"/v1/jobs/{job.pk}").json()
    assert detail["job"]["result"]["completed"] == 1
    assert "payload" not in detail["job"] and "config_snapshot" not in detail["job"]


def test_build_does_not_wait_for_or_pick_up_inflight_imports(api_client, config, tmp_path):
    ready = config.raw_dir / "documents/ready.md"
    ready.parent.mkdir()
    ready.write_text("Already staged when Build is pressed")
    incoming = tmp_path / "later.md"
    incoming.write_text("Still waiting for a parser when Build is pressed")
    assert send(api_client, "post", "/imports", {"paths": [str(incoming)]}).status_code == 202

    response = send(api_client, "post", "/builds", {"dry_run": True})
    assert response.status_code == 202
    job = Job.objects.get(pk=response.json()["id"])
    run_attempt(job_queue.claim_next_job("ingest"))
    assert (ready.parent / "later.md").is_file()
    run_attempt(job_queue.claim_next_job("build"))
    job.refresh_from_db()
    assert job.result["planned_sources"] == ["documents/ready.md"]


def test_build_captures_bytes_and_preferences_before_worker_runs(api_client, config):
    source = config.raw_dir / "documents" / "a.md"
    source.parent.mkdir(parents=True)
    source.write_text("version one")
    response = send(api_client, "post", "/builds", {"dry_run": True})
    assert response.status_code == 202, response.content
    job = Job.objects.get(pk=response.json()["id"])
    captured = config.data_dir / ".backend" / "jobs" / str(job.pk) / "raw" / "documents/a.md"
    source.write_text("version two")
    send(api_client, "patch", "/settings", {"compilation": {"max_iterations": 7}})
    assert captured.read_text() == "version one"
    assert job.config_snapshot["compilation"]["max_iterations"] == 100
    assert "data_dir" not in job.config_snapshot
    run_attempt(job_queue.claim_next_job("build"))
    job.refresh_from_db()
    assert job.status == "succeeded", job.error


def test_queued_cancellation_and_retry_create_distinct_attempts(api_client):
    response = send(api_client, "post", "/ingestion/runs", {"drops_only": True})
    first_id = response.json()["id"]
    assert send(api_client, "post", f"/jobs/{first_id}/cancel", {}).json()["status"] == "cancelled"
    assert job_queue.claim_next_job("ingest") is None
    retried = send(api_client, "post", f"/jobs/{first_id}/retry", {})
    assert retried.status_code == 202, retried.content
    assert retried.json()["id"] != first_id
    assert str(Job.objects.get(pk=retried.json()["id"]).retry_of_id) == first_id
    assert Job.objects.get(pk=first_id).status == "cancelled"


@pytest.mark.parametrize("automatic", [False, True], ids=["explicit-retry", "model-ready"])
def test_index_job_retry_resumes_after_model_outage(
    api_client: Client,
    config: PipelineConfig,
    monkeypatch: pytest.MonkeyPatch,
    publish_ready_model: Callable[[ModelPurpose], None],
    automatic: bool,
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
            if automatic:
                # Readiness can arrive before the old attempt has recorded its failure.
                publish_ready_model("embedding")
                watcher.scan(config)
                assert Job.objects.count() == 1
            raise InferenceServerOfflineError("The embedding model stopped.")
        return np.ones(EMBEDDING_MODEL.dimensions, dtype=np.float32)

    monkeypatch.setattr("second_brain.apps.wiki.services.search_index.embed_text", embed)
    refresh_index(config)
    first = job_queue.claim_next_job("build")
    assert first is not None
    run_attempt(first)
    first.refresh_from_db()
    assert first.status == "failed"
    assert first.error == "The embedding model stopped."
    assert {hit.stem for hit in SearchIndex(config.search_db_path).search("care")} == {
        "cats",
        "dogs",
    }

    if automatic:
        watcher.scan(config)
        watcher.scan(config)
    else:
        response = api_client.post(f"/v1/jobs/{first.pk}/retry")
        assert response.status_code == 202
    retried = job_queue.claim_next_job("build")
    assert retried is not None and retried.retry_of_id == first.pk
    run_attempt(retried)
    retried.refresh_from_db()
    assert retried.status == "succeeded", retried.error
    assert retried.result == {"embedded_pages": 1}
    assert requested[2:] == [requested[1]]
    if automatic:
        watcher.scan(config)
        assert Job.objects.count() == 2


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
        if job := job_queue.claim_next_job("build"):
            run_attempt(job)

    def start_embeddings() -> None:
        publish_ready_model("embedding")
        monkeypatch.setattr(
            "second_brain.apps.wiki.services.search_index.embed_text",
            lambda *args, **kwargs: np.ones(EMBEDDING_MODEL.dimensions, dtype=np.float32),
        )

    scan_and_work(WikiIndexWatcher())
    assert Job.objects.get(kind="index").status == Job.Status.FAILED
    assert search_pages("beekeeping")
    config.search_db_path.unlink()

    restarted = WikiIndexWatcher()
    if ready_at_restart:
        start_embeddings()
    restarted.scan(config)
    restarted.scan(config)
    assert not config.search_db_path.exists()
    repair = job_queue.claim_next_job("build")
    assert repair is not None
    run_attempt(repair)
    assert [hit["path"] for hit in search_pages("beekeeping")] == ["concepts/note.md"]
    if not ready_at_restart:
        restarted = WikiIndexWatcher()
        scan_and_work(restarted)
        assert Job.objects.count() == 2
        start_embeddings()
        scan_and_work(restarted)

    index = SearchIndex(config.search_db_path)
    assert [hit.stem for hit in index.semantic_search("hives")] == ["note"]
    attempts = Job.objects.count()
    scan_and_work(restarted)
    assert Job.objects.count() == attempts


def test_recovery_marks_only_abandoned_running_lane_jobs(api_client, job_factory):
    running = job_factory(kind="build", lane="build", status="running")
    queued = job_factory(kind="build", lane="build")
    other = job_factory(kind="ingest", lane="ingest", status="running")
    assert job_queue.recover_lane("build") == 1
    running.refresh_from_db()
    queued.refresh_from_db()
    other.refresh_from_db()
    assert (running.status, queued.status, other.status) == ("interrupted", "queued", "running")


@pytest.mark.parametrize("stop", ["cancelled", "interrupted", "timeout", "cancel-during-outage"])
def test_model_readiness_preserves_stopped_index_until_a_new_edit(
    config, publish_ready_model, stop
):
    page = config.wiki_dir / "concepts" / "cats.md"
    page.write_text("# Cats")
    refresh_index(config)
    job = Job.objects.get()
    if stop == "cancelled":
        job_queue.cancel(job.pk)
    else:
        job_queue.claim_next_job("build")
        if stop == "interrupted":
            job_queue.recover_lane("build")
        elif stop == "timeout":
            Job.objects.update(status=Job.Status.FAILED, error="Local inference timed out.")
        else:
            job_queue.cancel(job.pk)
            Job.objects.update(status=Job.Status.FAILED, result={"waiting_for": "embedding"})

    publish_ready_model("embedding")
    watcher = WikiIndexWatcher()
    watcher.scan(config)
    watcher.scan(config)
    assert Job.objects.count() == 1

    page.write_text("# Cats\nAn edit made after the stopped attempt.")
    watcher.scan(config)
    watcher.scan(config)
    assert Job.objects.filter(kind="index", status=Job.Status.QUEUED).count() == 1


def test_progress_and_cancellation_are_attempt_scoped(api_client, job_factory):
    first = job_factory(kind="build", lane="build", status="running")
    second = job_factory(kind="ingest", lane="ingest", status="running")
    try:
        job_progress.bind_job(first.pk)
        job_progress.update_progress(
            phase="compile", current=1, total=4, started_at=job_progress.now_iso()
        )
        job_queue.cancel(second.pk)
        assert not job_progress.stop_requested()
        job_queue.cancel(first.pk)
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
    run_attempt(job_queue.claim_next_job("build"))
    job = Job.objects.get(pk=response.json()["id"])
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
        lambda _: {"outcome": "failed", "reason": "Local triage unavailable", "completed": 1},
    )
    job_queue.enqueue_job("ingest", {})
    job = job_queue.claim_next_job("ingest")
    run_attempt(job)
    job.refresh_from_db()
    assert job.status == "failed"
    assert job.result["completed"] == 1
    assert job.error == "Local triage unavailable"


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
    run_attempt(job_queue.claim_next_job("build"))
    job = Job.objects.get(pk=response.json()["id"])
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
