"""Source eligibility, routing, and concurrent manual curation."""

from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

from second_brain.apps.ingestion.services.triage import classification
from second_brain.apps.ingestion.services.triage.pipeline import (
    find_untriaged_sources,
    triage_source,
    worthwhile_sources,
)
from second_brain.apps.ingestion.services.triage.triage_decisions import TriageStore
from second_brain.apps.library.models import TriageDecision
from second_brain.apps.library.services.manual_triage import update_decisions
from second_brain.pipeline_config import PipelineConfig

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def chat(config: PipelineConfig) -> Path:
    chat = config.raw_dir / "chatgpt/chat.md"
    chat.parent.mkdir()
    chat.write_text("body " * 300)
    return chat


@pytest.mark.parametrize("verdict", ["worthwhile", "review", "skip"])
def test_only_undecided_chats_are_classified_and_routed(
    config: PipelineConfig, chat: Path, monkeypatch: pytest.MonkeyPatch, verdict: str
) -> None:
    rel = "chatgpt/chat.md"
    doc = config.raw_dir / "documents/doc.md"
    doc.parent.mkdir()
    doc.touch()
    assert find_untriaged_sources(config, TriageStore()) == [rel]
    assert worthwhile_sources(config, [rel, "documents/doc.md"]) == ["documents/doc.md"]
    generate = Mock(return_value=f'{{"decision":"{verdict}", "confidence":0.9}}')
    monkeypatch.setattr(classification, "generate_json", generate)

    assert triage_source(config, rel, Event()) == verdict
    assert triage_source(config, rel, Event()) is None
    assert find_untriaged_sources(config, TriageStore()) == []
    generate.assert_called_once()
    assert worthwhile_sources(config, [rel]) == ([rel] if verdict == "worthwhile" else [])
    assert chat.exists() == (verdict != "skip")
    if verdict == "skip":
        assert (config.raw_dir / ".skipped" / rel).read_text() == "body " * 300
    if verdict == "review":
        assert (config.inbox_dir / chat.name).read_text() == "body " * 300


@pytest.mark.parametrize("manual", ["worthwhile", "skip"])
def test_manual_edit_during_classification_wins(
    config: PipelineConfig, chat: Path, monkeypatch: pytest.MonkeyPatch, manual: str
) -> None:
    rel = "chatgpt/chat.md"

    def generate(*args: object, **kwargs: object) -> str:
        # This takes the nonblocking raw-sources lock; inference cannot be holding it.
        update_decisions(config, [rel], manual)
        return '{"decision":"review", "confidence":0.9}'

    monkeypatch.setattr(classification, "generate_json", generate)
    assert triage_source(config, rel, Event()) is None
    saved = TriageDecision.objects.get(pk=rel)
    assert (saved.decision, saved.reason) == (manual, "manual override")
    assert chat.exists() == (manual != "skip")
    assert not (config.inbox_dir / chat.name).exists()


@pytest.mark.parametrize("interrupt", ["replace", "remove", "stop"])
def test_stale_result_does_not_record_move_or_copy(
    config: PipelineConfig, chat: Path, monkeypatch: pytest.MonkeyPatch, interrupt: str
) -> None:
    rel = "chatgpt/chat.md"
    stop = Event()

    def generate(*args: object, **kwargs: object) -> str:
        if interrupt == "remove":
            chat.unlink()
        elif interrupt == "replace":
            chat.write_text("edit " * 300)  # Same size as the classified source.
        else:
            stop.set()
        return '{"decision":"skip", "confidence":0.9}'

    monkeypatch.setattr(classification, "generate_json", generate)
    assert triage_source(config, rel, stop) is None
    assert not TriageDecision.objects.exists()
    assert not (config.raw_dir / ".skipped" / rel).exists()
    assert chat.exists() == (interrupt != "remove")


def test_disabled_triage_does_not_hold_undecided_chats(config: PipelineConfig, chat: Path) -> None:
    config = config.model_copy(
        update={"triage": config.triage.model_copy(update={"enabled": False})}
    )
    assert find_untriaged_sources(config, TriageStore()) == []
    assert worthwhile_sources(config, ["chatgpt/chat.md"]) == ["chatgpt/chat.md"]
