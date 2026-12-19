"""Progress on the build and grouping preview shown by the desktop."""

from second_brain.apps.compilation.services.build_progress import (
    finish_progress,
    now_iso,
    update_progress,
)


def test_completed_build_progress_keeps_the_last_sources(read_job_progress) -> None:
    update_progress(
        phase="compile",
        current=1,
        total=3,
        started_at=now_iso(),
        current_sources=("chatgpt/a.md", "chatgpt/b.md"),
    )
    assert read_job_progress()["running"] is True

    finish_progress()

    progress = read_job_progress()
    assert progress["running"] is False
    assert progress["current_sources"] == ["chatgpt/a.md", "chatgpt/b.md"]


def test_grouping_names_no_current_sources(read_job_progress) -> None:
    update_progress(phase="grouping", current=0, total=2, started_at=now_iso())
    assert read_job_progress()["current_sources"] == []
