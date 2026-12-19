"""Build and preview worker, supervised by the backend launcher."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import threading
from time import monotonic
from typing import TYPE_CHECKING

import django
from django.db import close_old_connections, connections, transaction
from django.utils import timezone
from pydantic_core import to_jsonable_python

if TYPE_CHECKING:
    from second_brain.apps.compilation.models import BuildRun

logger = logging.getLogger(__name__)


def run_attempt(job: BuildRun) -> None:
    """Execute one claimed job and persist its terminal state.

    Expected failures retain their public reason; unexpected failures are logged
    with a generic public error. Shutdown marks unfinished work interrupted.

    Parameters
    ----------
    job: BuildRun
        Job already claimed as running under the build worker lock.

    Returns
    -------
    None
    """
    from second_brain.apps.compilation.models import BuildRun
    from second_brain.apps.compilation.services.build_snapshots import discard_snapshot
    from second_brain.apps.jobs.services import job_progress
    from second_brain.apps.jobs.services.job_execution import execute_job
    from second_brain.errors import SecondBrainError

    job_progress.bind_job(job.pk)
    result, error = {}, ""
    terminal = BuildRun.Status.FAILED
    try:
        result = to_jsonable_python(execute_job(job))
        if job_progress.stop_requested() or result.get("outcome") == "stopped":
            terminal = BuildRun.Status.CANCELLED
        elif result.get("outcome") == "failed":
            error = result.get("reason") or "The build failed. Review the backend logs."
        else:
            terminal = BuildRun.Status.SUCCEEDED
    except SecondBrainError as exc:
        error = exc.reason
    except Exception:
        logger.exception("Job %s failed", job.pk)
        error = "The operation failed unexpectedly. Review backend logs before retrying."
    finally:
        if job_progress._shutdown:
            terminal = BuildRun.Status.INTERRUPTED
            error = (
                "The backend stopped during this attempt. Review completed work before retrying."
            )
        finished = BuildRun.objects.filter(pk=job.pk, status=BuildRun.Status.RUNNING).update(
            status=terminal,
            result=result,
            error=error,
            finished_at=timezone.now(),
        )
        if finished:
            transaction.on_commit(lambda: discard_snapshot(job.pk))
        if terminal in {BuildRun.Status.FAILED, BuildRun.Status.INTERRUPTED}:
            logger.warning("Job %s (%s) %s: %s", job.pk, job.kind, terminal, error)
        else:
            logger.info("Job %s (%s) %s", job.pk, job.kind, terminal)
        job_progress.bind_job(None)
        connections.close_all()


def main() -> None:
    """Run the build worker until shutdown or parent exit.

    Acquires the worker lock, marks abandoned attempts interrupted, and executes queued
    jobs one at a time. Signal handlers request cooperative shutdown.

    Returns
    -------
    None
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("worker", choices=["build"])
    parser.parse_args()
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "second_brain.django_config.settings.runtime")
    django.setup()
    from second_brain.apps.compilation.services import build_runs
    from second_brain.apps.jobs.services import job_progress
    from second_brain.apps.wiki.services.index_watching import (
        SCAN_INTERVAL_SECONDS,
        WikiIndexWatcher,
    )
    from second_brain.django_config.paths import get_vault_paths
    from second_brain.django_config.vault_storage import vault_lock

    parent_pid = int(os.environ.get("SECOND_BRAIN_WORKER_PARENT_PID", os.getppid()))

    def watch_parent() -> None:
        # A hard-killed launcher cannot run cleanup. Release the worker lock after the
        # current operation reaches a cancellation boundary, instead of orphaning it.
        while not job_progress._shutdown:
            if os.getppid() != parent_pid:
                job_progress.request_shutdown()
                return
            threading.Event().wait(1)

    threading.Thread(target=watch_parent, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: job_progress.request_shutdown())
    signal.signal(signal.SIGINT, lambda *_: job_progress.request_shutdown())
    with vault_lock("worker-build", blocking=False):
        build_runs.recover_runs()
        index = WikiIndexWatcher()
        paths = get_vault_paths()
        next_scan = 0.0
        while not job_progress._shutdown:
            close_old_connections()
            job = build_runs.claim_next_run()
            if job is not None:
                run_attempt(job)
                continue
            if monotonic() >= next_scan:
                try:
                    index.scan(paths)
                except Exception:
                    logger.exception("Wiki index maintenance failed")
                next_scan = monotonic() + SCAN_INTERVAL_SECONDS
                continue  # A user may have submitted work during the scan.
            threading.Event().wait(0.5)
        connections.close_all()


if __name__ == "__main__":
    main()
