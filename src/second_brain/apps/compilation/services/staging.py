"""Determine source eligibility from raw files, build records and triage decisions."""

from dataclasses import dataclass
from pathlib import Path

from second_brain.apps.compilation.services.build_records import BuildStore, DeferredSource
from second_brain.apps.ingestion.services.triage.triage_decisions import TriageStore
from second_brain.apps.library.services.source_files import existing_source
from second_brain.file_hashing import hash_file
from second_brain.pipeline_config import PipelineConfig


@dataclass(frozen=True)
class Staging:
    """Eligible sources, current deferrals, undecided chats and recorded verdicts."""

    ready: list[str]
    deferred: dict[str, DeferredSource]
    pending_triage: list[str]
    decisions: dict[str, str]


def _raw_sources(raw_dir: Path) -> list[str]:
    """Relative paths of every raw markdown source, outside hidden folders such as
    the skipped holding folder."""
    if not raw_dir.exists():
        return []
    sources: list[str] = []
    for md_file in raw_dir.rglob("*.md"):
        relative = md_file.relative_to(raw_dir)
        if not any(part.startswith(".") for part in relative.parts):
            sources.append(str(relative))
    return sorted(sources)


def _record_is_current(recorded_hash: str | None, raw_file: Path) -> bool:
    # Records made before hashes were kept have none; trust them rather than
    # paying to rebuild every source.
    return recorded_hash is None or recorded_hash == hash_file(raw_file)


def get_staging(config: PipelineConfig, *, full: bool = False) -> Staging:
    """Select eligible raw files without running triage or grouping.

    Parameters
    ----------
    config: PipelineConfig
        Vault paths and triage rules.
    full: bool
        Ignore previous builds and deferrals, but still honor triage decisions.

    Returns
    -------
    Staging
        ``ready`` lists eligible paths in sorted order. ``deferred`` contains
        unchanged versions set aside by previous builds. ``pending_triage``
        lists chats awaiting a decision. ``decisions`` includes all recorded
        verdicts, even for files no longer present.
    """
    store = BuildStore()
    compiled = {} if full else store.get_compiled()
    deferred = {} if full else store.get_deferred()
    decisions = TriageStore().get_decisions()
    ready: list[str] = []
    pending: list[str] = []
    set_aside: dict[str, DeferredSource] = {}
    for rel in _raw_sources(config.raw_dir):
        raw_file = existing_source(config.data_dir, rel)
        decision = decisions.get(rel)
        awaiting_triage = (
            config.triage.enabled
            and rel.split("/", 1)[0] in config.triage.sources
            and decision is None
        )
        if awaiting_triage:
            pending.append(rel)
        if rel in deferred and _record_is_current(deferred[rel].content_hash, raw_file):
            set_aside[rel] = deferred[rel]
            continue
        if awaiting_triage or decision in {"review", "skip"}:
            continue
        if rel in compiled and _record_is_current(compiled[rel], raw_file):
            continue
        ready.append(rel)
    return Staging(ready, set_aside, pending, decisions)
