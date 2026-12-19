"""Run bindings for compilation and progress tests."""

from collections.abc import Callable, Iterator

import pytest

from second_brain.apps.compilation.models import BuildRun
from second_brain.apps.compilation.services import build_progress


@pytest.fixture
def active_job(job_factory: Callable[..., BuildRun]) -> Iterator[BuildRun]:
    """Bind progress to a running build and reset worker state on exit."""
    job = job_factory(status="running")
    build_progress.bind_run(job.pk)
    build_progress._shutdown = False
    try:
        yield job
    finally:
        build_progress.bind_run(None)
        build_progress._shutdown = False


@pytest.fixture
def read_job_progress(active_job: BuildRun) -> Callable[[], dict]:
    """Read the latest progress saved for the bound run."""

    def read() -> dict:
        active_job.refresh_from_db()
        return dict(active_job.progress)

    return read
