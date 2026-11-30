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


def test_empty_build_does_not_overwrite_an_untracked_view(config: PipelineConfig) -> None:
    from second_brain.apps.compilation.services.compiler import run_compilation
    from second_brain.apps.wiki.services.git_history import WikiRepoError

    wiki = config.wiki_dir
    view = wiki / "_views/index.md"
    view.write_text("My unsaved index")
    subprocess.run(["git", "init", "-q"], cwd=wiki, check=True)
    subprocess.run(["git", "config", "status.showUntrackedFiles", "no"], cwd=wiki, check=True)
    with pytest.raises(WikiRepoError, match="uncommitted"):
        run_compilation(config, source_paths=[])
    assert view.read_text() == "My unsaved index"
    assert not (wiki / "_meta/topic_schema.yaml").exists()

    view.unlink()
    assert run_compilation(config, source_paths=[])["sources_compiled"] == 0
    assert subprocess.check_output(["git", "status", "--porcelain", "-uall"], cwd=wiki) == b""
