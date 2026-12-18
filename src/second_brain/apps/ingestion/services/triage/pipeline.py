"""Classify undecided chats and route them without overwriting concurrent curation."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from threading import Event

from django.db import transaction

from second_brain.apps.ingestion.services.triage.classification import (
    TriageDecision,
    triage_content,
)
from second_brain.apps.ingestion.services.triage.triage_decisions import TriageStore
from second_brain.apps.library.errors import InvalidSourcePathError, SourceConflictError
from second_brain.apps.library.services.source_files import (
    checked_path,
    reversible_moves,
    source_locations,
)
from second_brain.django_config.vault_storage import vault_lock
from second_brain.pipeline_config import PipelineConfig

logger = logging.getLogger(__name__)


def find_untriaged_sources(config: PipelineConfig, triage_store: TriageStore) -> list[str]:
    """Return sorted, undecided raw Markdown paths within the configured triage lanes."""
    if not config.triage.enabled:
        return []
    decided = triage_store.get_decisions()
    pending = []
    for path in config.raw_dir.rglob("*.md"):
        relative = path.relative_to(config.raw_dir)
        if relative.parts[0] not in config.triage.sources or path.is_symlink():
            continue
        if any(part.startswith(".") for part in relative.parts):
            continue
        if str(relative) not in decided and path.is_file():
            pending.append(str(relative))
    return sorted(pending)


def triage_source(config: PipelineConfig, rel: str, stop: Event) -> TriageDecision | None:
    """Classify one snapshot; route it only if its contents and decision are unchanged.

    Parameters
    ----------
    config: PipelineConfig
        Active vault and current triage preferences.
    rel: str
        Raw-relative path from a scan of eligible chat lanes.
    stop: Event
        Shutdown signal. Discard a model result that arrives after shutdown.

    Returns
    -------
    TriageDecision | None
        Committed verdict, or None if the source was skipped or changed in flight.
        Inference failures propagate so the worker can back off.
    """
    store = TriageStore()
    try:
        with vault_lock("raw-sources"):
            if stop.is_set() or store.is_decided(rel):
                return None
            active, _ = source_locations(config.data_dir, rel)
            snapshot = active.read_bytes()

        result = triage_content(snapshot.decode("utf-8", errors="replace"), config.triage)

        with vault_lock("raw-sources"), reversible_moves() as files, transaction.atomic():
            if stop.is_set() or store.is_decided(rel):
                return None
            active, skipped = source_locations(config.data_dir, rel)
            if active.read_bytes() != snapshot:
                return None
            store.record(rel, result.decision.value, result.confidence, result.reason)
            if result.decision == TriageDecision.SKIP:
                files.move(active, skipped)
            elif result.decision == TriageDecision.REVIEW:
                inbox_copy = checked_path(config.data_dir, "inbox", active.name)
                inbox_copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(active, inbox_copy)
        return result.decision
    except FileNotFoundError:
        return None  # Removed between discovery and publication.
    except (OSError, InvalidSourcePathError, SourceConflictError) as exc:
        logger.warning("Skipping triage for %s: %s", rel, exc)
        return None


def triage_pending(config: PipelineConfig) -> dict[str, int]:
    """Classify eligible sources once for callers that run a synchronous pipeline."""
    counts = {decision.value: 0 for decision in TriageDecision}
    stop = Event()
    for rel in find_untriaged_sources(config, TriageStore()):
        decision = triage_source(config, rel, stop)
        if decision is not None:
            counts[decision.value] += 1
    return counts


def worthwhile_sources(config: PipelineConfig, sources: list[str]) -> list[str]:
    """Exclude held decisions and, when triage is enabled, undecided chats."""
    decisions = TriageStore().get_decisions()
    kept = []
    for rel in sources:
        decision = decisions.get(rel)
        if decision in {TriageDecision.REVIEW, TriageDecision.SKIP}:
            continue
        if (
            config.triage.enabled
            and decision is None
            and Path(rel).parts[0] in config.triage.sources
        ):
            continue
        kept.append(rel)
    return kept
