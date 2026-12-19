"""The compiler checkpoints completed conversations and handles unfinished builds."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from second_brain.apps.compilation.services import compiler
from second_brain.apps.compilation.services.agent.loop import RunOutcome, RunResult
from second_brain.apps.compilation.services.build_log import BUILD_LOG_FILENAME
from second_brain.apps.compilation.services.build_records import BuildStore
from second_brain.apps.compilation.services.compiler import CompilationOutcome
from second_brain.apps.compilation.tests.fakes import (
    Turn,
    finished,
    install_fake,
    no_reply,
    tool_call,
    tool_use,
)
from second_brain.apps.preferences.services.agent_provider import model_selection
from second_brain.apps.wiki.services.git_history import commit_all
from second_brain.apps.wiki.services.wiki_structure import serialize_page
from second_brain.django_config.errors import DependencyError
from second_brain.errors import CRASH_REASON
from second_brain.pipeline_config import CompilationConfig, PipelineConfig

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("connected_model")]


def test_expected_failure_inside_a_conversation_keeps_its_reason(
    config,
    monkeypatch,
    read_job_progress,
):
    restored = []
    units = _single_source_units(config, "notes.md")
    monkeypatch.setattr(compiler, "_git_commit", lambda _: None)
    monkeypatch.setattr(compiler, "_git_restore", lambda _: restored.append(True))

    def unavailable(*args, **kwargs):
        raise DependencyError("Keychain denied access to the provider credential.")

    monkeypatch.setattr(compiler, "run_agent", unavailable)
    result = compiler.run_compilation(config, units)
    assert result["outcome"] == CompilationOutcome.FAILED
    assert result["reason"] == "Keychain denied access to the provider credential."
    assert restored == [True]


def _build_config(tmp_path: Path) -> PipelineConfig:
    config = PipelineConfig(
        data_dir=tmp_path / "sb",
        compilation=CompilationConfig(max_cost_per_build_usd=2.0),
    )
    config.ensure_directories()
    return config


def _single_source_units(config: PipelineConfig, *paths: str) -> list[list[str]]:
    """Write one source per conversation."""
    for rel in paths:
        (config.raw_dir / rel).write_text(f"# {rel}\n", encoding="utf-8")
    return [[rel] for rel in paths]


def test_tool_turns_stay_uncommitted_until_the_conversation_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_job_progress
) -> None:
    config = _build_config(tmp_path)
    config = config.model_copy(
        update={"compilation": config.compilation.model_copy(update={"explore_tools": False})}
    )
    units = _single_source_units(config, "a.md", "b.md")
    build_store = BuildStore()
    checkpoints: list[set[str]] = []
    rebuilds: list[Path] = []
    monkeypatch.setattr(
        compiler, "_git_commit", lambda _wiki: checkpoints.append(set(build_store.get_compiled()))
    )

    def rebuild(wiki: Path) -> dict:
        rebuilds.append(wiki)
        return {}

    monkeypatch.setattr(compiler, "rebuild_structure", rebuild)

    def write(title: str) -> Turn:
        page = {
            "type": "concept",
            "title": title,
            "domains": ["testing"],
            "body": f"# {title}\n\nSource content.",
        }
        return tool_use(tool_call("write_page", page, f"write-{title.lower()}"))

    def finish(title: str, compiled: set[str], commits: list[set[str]]) -> Turn:
        assert (config.wiki_dir / "concepts" / f"{title.lower()}.md").exists()
        assert set(build_store.get_compiled()) == compiled
        assert checkpoints == commits
        assert rebuilds == []
        return finished()

    turns = install_fake(
        monkeypatch,
        write("Alpha"),
        lambda _context: finish("Alpha", set(), [set()]),
        write("Beta"),
        lambda _context: finish("Beta", {"a.md"}, [set(), set()]),
    )

    stats = compiler.run_compilation(config, units)

    assert len(turns.contexts) == 4
    assert stats["sources_compiled"] == 2
    assert checkpoints == [set(), set(), {"a.md"}, {"a.md", "b.md"}]
    assert rebuilds == [config.wiki_dir]


@pytest.mark.parametrize(
    "outcome",
    [
        RunOutcome.EXHAUSTED,
        RunOutcome.COST_CAPPED,
        RunOutcome.TOO_LARGE,
        RunOutcome.FAILED,
        RunOutcome.STOPPED,
        RunOutcome.PROVIDER_FAILED,
    ],
)
def test_an_unfinished_conversation_restores_saved_pages_and_removes_new_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: RunOutcome
) -> None:
    config = _build_config(tmp_path)
    units = _single_source_units(config, "a.md")
    saved_page = config.wiki_dir / "concepts/saved.md"
    saved_page.parent.mkdir(exist_ok=True)
    original = serialize_page({"title": "Saved", "domains": ["testing"]}, "Saved content.")
    saved_page.write_text(original, encoding="utf-8")
    assert commit_all(config.wiki_dir, "test: save the existing wiki")
    new_page = config.wiki_dir / "concepts/unfinished.md"

    def leave_unfinished_edits(
        _config: PipelineConfig, _sources: list[str], **_kwargs: Any
    ) -> RunResult:
        saved_page.write_text("Unfinished rewrite.", encoding="utf-8")
        new_page.write_text("Unfinished page.", encoding="utf-8")
        return RunResult(0.1, outcome, "The conversation did not finish.")

    monkeypatch.setattr(compiler, "run_agent", leave_unfinished_edits)

    stats = compiler.run_compilation(config, units)

    assert stats["sources_compiled"] == 0
    assert BuildStore().get_compiled() == {}
    assert saved_page.read_text(encoding="utf-8") == original
    assert not new_page.exists()


def test_build_stops_when_cost_cap_reached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_job_progress
) -> None:
    """run_compilation stops before the source that would cross the cost cap."""
    config = _build_config(tmp_path)

    units = _single_source_units(config, "a.md", "b.md", "c.md")
    monkeypatch.setattr(compiler, "rebuild_structure", lambda *_: {})
    monkeypatch.setattr(compiler, "_git_commit", lambda *_: None)

    runs: list[str] = []

    def fake_run_agent(_config, unit, **_kwargs) -> RunResult:
        runs.append(unit[0])
        return RunResult(1.0, RunOutcome.COMPLETED)

    monkeypatch.setattr(compiler, "run_agent", fake_run_agent)

    stats = compiler.run_compilation(config, units)

    # a -> $1, b -> $2, then cumulative ($2) hits the cap before c.
    assert runs == ["a.md", "b.md"]
    assert stats["sources_compiled"] == 2
    assert stats["outcome"] is CompilationOutcome.CAPPED
    assert stats["reason"] == "Reached the spend cap per build with 1 source left."
    assert stats["counts"] == {"completed": 2, "deferred": 0, "left": 1}


def test_the_heartbeat_names_the_group_being_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_job_progress
) -> None:
    config = _build_config(tmp_path)

    for name in ("a.md", "b.md", "c.md"):
        (config.raw_dir / name).write_text(name)
    monkeypatch.setattr(compiler, "rebuild_structure", lambda *_: {})
    monkeypatch.setattr(compiler, "_git_commit", lambda *_: None)

    heartbeat_sources: list[list[str]] = []

    def fake_run_agent(_config, unit, **_kwargs) -> RunResult:
        heartbeat = read_job_progress()
        heartbeat_sources.append(heartbeat["current_sources"])
        return RunResult(0.0, RunOutcome.COMPLETED)

    monkeypatch.setattr(compiler, "run_agent", fake_run_agent)

    stats = compiler.run_compilation(config, [["a.md", "b.md"], ["c.md"]])

    assert heartbeat_sources == [["a.md", "b.md"], ["c.md"]]
    assert stats["sources_compiled"] == 3
    assert read_job_progress()["running"] is False


def test_only_committed_groups_reach_the_build_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_job_progress
) -> None:
    config = _build_config(tmp_path)
    units = _single_source_units(config, "a.md", "b.md")
    monkeypatch.setattr(compiler, "rebuild_structure", lambda *_: {})
    monkeypatch.setattr(compiler, "_git_commit", lambda *_: None)
    monkeypatch.setattr(compiler, "_git_restore", lambda *_: None)

    def fake_run_agent(_config, unit, **_kwargs) -> RunResult:
        if unit == ["a.md"]:
            changes = (
                {"action": "created", "path": "concepts/alpha.md"},
                {"action": "updated", "path": "concepts/alpha.md"},
            )
            return RunResult(0.0, RunOutcome.COMPLETED, "", changes)
        changes = ({"action": "created", "path": "concepts/beta.md"},)
        return RunResult(0.0, RunOutcome.FAILED, "Your API account is out of credits.", changes)

    monkeypatch.setattr(compiler, "run_agent", fake_run_agent)

    compiler.run_compilation(config, units)

    log_lines = (config.data_dir / BUILD_LOG_FILENAME).read_text(encoding="utf-8").splitlines()
    entries = [json.loads(line) for line in log_lines]
    assert [(e["action"], e["path"], e["sources"]) for e in entries] == [
        ("created", "concepts/alpha.md", ["a.md"])
    ]


def test_exhausted_unit_is_deferred_not_compiled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_job_progress
) -> None:
    """A run that never finishes parks its unit and the build moves on."""
    config = _build_config(tmp_path)
    build_store = BuildStore()

    units = _single_source_units(config, "a.md", "b.md")
    monkeypatch.setattr(compiler, "rebuild_structure", lambda *_: {})

    def fake_run_agent(_config, unit, **_kwargs) -> RunResult:
        if unit == ["a.md"]:
            return RunResult(0.1, RunOutcome.EXHAUSTED, "failed to compile within 20 agent turns")
        assert "a.md" in build_store.get_deferred()
        return RunResult(0.1, RunOutcome.COMPLETED)

    monkeypatch.setattr(compiler, "run_agent", fake_run_agent)

    stats = compiler.run_compilation(config, units)

    deferred_sources = build_store.get_deferred()
    assert set(deferred_sources) == {"a.md"}
    assert deferred_sources["a.md"].reason == "failed to compile within 20 agent turns"
    assert deferred_sources["a.md"].retryable
    assert set(build_store.get_compiled()) == {"b.md"}
    assert stats["sources_compiled"] == 1
    assert stats["outcome"] is CompilationOutcome.PARTIAL
    assert stats["reason"] == "1 source was set aside."
    assert stats["counts"] == {"completed": 1, "deferred": 1, "left": 0}


def test_cost_capped_unit_stays_staged_not_deferred(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_job_progress
) -> None:
    """A cap-stopped unit is retried next build (fresh budget), never parked."""
    config = _build_config(tmp_path)
    build_store = BuildStore()

    units = _single_source_units(config, "a.md", "b.md")
    monkeypatch.setattr(compiler, "rebuild_structure", lambda *_: {})

    runs: list[str] = []

    def fake_run_agent(_config, unit, **_kwargs) -> RunResult:
        runs.append(unit[0])
        return RunResult(2.5, RunOutcome.COST_CAPPED, "build cost cap reached")

    monkeypatch.setattr(compiler, "run_agent", fake_run_agent)

    stats = compiler.run_compilation(config, units)

    # The capped unit ends the build; nothing after it runs.
    assert runs == ["a.md"]
    assert stats["sources_compiled"] == 0
    assert stats["outcome"] is CompilationOutcome.CAPPED
    assert stats["reason"] == "Reached the spend cap per build with 2 sources left."
    assert stats["counts"] == {"completed": 0, "deferred": 0, "left": 2}
    assert build_store.get_compiled() == {}
    assert build_store.get_deferred() == {}


def test_over_window_unit_defers_preflight_without_api_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_job_progress
) -> None:
    """A source too large for the model's window parks before any spend."""
    config = _build_config(tmp_path)
    build_store = BuildStore()

    monkeypatch.setattr(compiler, "rebuild_structure", lambda *_: {})
    monkeypatch.setattr(compiler, "_git_commit", lambda *_: None)

    # A window small enough that an ordinary temp file crosses the 60% line.
    async def small_model(_provider: str, model_id: str) -> model_selection.ModelChoice:
        return model_selection.ModelChoice(
            id="model", name="Model", contextWindow=1000, price=None
        )

    monkeypatch.setattr(model_selection, "chosen_model", small_model)
    (config.raw_dir / "huge.md").write_text("x" * 10_000, encoding="utf-8")

    def fail_run_agent(*_a, **_k):
        raise AssertionError("agent must not run for an over-window unit")

    monkeypatch.setattr(compiler, "run_agent", fail_run_agent)

    stats = compiler.run_compilation(config, [["huge.md"]])

    assert stats["sources_compiled"] == 0
    deferred_sources = build_store.get_deferred()
    assert set(deferred_sources) == {"huge.md"}
    assert "Split it into smaller files" in deferred_sources["huge.md"].reason
    assert not deferred_sources["huge.md"].retryable


def test_unexpected_failure_stops_build_and_keeps_units_staged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_job_progress
) -> None:
    """An unexpected failure in our own code stops the build and leaves every unit staged."""
    config = _build_config(tmp_path)
    build_store = BuildStore()

    units = _single_source_units(config, "a.md", "b.md")
    monkeypatch.setattr(compiler, "rebuild_structure", lambda *_: {})
    monkeypatch.setattr(compiler, "_git_commit", lambda *_: None)
    monkeypatch.setattr(compiler, "_git_restore", lambda *_: None)
    attempts: list[list[str]] = []

    def raise_unexpected(_config, unit, **_kwargs):
        attempts.append(unit)
        raise ConnectionError("network blip")

    monkeypatch.setattr(compiler, "run_agent", raise_unexpected)

    stats = compiler.run_compilation(config, units)

    assert len(attempts) == 1
    assert stats["sources_compiled"] == 0
    assert stats["outcome"] is CompilationOutcome.FAILED
    assert stats["reason"] == CRASH_REASON
    assert stats["counts"] == {"completed": 0, "deferred": 0, "left": 2}
    assert build_store.get_deferred() == {}
    assert build_store.get_compiled() == {}


def test_a_request_the_provider_finds_too_large_defers_not_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_job_progress
) -> None:
    """The provider's own too-long rejection parks the unit instead of retry-looping."""
    config = _build_config(tmp_path)
    build_store = BuildStore()

    units = _single_source_units(config, "a.md")
    monkeypatch.setattr(compiler, "rebuild_structure", lambda *_: {})

    turns = install_fake(monkeypatch, no_reply("too_large"))

    stats = compiler.run_compilation(config, units)

    assert len(turns.contexts) == 1
    assert stats["sources_compiled"] == 0
    assert set(build_store.get_deferred()) == {"a.md"}


def test_provider_failure_stops_build_and_keeps_units_staged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_job_progress
) -> None:
    config = _build_config(tmp_path)
    build_store = BuildStore()
    units = _single_source_units(config, "a.md", "b.md")
    monkeypatch.setattr(compiler, "rebuild_structure", lambda *_: {})
    monkeypatch.setattr(compiler, "_git_commit", lambda *_: None)
    monkeypatch.setattr(compiler, "_git_restore", lambda *_: None)

    turns = install_fake(monkeypatch, no_reply("error"))

    stats = compiler.run_compilation(config, units)

    assert len(turns.contexts) == 1
    assert build_store.get_compiled() == {}
    assert build_store.get_deferred() == {}
    assert stats["outcome"] is CompilationOutcome.FAILED
    assert stats["reason"] == "The model provider did not answer. Build again."
    assert stats["counts"] == {"completed": 0, "deferred": 0, "left": 2}


def test_stop_before_first_unit_is_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_job_progress
) -> None:
    """A stop requested before the first unit ends the build with nothing run."""
    config = _build_config(tmp_path)

    units = _single_source_units(config, "a.md", "b.md")
    monkeypatch.setattr(compiler, "rebuild_structure", lambda *_: {})
    monkeypatch.setattr(compiler, "_git_commit", lambda *_: None)
    monkeypatch.setattr(
        "second_brain.apps.compilation.services.build_progress.stop_requested", lambda: True
    )

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("agent must not run after a stop")

    monkeypatch.setattr(compiler, "run_agent", fail_if_called)

    stats = compiler.run_compilation(config, units)

    assert stats["outcome"] is CompilationOutcome.STOPPED
    assert stats["reason"] == ""
    assert stats["counts"] == {"completed": 0, "deferred": 0, "left": 2}
    assert stats["sources_compiled"] == 0
