"""Compile staged sources, checkpoint completed conversations, and rebuild wiki views."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from enum import Enum
from pathlib import Path
from typing import assert_never

from asgiref.sync import async_to_sync

from second_brain.apps.compilation.services.agent.loop import (
    READING_SOURCES_ACTIVITY,
    RunOutcome,
    RunResult,
    add_cost,
    describe_cost,
    estimate_source_tokens,
    run_agent,
    too_large_reason,
)
from second_brain.apps.compilation.services.build_log import record_built_pages
from second_brain.apps.compilation.services.build_records import BuildStore
from second_brain.apps.preferences.services.agent_provider import model_selection
from second_brain.apps.wiki.services.git_history import WikiRepoError, _git
from second_brain.apps.wiki.services.topic_schema import register_domains, write_default_schema
from second_brain.apps.wiki.services.wiki_structure import rebuild_structure
from second_brain.django_config.paths import VaultPaths
from second_brain.django_config.vault_storage import atomic_write
from second_brain.errors import CRASH_REASON, SecondBrainError
from second_brain.file_hashing import hash_file
from second_brain.pipeline_config import PipelineConfig

logger = logging.getLogger(__name__)

# Sources leave room for instructions, tools, and the conversation history.
_INLINE_SOURCE_WINDOW_FRACTION = 0.6


class CompilationOutcome(Enum):
    """Result of compilation across all groups, distinct from the run's queue status."""

    OK = "ok"
    PARTIAL = "partial"
    CAPPED = "capped"
    FAILED = "failed"
    STOPPED = "stopped"


def _hash_sources(raw_dir: Path, raw_paths: list[str]) -> dict[str, str]:
    return {rel: hash_file(raw_dir / rel) for rel in raw_paths}


def _source_count(count: int) -> str:
    noun = "source" if count == 1 else "sources"
    return f"{count} {noun}"


def _set_aside_reason(deferred: int) -> str:
    verb = "was" if deferred == 1 else "were"
    return f"{_source_count(deferred)} {verb} set aside."


def _spend_cap_reason(left: int) -> str:
    """Sentence for a build the spend cap stopped, including sources still staged."""
    return f"Reached the spend cap per build with {_source_count(left)} left."


def _finalize_outcome(
    outcome: CompilationOutcome,
    reason: str,
    deferred: int,
    left: int,
) -> tuple[CompilationOutcome, str]:
    """Determine the build outcome and its explanation.

    A stop, failure, or spend cap takes precedence over deferred sources.
    Otherwise the build is partial if any sources were deferred.
    """
    match outcome:
        case CompilationOutcome.STOPPED:
            return outcome, ""
        case CompilationOutcome.FAILED:
            return outcome, reason
        case CompilationOutcome.CAPPED:
            return outcome, _spend_cap_reason(left)
    if deferred:
        return CompilationOutcome.PARTIAL, _set_aside_reason(deferred)
    return CompilationOutcome.OK, ""


def _outcome_fields(
    outcome: CompilationOutcome,
    reason: str,
    completed: int = 0,
    deferred: int = 0,
    left: int = 0,
) -> dict[str, CompilationOutcome | str | dict[str, int]]:
    return {
        "outcome": outcome,
        "reason": reason,
        "counts": {
            "completed": completed,
            "deferred": deferred,
            "left": left,
        },
    }


@contextmanager
def _build_progress() -> Iterator[None]:
    """Mark progress idle on exit, including cancellation or a failed conversation."""
    from second_brain.apps.compilation.services.build_progress import finish_progress

    try:
        yield
    finally:
        finish_progress()


def _run_unit(
    config: PipelineConfig,
    sources: list[str],
    *,
    started_at: str,
    base_cost: float | None,
    progress: tuple[int, int],
) -> RunResult:
    """Run a conversation with progress and recoverable failure reporting.

    Parameters
    ----------
    config: PipelineConfig
        Vault paths and model settings.
    sources: list[str]
        Sources in this conversation.
    started_at: str
        Overall build start time.
    base_cost: float | None
        Cost spent by earlier conversations, or None if unknown.
    progress: tuple[int, int]
        Conversation index and total count.

    Returns
    -------
    RunResult
        Conversation outcome, including an explicit stop or unexpected failure.
    """
    from second_brain.apps.compilation.services.build_progress import (
        now_iso,
        stop_requested,
        update_progress,
    )

    unit_started_at = now_iso()
    current, total = progress
    update_progress(
        phase="compile",
        current=current,
        total=total,
        started_at=started_at,
        cost_usd=base_cost,
        current_sources=tuple(sources),
        current_started_at=unit_started_at,
        current_activity=READING_SOURCES_ACTIVITY,
    )
    try:
        result = run_agent(
            config,
            sources,
            started_at=started_at,
            base_cost=base_cost,
            progress=progress,
            unit_started_at=unit_started_at,
        )
    except SecondBrainError as exc:
        # Credentials/dependencies can change after request-time validation.
        # Preserve the expected reason while allowing the caller to roll back this unit.
        logger.warning("Compile stopped for %s: %s", ", ".join(sources), exc.reason)
        result = RunResult(0.0, RunOutcome.FAILED, exc.reason)
    except Exception:
        # Unexpected failures still need a result so the caller can roll back
        # the current conversation before stopping the build.
        logger.exception("Compile failed for %s", ", ".join(sources))
        result = RunResult(0.0, RunOutcome.FAILED, CRASH_REASON)
    if stop_requested():
        return RunResult(result.cost, RunOutcome.STOPPED)
    return result


def _compile_work_units(
    config: PipelineConfig,
    work_units: list[list[str]],
    *,
    context_window: int,
    unit_marker: Path,
) -> dict:
    """Compile each conversation and apply its commit, deferral, or stop outcome.

    Parameters
    ----------
    config: PipelineConfig
        Vault paths and build limits.
    work_units: list[list[str]]
        Source groups, in build order.
    context_window: int
        Tokens the chosen model accepts in one request.
    unit_marker: Path
        Private vault file left behind if a conversation exits without a checkpoint or rollback.

    Returns
    -------
    dict
        Completed source count, build outcome, reason, and remaining counts.
    """
    from second_brain.apps.compilation.services.build_progress import now_iso, stop_requested

    build_store = BuildStore()
    started_at = now_iso()
    compiled_count = 0
    deferred_count = 0
    cumulative_cost: float | None = 0.0
    outcome = CompilationOutcome.OK
    reason = ""
    total = len(work_units)
    staged_count = sum(len(unit) for unit in work_units)
    cost_cap = config.compilation.max_cost_per_build_usd

    with _build_progress():
        for index, unit in enumerate(work_units):
            if stop_requested():
                logger.info("Stop requested before group %d/%d", index + 1, total)
                outcome = CompilationOutcome.STOPPED
                break
            # An unknown cost cannot be held to the cap.
            if cost_cap > 0 and cumulative_cost is not None and cumulative_cost >= cost_cap:
                logger.info("Build cost cap reached before group %d/%d", index + 1, total)
                outcome = CompilationOutcome.CAPPED
                break
            # An edit made after this snapshot remains staged for a later build.
            unit_hashes = _hash_sources(config.raw_dir, unit)
            estimated_tokens = estimate_source_tokens(config.raw_dir, unit)
            if estimated_tokens > int(context_window * _INLINE_SOURCE_WINDOW_FRACTION):
                build_store.defer_sources(
                    unit_hashes, too_large_reason(estimated_tokens), retryable=False
                )
                logger.warning("Deferred oversized source group: %s", ", ".join(unit))
                deferred_count += len(unit)
                continue

            atomic_write(unit_marker, "\n".join(unit))
            result = _run_unit(
                config,
                unit,
                started_at=started_at,
                base_cost=cumulative_cost,
                progress=(index, total),
            )
            cumulative_cost = add_cost(cumulative_cost, result.cost)
            if result.outcome is not RunOutcome.COMPLETED:
                _git_restore(config.wiki_dir)
                unit_marker.unlink()
            match result.outcome:
                case RunOutcome.COMPLETED:
                    _git_commit(config.wiki_dir)
                    build_store.mark_compiled(unit_hashes)
                    unit_marker.unlink()
                    record_built_pages(config.data_dir, list(result.changes), unit)
                    compiled_count += len(unit)
                case RunOutcome.STOPPED:
                    logger.info("Stopped during %s; unfinished edits discarded", ", ".join(unit))
                    outcome = CompilationOutcome.STOPPED
                    break
                case RunOutcome.COST_CAPPED:
                    logger.info("Build cost cap reached during %s", ", ".join(unit))
                    outcome = CompilationOutcome.CAPPED
                    break
                case RunOutcome.PROVIDER_FAILED | RunOutcome.FAILED:
                    # These failures would affect later groups too; leave them staged.
                    logger.error("Build stopped: %s", result.reason)
                    outcome = CompilationOutcome.FAILED
                    reason = result.reason
                    break
                case RunOutcome.EXHAUSTED | RunOutcome.TOO_LARGE:
                    build_store.defer_sources(
                        unit_hashes,
                        result.reason,
                        retryable=result.outcome is RunOutcome.EXHAUSTED,
                    )
                    logger.warning("Deferred %s: %s", ", ".join(unit), result.reason)
                    deferred_count += len(unit)
                case _:
                    assert_never(result.outcome)

    logger.info("Compiled %d sources for %s", compiled_count, describe_cost(cumulative_cost))
    left_count = staged_count - compiled_count - deferred_count
    outcome, reason = _finalize_outcome(outcome, reason, deferred_count, left_count)
    return {
        "sources_compiled": compiled_count,
        **_outcome_fields(outcome, reason, compiled_count, deferred_count, left_count),
    }


def run_compilation(config: PipelineConfig, work_units: list[list[str]]) -> dict:
    """Compile the supplied source groups in order, then rebuild the wiki views.

    Each agent conversation covers one group. The compiler commits completed
    edits to Git and rolls back edits from unfinished conversations.

    Parameters
    ----------
    config: PipelineConfig
        Captured build settings and paths to the input snapshot and wiki.
    work_units: list[list[str]]
        Each group lists the paths for one agent conversation, relative to
        ``config.raw_dir``. An empty list rebuilds views without calling the
        provider or committing edits.

    Returns
    -------
    dict
        ``outcome``, ``reason``, ``sources_compiled``, source ``counts``
        (completed, deferred and left), and statistics from rebuilding the wiki views.

    Notes
    -----
    Compilation needs exclusive write access to the wiki. A rollback resets
    tracked files and removes untracked files that Git does not ignore.
    """
    wiki_dir = config.wiki_dir
    unit_marker = VaultPaths(config.data_dir).backend_dir / "compile-unit-in-progress"
    if unit_marker.exists():
        # A clean tree is safe to use, not proof the unit finished. If Git committed
        # before SQLite recorded the sources, retain that commit and let them run again.
        _require_clean_unit_tree(wiki_dir)
        unit_marker.unlink()

    if not (wiki_dir / "_meta" / "topic_schema.yaml").exists():
        write_default_schema(wiki_dir)

    if not work_units:
        return {
            **rebuild_structure(wiki_dir),
            "sources_compiled": 0,
            **_outcome_fields(CompilationOutcome.OK, ""),
        }

    # The login or its models can change after the build was queued.
    model = async_to_sync(model_selection.chosen_model)(
        config.compilation.provider, config.compilation.model
    )
    _git_commit(wiki_dir)
    summary = _compile_work_units(
        config, work_units, context_window=model.context_window, unit_marker=unit_marker
    )
    stats = rebuild_structure(wiki_dir)
    register_domains(wiki_dir, set(stats.get("domains", {})))
    _git_commit(wiki_dir)
    return {**stats, **summary}


def _require_clean_unit_tree(wiki_dir: Path) -> None:
    """Raise WikiRepoError if the wiki has uncommitted changes or untracked files."""
    if _git(wiki_dir, "--git-dir=.git", "status", "--porcelain", "--untracked-files=normal"):
        raise WikiRepoError(
            "The wiki has uncommitted changes that may include unfinished build output. "
            f"Review `git status -uall` in {wiki_dir}. Commit the edits you want to keep "
            "and set the rest aside, or use `git stash -u` to save all changes before retrying."
        )


def _git_restore(wiki_dir: Path) -> None:
    """
    Discard uncommitted wiki changes, restoring to the last commit.

    Parameters
    ----------
    wiki_dir: Path
        Root directory of the wiki.
    """
    # Never fall back to a parent repository if the wiki's own .git is missing.
    _git(wiki_dir, "--git-dir=.git", "reset", "--hard", "HEAD")
    _git(wiki_dir, "--git-dir=.git", "clean", "-fd")
    _require_clean_unit_tree(wiki_dir)


def _git_commit(wiki_dir: Path) -> None:
    """Commit all pending wiki changes with the compilation message."""
    from second_brain.apps.wiki.services.git_history import commit_all

    commit_all(wiki_dir, "auto: compilation + structure rebuild")
