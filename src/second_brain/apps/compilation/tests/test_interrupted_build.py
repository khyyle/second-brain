"""Recovery must not guess which uncommitted wiki edits belong to a killed build."""

import multiprocessing
import os
import signal
import subprocess
from typing import Never
from unittest.mock import AsyncMock, patch

import django
import pytest

from second_brain.pipeline_config import PipelineConfig


def _kill_during_unit(config: PipelineConfig) -> None:
    # A spawned compiler needs neither the parent's test database nor a real provider.
    django.setup()
    from second_brain.apps.compilation.services import compiler
    from second_brain.apps.preferences.services.agent_provider import model_selection

    def partial_write(*_args: object, **_kwargs: object) -> Never:
        (config.wiki_dir / "concepts/partial.md").write_text("Unfinished page.")
        os.kill(os.getpid(), signal.SIGKILL)
        raise AssertionError("SIGKILL returned")

    model = model_selection.ModelChoice(id="test", name="Test", contextWindow=1000, price=None)
    with (
        patch.object(model_selection, "chosen_model", AsyncMock(return_value=model)),
        patch.object(compiler, "run_agent", partial_write),
    ):
        compiler.run_compilation(config, source_paths=["a.md"], work_units=[["a.md"]])


@pytest.mark.usefixtures("connected_model")
def test_retry_after_kill_preserves_unfinished_page_and_user_edits(
    config: PipelineConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from second_brain.apps.compilation.services import compiler
    from second_brain.apps.compilation.services.agent.loop import RunOutcome, RunResult
    from second_brain.apps.wiki.services.git_history import WikiRepoError, commit_all

    wiki = config.wiki_dir
    (config.raw_dir / "a.md").write_text("Source")
    notes = wiki / "concepts/notes.md"
    notes.write_text("Original")
    commit_all(wiki, "Original wiki")

    process = multiprocessing.get_context("spawn").Process(
        target=_kill_during_unit, args=(config,)
    )
    process.start()
    try:
        process.join(timeout=30)
        assert process.exitcode == -signal.SIGKILL
    finally:
        if process.is_alive():
            process.kill()
            process.join()

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=wiki, text=True)

    # Even a no-op build rebuilds views. Check the marker before doing that,
    # including when the only unfinished output is normally hidden from status.
    git("config", "status.showUntrackedFiles", "no")
    with pytest.raises(WikiRepoError, match="uncommitted"):
        compiler.run_compilation(config, source_paths=[])
    assert not (wiki / "_views/index.md").exists()

    notes.write_text("User edit")
    git("add", "concepts/notes.md")
    head = git("rev-parse", "HEAD")
    status = git("status", "--porcelain")
    monkeypatch.setattr(
        compiler, "run_agent", lambda *a, **kw: RunResult(0.0, RunOutcome.COMPLETED)
    )
    with pytest.raises(WikiRepoError, match="uncommitted"):
        compiler.run_compilation(config, source_paths=["a.md"], work_units=[["a.md"]])

    assert git("rev-parse", "HEAD") == head
    assert git("status", "--porcelain") == status
    assert notes.read_text() == "User edit"
    assert (wiki / "concepts/partial.md").read_text() == "Unfinished page."
    assert compiler.find_new_sources(config) == ["a.md"]

    # The user chooses what to keep; only then may a new build spend and checkpoint.
    (wiki / "concepts/partial.md").unlink()
    git("commit", "-m", "Keep my notes")
    result = compiler.run_compilation(config, source_paths=["a.md"], work_units=[["a.md"]])
    assert result["sources_compiled"] == 1
    assert git("log", "--oneline", "--", "concepts/partial.md") == ""


@pytest.mark.usefixtures("connected_model")
def test_normal_build_checkpoints_hand_edits_before_the_unit(config: PipelineConfig) -> None:
    from second_brain.apps.compilation.services import compiler
    from second_brain.apps.compilation.services.agent.loop import RunOutcome, RunResult

    wiki = config.wiki_dir
    notes = wiki / "concepts/notes.md"
    notes.write_text("Pre-existing notes")
    compiler.run_compilation(config, source_paths=[])
    assert not (wiki / ".git").exists()  # No sources: rebuild views without a checkpoint.

    (config.raw_dir / "a.md").write_text("First source")
    with patch.object(compiler, "run_agent", return_value=RunResult(0.0, RunOutcome.COMPLETED)):
        result = compiler.run_compilation(config, source_paths=["a.md"], work_units=[["a.md"]])
    assert result["sources_compiled"] == 1

    notes.write_text("Hand edit between builds")
    (config.raw_dir / "b.md").write_text("Second source")

    def stop_mid_edit(*_args: object, **_kwargs: object) -> RunResult:
        notes.write_text("Unfinished rewrite")
        return RunResult(0.0, RunOutcome.STOPPED)

    with patch.object(compiler, "run_agent", stop_mid_edit):
        result = compiler.run_compilation(config, source_paths=["b.md"], work_units=[["b.md"]])
    assert result["outcome"].value == "stopped"
    assert notes.read_text() == "Hand edit between builds"

    notes.write_text("Hand edit after Stop")
    compiler.run_compilation(config, source_paths=[])
    assert notes.read_text() == "Hand edit after Stop"
    saved = subprocess.check_output(["git", "show", "HEAD:concepts/notes.md"], cwd=wiki, text=True)
    assert saved == "Hand edit between builds"  # The no-op did not checkpoint.


@pytest.mark.usefixtures("connected_model")
def test_failed_build_record_keeps_the_git_checkpoint_and_leaves_source_staged(
    config: PipelineConfig,
) -> None:
    from second_brain.apps.compilation.services import compiler
    from second_brain.apps.compilation.services.agent.loop import RunOutcome, RunResult
    from second_brain.apps.compilation.services.build_records import BuildStore
    from second_brain.apps.wiki.services.git_history import WikiRepoError

    (config.raw_dir / "a.md").write_text("Source")
    wiki = config.wiki_dir
    page = wiki / "concepts/page.md"

    def finish(*_args: object, **_kwargs: object) -> RunResult:
        page.write_text("Completed unit")
        return RunResult(0.0, RunOutcome.COMPLETED)

    with (
        patch.object(compiler, "run_agent", finish),
        patch.object(BuildStore, "mark_compiled", side_effect=OSError("database unavailable")),
        pytest.raises(OSError, match="database unavailable"),
    ):
        compiler.run_compilation(config, source_paths=["a.md"], work_units=[["a.md"]])
    saved = subprocess.check_output(["git", "show", "HEAD:concepts/page.md"], cwd=wiki, text=True)
    assert saved == "Completed unit"

    notes = wiki / "notes.txt"
    notes.write_text("Edited after the database failure")
    with pytest.raises(WikiRepoError, match="uncommitted"):
        compiler.run_compilation(config, source_paths=[])
    notes.unlink()
    compiler.run_compilation(config, source_paths=[])
    notes.write_text("Ordinary edit after clean recovery")
    compiler.run_compilation(config, source_paths=[])
    assert notes.read_text() == "Ordinary edit after clean recovery"
    assert page.read_text() == "Completed unit"
    assert compiler.find_new_sources(config) == ["a.md"]


@pytest.mark.usefixtures("connected_model")
def test_failed_rollback_keeps_the_marker_until_the_wiki_is_clean(config: PipelineConfig) -> None:
    from second_brain.apps.compilation.services import compiler
    from second_brain.apps.compilation.services.agent.loop import RunOutcome, RunResult
    from second_brain.apps.wiki.services.git_history import WikiRepoError

    (config.raw_dir / "a.md").write_text("Source")
    wiki = config.wiki_dir
    page = wiki / "concepts/partial.md"
    index_lock = wiki / ".git/index.lock"

    def interrupted_edit(*_args: object, **_kwargs: object) -> RunResult:
        page.write_text("Unfinished page")
        index_lock.touch()
        return RunResult(0.0, RunOutcome.STOPPED)

    with patch.object(compiler, "run_agent", interrupted_edit), pytest.raises(WikiRepoError):
        compiler.run_compilation(config, source_paths=["a.md"], work_units=[["a.md"]])
    index_lock.unlink()
    with pytest.raises(WikiRepoError, match="uncommitted"):
        compiler.run_compilation(config, source_paths=[])
    assert page.read_text() == "Unfinished page"
    assert compiler.find_new_sources(config) == ["a.md"]
