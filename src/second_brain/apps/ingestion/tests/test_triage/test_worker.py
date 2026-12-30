"""Drive the triage thread in a disposable vault; no generation server required."""

import os
from datetime import datetime
from threading import Event, Thread
from unittest.mock import Mock

import pytest
from django.test import Client

from second_brain.apps.inference.errors import (
    InferenceServerOfflineError,
    InferenceUnavailableError,
)
from second_brain.apps.inference.services.worker_status import WorkerStatus, write_worker_status
from second_brain.apps.ingestion.services.triage import classification, worker
from second_brain.apps.ingestion.services.triage.triage_decisions import TriageStore
from second_brain.apps.preferences.services.user_settings import update_preferences
from second_brain.django_config.errors import ConflictError
from second_brain.django_config.paths import get_vault_paths
from second_brain.django_config.vault_storage import vault_lock
from second_brain.pipeline_config import PipelineConfig

pytestmark = pytest.mark.django_db(transaction=True)


def _ready() -> None:
    write_worker_status(
        get_vault_paths().backend_dir,
        WorkerStatus(
            purpose="generation",
            model="test",
            pid=os.getpid(),
            server_pid=os.getpid(),
            port=8000,
            phase="ready",
        ),
    )


def _chat(config: PipelineConfig, name: str) -> None:
    path = config.raw_dir / "chatgpt" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(name + " content" * 300)


def test_thread_processes_chats_on_readiness_wake_and_periodic_rescan(
    config: PipelineConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _chat(config, "initial.md")
    status_file = get_vault_paths().backend_dir / "ingest-worker.json"
    status_file.parent.mkdir(exist_ok=True)
    status_file.write_text('{"current_source":"stale.md","started_at":null,"error":null}')
    assert worker.read_triage_status() is not None
    stop, wake = Event(), Event()
    statuses: list[dict | None] = []
    # Signal after the worker finishes a pass, not just after the model returns.
    idle_after = [Event() for _ in range(4)]
    real_wait = wake.wait

    def wait(seconds: float) -> bool:
        idle_after[len(statuses)].set()
        return real_wait(seconds)

    monkeypatch.setattr(wake, "wait", wait)
    monkeypatch.setattr(worker, "_MODEL_POLL_SECONDS", 0.1)

    def generate(*args: object, **kwargs: object) -> str:
        statuses.append(worker.read_triage_status())
        return '{"decision":"worthwhile", "confidence":1}'

    monkeypatch.setattr(classification, "generate_json", generate)
    thread = Thread(target=worker.run_triage, args=(stop, wake), daemon=True)
    thread.start()
    try:
        assert idle_after[0].wait(3)  # Offline: no call and stale status removed.
        assert statuses == []
        assert not status_file.exists()
        _ready()  # Becoming ready needs neither a job nor a wake.
        assert idle_after[1].wait(3)
        assert not status_file.exists()
        assert TriageStore().get_decisions() == {"chatgpt/initial.md": "worthwhile"}
        _chat(config, "published.md")
        # First idle wait is the real 30 seconds. Only the publication can wake it.
        monkeypatch.setattr(worker, "_RESCAN_SECONDS", 0.1)
        wake.set()
        assert idle_after[2].wait(3)
        _chat(config, "added-by-hand.md")  # No wake for files placed directly in raw/.
        assert idle_after[3].wait(3)
    finally:
        stop.set()
        wake.set()
        thread.join(timeout=3)

    assert not thread.is_alive()
    assert not status_file.exists()
    assert [s["current_source"] for s in statuses] == [
        "chatgpt/initial.md",
        "chatgpt/published.md",
        "chatgpt/added-by-hand.md",
    ]
    assert all(s["error"] is None and datetime.fromisoformat(s["started_at"]) for s in statuses)
    assert set(TriageStore().get_decisions().values()) == {"worthwhile"}


def test_update_waits_for_triage_even_if_the_activity_file_disappears(
    config: PipelineConfig, api_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready()
    _chat(config, "a.md")
    stop, wake = Event(), Event()
    monkeypatch.setattr(wake, "wait", lambda _delay: stop.set())
    monkeypatch.setattr(stop, "wait", lambda _delay: pytest.fail("unexpected triage backoff"))
    checks = []

    def generate(*args: object, **kwargs: object) -> str:
        checks.append(api_client.get("/v1/update-readiness").json())
        worker.clear_triage_status()
        with pytest.raises(ConflictError), vault_lock("update", blocking=False):
            pytest.fail("Update started during inference")
        return '{"decision":"worthwhile", "confidence":1}'

    monkeypatch.setattr(classification, "generate_json", generate)
    worker.run_triage(stop, wake)
    with vault_lock("update", blocking=False):
        assert api_client.get("/v1/update-readiness").json()["ready"] is True
    assert checks[0]["ready"] is False and "triage" in checks[0]["reason"]
    assert TriageStore().get_decisions() == {"chatgpt/a.md": "worthwhile"}


def test_triage_defers_new_chats_during_an_update(
    config: PipelineConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready()
    _chat(config, "a.md")
    stop, wake = Event(), Event()
    monkeypatch.setattr(wake, "wait", lambda _delay: stop.set())
    generate = Mock(return_value='{"decision":"worthwhile", "confidence":1}')
    monkeypatch.setattr(classification, "generate_json", generate)
    with vault_lock("update", blocking=False):
        worker.run_triage(stop, wake)
    generate.assert_not_called()


def test_retry_delays_are_bounded_ignore_wakes_and_reset_after_progress(
    config: PipelineConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready()
    _chat(config, "a.md")
    _chat(config, "b.md")
    success = '{"decision":"worthwhile", "confidence":1}'
    generate = Mock(
        side_effect=[InferenceServerOfflineError("Offline.")] * 8
        + [success, InferenceUnavailableError("Busy."), success]
    )
    monkeypatch.setattr(classification, "generate_json", generate)
    stop, wake = Event(), Event()
    retries = []

    def retry(seconds: float) -> bool:
        retries.append((seconds, worker.read_triage_status()))
        wake.set()  # More parses during an outage must not defeat the retry delay.
        return False  # Advance the clock without waiting minutes.

    monkeypatch.setattr(stop, "wait", retry)
    monkeypatch.setattr(wake, "wait", lambda _delay: stop.set())
    worker.run_triage(stop, wake)

    assert [delay for delay, _ in retries] == [5, 10, 20, 40, 80, 160, 300, 300, 5]
    assert [status for _, status in retries] == [
        {"current_source": None, "started_at": None, "error": reason}
        for reason in ["Offline."] * 8 + ["Busy."]
    ]
    assert TriageStore().get_decisions() == {
        "chatgpt/a.md": "worthwhile",
        "chatgpt/b.md": "worthwhile",
    }
    assert worker.read_triage_status() is None


def test_disabled_triage_sleeps_even_when_model_ready(
    config: PipelineConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _chat(config, "a.md")
    _ready()
    update_preferences({"triage": {"enabled": False}})
    stop, wake = Event(), Event()
    wait = Mock(side_effect=lambda _delay: stop.set())
    monkeypatch.setattr(wake, "wait", wait)
    worker.run_triage(stop, wake)
    wait.assert_called_once_with(30)
    assert not TriageStore().get_decisions()
