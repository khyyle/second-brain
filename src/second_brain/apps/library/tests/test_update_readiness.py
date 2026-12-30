"""The updater checks current work while holding the vault's exclusive update lock."""

import fcntl
from collections.abc import Callable
from pathlib import Path

import pytest
from django.test import Client

from second_brain.apps.compilation.models import BuildRun
from second_brain.apps.library.models import Source
from second_brain.django_config.vault_storage import vault_lock
from second_brain.pipeline_config import PipelineConfig

URL = "/v1/update-readiness"


def test_readiness_requires_authentication(client: Client) -> None:
    assert client.get(URL).status_code == 401


def test_idle_vault_with_conflicting_skipped_file_is_ready(
    api_client: Client, raw_file: Callable[..., Path], django_assert_max_num_queries: Callable
) -> None:
    raw_file("documents/note.md")
    raw_file("documents/note.md", skipped=True)
    assert api_client.get("/v1/desktop-state").status_code == 409

    with vault_lock("update", blocking=False), django_assert_max_num_queries(2):
        response = api_client.get(URL)
    assert response.json() == {"ready": True, "reason": ""}
    assert "no-store" in response["Cache-Control"]


@pytest.mark.parametrize(("kind", "status"), [("build", "queued"), ("preview", "running")])
def test_active_jobs_block_updates(
    api_client: Client, job_factory: Callable[..., BuildRun], kind: str, status: str
) -> None:
    job = job_factory(kind=kind, status=status)
    response = api_client.get(URL).json()
    assert response["ready"] is False and response["reason"].startswith("Wait for ")
    job.status = "failed"
    job.save()
    assert api_client.get(URL).json() == {"ready": True, "reason": ""}


@pytest.mark.parametrize("status", ["pending", "processing"])
def test_only_managed_active_imports_block_updates(
    api_client: Client, config: PipelineConfig, source_record: Callable[..., Source], status: str
) -> None:
    source_record("documents/legacy.md", status=status)
    drop = config.drops_dir / "documents/note.md"
    row = source_record("documents/note.md", file_path=str(drop), status=status)
    response = api_client.get(URL).json()
    assert response["ready"] is False and "import" in response["reason"]
    row.status = "failed"
    row.save()
    assert api_client.get(URL).json()["ready"] is True


def test_idle_triage_error_does_not_block_updates(
    api_client: Client, config: PipelineConfig
) -> None:
    status = config.data_dir / ".backend/ingest-worker.json"
    status.parent.mkdir(exist_ok=True)
    status.write_text('{"current_source":null,"started_at":null,"error":"Offline"}')
    assert api_client.get(URL).json() == {"ready": True, "reason": ""}


def test_update_excludes_new_requests_but_shared_admissions_can_overlap(
    api_client: Client,
    config: PipelineConfig,
    tmp_path: Path,
    source_record: Callable[..., Source],
) -> None:
    original = tmp_path / "new.md"
    original.write_text("new")
    drop = config.drops_dir / "documents/retry.md"
    drop.write_text("retry")
    source_record("documents/retry.md", file_path=str(drop), status="failed")
    requests = [
        ("/v1/builds", {"dry_run": True}),
        ("/v1/grouping-plan/preview", {}),
        ("/v1/imports", {"paths": [str(original)]}),
        ("/v1/imports/retry", {"file_path": str(drop)}),
        ("/v1/assistant-tools/capture_note", {"args": ["note"]}),
    ]
    lock = config.data_dir / ".backend/locks/update.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert api_client.get(URL).json()["ready"] is True
        for url, payload in requests:
            response = api_client.post(url, payload, content_type="application/json")
            assert response.status_code == 409, url
        assert not BuildRun.objects.exists()
        assert Source.objects.get().status == "failed"
        assert list(config.drops_dir.rglob("*.md")) == [drop]
        fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        response = api_client.post("/v1/builds", {}, content_type="application/json")
        assert response.status_code == 202
