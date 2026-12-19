"""Request-time prerequisites versus failures after an asynchronous build is accepted."""

import json

import pytest

from second_brain.apps.compilation.models import BuildRun
from second_brain.apps.compilation.schemas import JobOut
from second_brain.apps.compilation.services.build_records import BuildStore
from second_brain.apps.compilation.services.build_runs import claim_next_run
from second_brain.apps.compilation.services.clustering.preview import CLUSTERS_FILENAME
from second_brain.apps.compilation.worker import run_attempt
from second_brain.apps.preferences.services.user_settings import update_preferences
from second_brain.cloud_llm.pi import pi_helper
from second_brain.file_hashing import hash_file

CONNECT = "Connect a provider in Settings."
CHOOSE = "Choose a model on the Build tab."
HELPER_FAILED = "The provider helper could not complete the operation."


@pytest.fixture
def staged_document(config):
    path = config.raw_dir / "documents" / "notes.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Notes\n\nAn eligible source.")
    return path


@pytest.fixture
def login(monkeypatch, config):
    """What the provider helper finds in Keychain. Tests change it to move the login."""
    update_preferences({"compilation": {"provider": "anthropic", "model": "claude-sonnet-4-6"}})
    state = {"connected": True, "models": ["claude-sonnet-4-6"]}

    async def helper(command: str, provider: str) -> object:
        if "error" in state:
            raise state["error"]
        if command == "connection-status":
            return {"connected": state["connected"]}
        assert command == "list-models"
        models = state["models"] if state["connected"] else []
        facts = {"contextWindow": 200_000, "price": None}
        return [{"id": model, "name": model, **facts} for model in models]

    monkeypatch.setattr(pi_helper, "run_json", helper)
    return state


def build(api_client, body=None):
    return api_client.post("/v1/builds", data=body or {}, content_type="application/json")


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"connected": False}, CONNECT),
        ({"models": ["another-model"]}, CHOOSE),
    ],
)
def test_a_missing_login_or_model_rejects_the_request_without_a_job_or_copies(
    api_client, config, staged_document, login, change, reason
):
    login.update(change)
    response = build(api_client)
    assert response.status_code == 409
    assert response.json() == {"detail": reason}
    assert not BuildRun.objects.exists()
    assert not list((config.data_dir / ".backend" / "jobs").iterdir())
    assert staged_document.exists()


def test_a_build_needs_a_provider_and_then_a_model_chosen(api_client, staged_document, login):
    update_preferences({"compilation": {"provider": "deepseek"}})
    response = build(api_client)
    assert (response.status_code, response.json()) == (409, {"detail": CHOOSE})
    # A new vault starts with neither. Nothing is asked of the helper for a missing provider.
    update_preferences({"compilation": {"provider": ""}})
    login["error"] = AssertionError("There is no provider to look up")
    response = build(api_client)
    assert (response.status_code, response.json()) == (409, {"detail": CONNECT})


def test_a_failing_helper_is_a_dependency_error_before_acceptance(
    api_client, staged_document, login
):
    login["error"] = pi_helper.PiHelperError(HELPER_FAILED)
    response = build(api_client)
    assert (response.status_code, response.json()) == (503, {"detail": HELPER_FAILED})
    assert not BuildRun.objects.exists()


@pytest.mark.parametrize(
    "route,body",
    [
        ("/builds", {"dry_run": True}),
        ("/grouping-plan/preview", {}),
    ],
)
def test_local_planning_needs_no_login(api_client, staged_document, login, route, body):
    login["error"] = AssertionError("Planning must not read the provider login")
    assert (
        api_client.post(f"/v1{route}", data=body, content_type="application/json").status_code
        == 202
    )


def test_new_preview_can_replace_an_unusable_grouping(api_client, config, staged_document):
    (config.data_dir / CLUSTERS_FILENAME).write_text(json.dumps({"groups": [{}]}))
    response = api_client.post(
        "/v1/grouping-plan/preview", data={}, content_type="application/json"
    )
    assert response.status_code == 202
    run_attempt(claim_next_run())

    plan = api_client.get("/v1/grouping-plan").json()
    assert plan["groups"][0]["members"][0]["rel"] == "documents/notes.md"


def test_build_uses_the_displayed_staged_set_after_turning_off_triage(
    api_client, config, staged_document, triage_store
):
    chat = config.raw_dir / "chatgpt" / "review.md"
    chat.parent.mkdir()
    chat.write_text("A chat still awaiting a manual decision")
    triage_store.record("chatgpt/review.md", "review", 0.5)
    update_preferences({"triage": {"enabled": False}})
    staged = [row["rel"] for row in api_client.get("/v1/state").json()["staged"]]
    assert staged == ["documents/notes.md"]
    response = build(api_client, {"dry_run": True})
    assert response.status_code == 202
    run_attempt(claim_next_run())
    assert BuildRun.objects.get(pk=response.json()["id"]).result["planned_sources"] == staged


@pytest.mark.parametrize("full", [False, True])
def test_full_build_includes_built_and_deferred_versions_but_still_honors_triage(
    api_client, config, build_store, triage_store, full
):
    for name in ("built", "deferred", "kept", "pending", "review", "skip"):
        path = config.raw_dir / "chatgpt" / f"{name}.md"
        path.parent.mkdir(exist_ok=True)
        path.write_text(name)
        if name != "pending":
            verdict = name if name in {"review", "skip"} else "worthwhile"
            triage_store.record(f"chatgpt/{name}.md", verdict, 1.0)
    hidden = config.raw_dir / ".skipped"
    hidden.mkdir()
    (hidden / "old.md").write_text("Hidden copy")
    build_store.mark_compiled({"chatgpt/built.md": hash_file(config.raw_dir / "chatgpt/built.md")})
    build_store.defer_sources(
        {"chatgpt/deferred.md": hash_file(config.raw_dir / "chatgpt/deferred.md")},
        "Too large",
        retryable=False,
    )

    response = build(api_client, {"full": full, "dry_run": True})
    assert response.status_code == 202
    run_attempt(claim_next_run())
    result = BuildRun.objects.get(pk=response.json()["id"]).result
    expected = ["chatgpt/built.md", "chatgpt/deferred.md"] if full else []
    assert result["planned_sources"] == [*expected, "chatgpt/kept.md"]


def test_dry_run_keeps_captured_grouping_and_skips_versions_built_while_queued(api_client, config):
    paths = ["a.md", "b.md", "c.md", "d.md"]
    for path in paths:
        (config.raw_dir / path).write_text(path)
    preview = config.data_dir / CLUSTERS_FILENAME
    group = {"id": "reviewed", "members": [{"rel": path} for path in paths]}
    preview.write_text(json.dumps({"groups": [group]}))
    update_preferences({"clustering": {"max_sources_per_run": 2}})
    response = build(api_client, {"dry_run": True})
    assert response.status_code == 202

    preview.unlink()
    BuildStore().mark_compiled({"b.md": hash_file(config.raw_dir / "b.md")})
    run_attempt(claim_next_run())
    result = api_client.get(f"/v1/jobs/{response.json()['id']}").json()["job"]["result"]
    assert result["planned_sources"] == ["a.md", "c.md", "d.md"]
    assert result["work_units"] == [["a.md", "c.md"], ["d.md"]]


@pytest.mark.parametrize("route", ["/builds", "/grouping-plan/preview"])
def test_empty_request_needs_no_login_and_ignores_later_imports(api_client, config, login, route):
    login["connected"] = False
    response = api_client.post(f"/v1{route}", data={}, content_type="application/json")
    assert response.status_code == 202
    (config.raw_dir / "later.md").write_text("Arrived after submission")

    run_attempt(claim_next_run())

    job = BuildRun.objects.get(pk=response.json()["id"])
    assert job.status == "succeeded", job.error
    if route == "/builds":
        assert job.result["counts"] == {"completed": 0, "deferred": 0, "left": 0}
        assert not (config.wiki_dir / ".git").exists()
    else:
        assert api_client.get("/v1/grouping-plan").json()["groups"] == []


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"connected": False}, CONNECT),
        ({"models": ["another-model"]}, CHOOSE),
        ({"error": pi_helper.PiHelperError(HELPER_FAILED)}, HELPER_FAILED),
    ],
)
def test_accepted_job_can_fail_later_and_reports_the_same_reason_in_logs_and_api(
    api_client, config, staged_document, login, caplog, change, reason
):
    # A saved login allows acceptance without contacting the provider. Removing it
    # or its model before the worker starts must still fail the accepted job.
    response = build(api_client)
    assert response.status_code == 202
    job_id = response.json()["id"]

    login.update(change)
    run_attempt(claim_next_run())
    detail = api_client.get(f"/v1/jobs/{job_id}")
    assert detail.status_code == 200  # Successfully reading a failed job is a successful request.
    assert detail.json()["job"]["status"] == "failed"
    assert detail.json()["job"]["error"] == reason
    assert not (config.data_dir / ".backend/jobs" / job_id).exists()
    assert staged_document.is_file()
    assert f"Job {job_id} (build) failed: {reason}" in caplog.text
    snapshot = api_client.get("/v1/desktop-state").json()
    assert snapshot["jobs"][0]["job"]["error"] == reason


@pytest.mark.django_db
def test_job_serialization_omits_internal_payload_and_config() -> None:
    job = BuildRun.objects.create(kind="build", config_snapshot={"model": "example"})
    serialized = JobOut.from_orm(job).model_dump(mode="json")
    assert serialized["status"] == "queued"
    assert "payload" not in serialized
    assert "config_snapshot" not in serialized
