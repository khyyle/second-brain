"""Build and preview worker, supervised by the backend launcher."""

from __future__ import annotations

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


def _execute_run(run: BuildRun) -> dict:
    """Execute a build or preview from its captured inputs, outside the claim transaction."""
    from second_brain.apps.compilation.outcomes import StageOutcome
    from second_brain.apps.compilation.services import build_progress
    from second_brain.apps.compilation.services.build_curation import finalize_build_curation
    from second_brain.apps.compilation.services.build_records import BuildStore
    from second_brain.apps.compilation.services.build_snapshots import verified_snapshot
    from second_brain.apps.compilation.services.clustering.planning import (
        group_sources,
        split_oversized,
    )
    from second_brain.apps.compilation.services.clustering.preview import run_preview
    from second_brain.apps.preferences.services.user_settings import get_pipeline_config
    from second_brain.django_config.vault_storage import vault_lock

    config = get_pipeline_config(run.config_snapshot)
    payload = run.payload
    root = verified_snapshot(run.pk, payload["hashes"])
    config = config.model_copy(update={"raw_input_dir": root})
    sources = payload["sources"]
    if run.kind == "preview":
        return run_preview(config, sources)

    units = payload.get("work_units")
    if units is None:
        units = group_sources(config, sources)
    # A queued build may follow an earlier build of the same captured versions.
    if not payload.get("full"):
        compiled = BuildStore().get_compiled()
        sources = [
            source for source in sources if compiled.get(source) != payload["hashes"][source]
        ]
        eligible = set(sources)
        units = [[source for source in unit if source in eligible] for unit in units]
        units = [unit for unit in units if unit]
    units = split_oversized(units, config.clustering.max_sources_per_run)
    if payload.get("dry_run"):
        return {
            "planned_sources": sources,
            "work_units": units,
            "sources_compiled": 0,
            "outcome": "ok",
        }

    from second_brain.apps.compilation.services.compiler import run_compilation
    from second_brain.apps.wiki.services.wiki_queries import refresh_index

    with vault_lock("wiki", blocking=False):
        result = run_compilation(config, source_paths=sources, work_units=units)
        refresh_index(config)
        if (
            result.get("outcome") == StageOutcome.OK
            and result.get("sources_compiled", 0) > 0
            and not build_progress.stop_requested()
        ):
            finalize_build_curation(payload.get("curation_version"))
    return result


def run_attempt(run: BuildRun) -> None:
    """Execute one claimed run and persist its terminal state.

    Expected failures retain their public reason; unexpected failures are logged
    with a generic public error. Shutdown marks unfinished work interrupted.

    Parameters
    ----------
    run: BuildRun
        Attempt already claimed as running under the build worker lock.

    Returns
    -------
    None
    """
    from second_brain.apps.compilation.models import BuildRun
    from second_brain.apps.compilation.services import build_progress
    from second_brain.apps.compilation.services.build_snapshots import discard_snapshot
    from second_brain.errors import SecondBrainError

    build_progress.bind_run(run.pk)
    result, error = {}, ""
    terminal = BuildRun.Status.FAILED
    try:
        result = to_jsonable_python(_execute_run(run))
        if build_progress.stop_requested() or result.get("outcome") == "stopped":
            terminal = BuildRun.Status.CANCELLED
        elif result.get("outcome") == "failed":
            error = result.get("reason") or "The build failed. Review the backend logs."
        else:
            terminal = BuildRun.Status.SUCCEEDED
    except SecondBrainError as exc:
        error = exc.reason
    except Exception:
        logger.exception("Job %s failed", run.pk)
        error = "The operation failed unexpectedly. Review backend logs before retrying."
    finally:
        if build_progress._shutdown:
            terminal = BuildRun.Status.INTERRUPTED
            error = (
                "The backend stopped during this attempt. Review completed work before retrying."
            )
        finished = BuildRun.objects.filter(pk=run.pk, status=BuildRun.Status.RUNNING).update(
            status=terminal,
            result=result,
            error=error,
            finished_at=timezone.now(),
        )
        if finished:
            transaction.on_commit(lambda: discard_snapshot(run.pk))
        if terminal in {BuildRun.Status.FAILED, BuildRun.Status.INTERRUPTED}:
            logger.warning("Job %s (%s) %s: %s", run.pk, run.kind, terminal, error)
        else:
            logger.info("Job %s (%s) %s", run.pk, run.kind, terminal)
        build_progress.bind_run(None)
        connections.close_all()


def main() -> None:
    """Run the build worker until shutdown or parent exit.

    Acquires the worker lock, marks abandoned attempts interrupted, and executes queued
    jobs one at a time. Signal handlers request cooperative shutdown.

    Returns
    -------
    None
    """
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "second_brain.django_config.settings.runtime")
    django.setup()
    from second_brain.apps.compilation.services import build_progress, build_runs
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
        while not build_progress._shutdown:
            if os.getppid() != parent_pid:
                build_progress.request_shutdown()
                return
            threading.Event().wait(1)

    threading.Thread(target=watch_parent, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: build_progress.request_shutdown())
    signal.signal(signal.SIGINT, lambda *_: build_progress.request_shutdown())
    with vault_lock("worker-build", blocking=False):
        build_runs.recover_runs()
        index = WikiIndexWatcher()
        paths = get_vault_paths()
        next_scan = 0.0
        while not build_progress._shutdown:
            close_old_connections()
            run = build_runs.claim_next_run()
            if run is not None:
                run_attempt(run)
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
