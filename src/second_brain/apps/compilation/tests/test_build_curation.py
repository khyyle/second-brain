"""Queued builds finalize only the curation present when they were submitted."""

import json

import pytest

from second_brain.apps.compilation.models import BuildRun
from second_brain.apps.compilation.services.agent.loop import RunOutcome, RunResult
from second_brain.apps.compilation.services.build_runs import claim_next_run
from second_brain.apps.compilation.worker import run_attempt
from second_brain.apps.ingestion.services.source_manifest import Manifest


@pytest.fixture
def curation(config, connected_model, triage_store):
    source = config.raw_dir / "documents" / "notes.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("An eligible source")
    skipped = config.raw_dir / ".skipped" / "chatgpt" / "discarded.md"
    skipped.parent.mkdir(parents=True)
    skipped.write_text("Skipped conversation")
    triage_store.record("chatgpt/discarded.md", "skip", 1.0)
    plan = config.data_dir / ".clusters.json"
    plan.write_text(json.dumps({"groups": []}))
    return source, skipped, plan


@pytest.mark.parametrize(
    "change", [None, "source", "skipped", "plan", "ingestion_active", "legacy_pending"]
)
def test_completed_job_cleans_only_unchanged_curation(
    api_client, config, curation, monkeypatch, change
):
    source, skipped, plan = curation
    monkeypatch.setattr(
        "second_brain.apps.compilation.services.compiler.run_agent",
        lambda *args, **kwargs: RunResult(0.01, RunOutcome.COMPLETED),
    )
    response = api_client.post("/v1/builds", data={}, content_type="application/json")
    assert response.status_code == 202
    if change == "source":
        source.write_text("Newly ingested version")
    elif change == "skipped":
        (skipped.parent / "new.md").write_text("Newly skipped chat")
    elif change == "plan":
        plan.write_text(json.dumps({"groups": [], "new_preview": True}))

    if change == "legacy_pending":
        original = config.data_dir.parent / "legacy.md"
        original.write_text("Old external input")
        Manifest().record_pending(original, "documents")
    if change == "ingestion_active":
        drop = config.drops_dir / "chatgpt" / "archive.json"
        drop.write_text("[]")
        row = Manifest().record_pending(drop, "chatgpt")
        row.status = "processing"
        row.save(update_fields=["status"])
    run_attempt(claim_next_run())

    job = BuildRun.objects.get(pk=response.json()["id"])
    assert job.status == "succeeded", job.error
    assert job.result["sources_compiled"] == 1
    assert job.result["counts"] == {"completed": 1, "deferred": 0, "left": 0}
    changed = change not in (None, "legacy_pending")
    assert skipped.exists() is changed
    assert plan.exists() is changed
    assert source.exists()


@pytest.mark.parametrize("dry_run", [True, False])
def test_planning_and_failed_jobs_preserve_curation(api_client, curation, monkeypatch, dry_run):
    _, skipped, plan = curation
    monkeypatch.setattr(
        "second_brain.apps.compilation.services.compiler.run_agent",
        lambda *args, **kwargs: RunResult(0.01, RunOutcome.FAILED, "Provider unavailable."),
    )
    response = api_client.post(
        "/v1/builds", data={"dry_run": dry_run}, content_type="application/json"
    )
    assert response.status_code == 202
    run_attempt(claim_next_run())
    job = BuildRun.objects.get(pk=response.json()["id"])
    assert job.status == ("succeeded" if dry_run else "failed")
    if not dry_run:
        assert job.error == "Provider unavailable."
    assert skipped.exists()
    assert plan.exists()
