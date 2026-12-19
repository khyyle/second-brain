"""Compute source grouping previews and persist reviewed grouping overrides."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from pathlib import Path

from second_brain.apps.compilation.services.clustering.planning import group_sources
from second_brain.apps.compilation.services.clustering.sources import ProgressCallback
from second_brain.apps.preferences.services.agent_provider import model_selection
from second_brain.apps.preferences.services.agent_provider.model_selection import ModelPrice
from second_brain.apps.preferences.services.user_settings import get_pipeline_config
from second_brain.django_config.errors import ServiceError
from second_brain.django_config.paths import get_vault_paths
from second_brain.django_config.vault_storage import atomic_write, vault_lock
from second_brain.pipeline_config import PipelineConfig

logger = logging.getLogger(__name__)

CLUSTERS_FILENAME = ".clusters.json"
OVERRIDES_FILENAME = ".cluster-overrides.json"

_TITLE_SCAN_BYTES = 4096

# Estimates assume four reads of the input and roughly two output pages per group.
_INPUT_TURNS = 4
_OUTPUT_TOKENS_PER_GROUP = 4000
_CHARS_PER_TOKEN = 4


def _group_id(member_rels: list[str]) -> str:
    """Return a stable id for a group from its sorted member paths.

    Parameters
    ----------
    member_rels: list[str]
        Raw paths of the group's members.

    Returns
    -------
    str
        A short hex digest that stays the same when only the order changes.
    """
    joined = "\n".join(sorted(member_rels))
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()[:12]


def _read_title(path: Path) -> str:
    """Return a source's front-matter title, or its cleaned stem if absent.

    Parameters
    ----------
    path: Path
        Raw markdown source file.

    Returns
    -------
    str
        The title for display as the group's representative label.
    """
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            head = handle.read(_TITLE_SCAN_BYTES)
    except OSError:
        return path.stem
    for line in head.splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("title:"):
            return stripped.split(":", 1)[1].strip().strip('"').strip("'") or path.stem
    return path.stem


def group_cost_usd(total_bytes: int, price: ModelPrice | None) -> float | None:
    """Estimate the USD cost of compiling one group from its total bytes.

    Parameters
    ----------
    total_bytes: int
        Combined size of source text in bytes.
    price: ModelPrice | None
        The chosen model's price, or None when it is unknown.

    Returns
    -------
    float | None
        Estimated compilation cost using the configured token and turn assumptions,
        or None when the price is unknown. An unknown cost is not a free build.
    """
    if price is None:
        return None
    tokens_per_read = max(total_bytes / _CHARS_PER_TOKEN, 1)
    input_rate, output_rate = price.rates_for(tokens_per_read)
    return (
        tokens_per_read * _INPUT_TURNS / 1_000_000 * input_rate
        + _OUTPUT_TOKENS_PER_GROUP / 1_000_000 * output_rate
    )


def with_estimates(plan: dict, price: ModelPrice | None) -> dict:
    """Add what each group, and the whole plan, would cost to build with the chosen model.

    The saved plan holds no prices: the model can change after the grouping was made.

    Parameters
    ----------
    plan: dict
        Preview artifact from :func:`load_preview`.
    price: ModelPrice | None
        The chosen model's price, or None when it is unknown.

    Returns
    -------
    dict
        The plan with ``estimated_cost_usd`` on it and on each group, None when unknown.
    """
    costs = [
        group_cost_usd(sum(member["bytes"] for member in group["members"]), price)
        for group in plan["groups"]
    ]
    groups = [
        {**group, "estimated_cost_usd": None if cost is None else round(cost, 4)}
        for group, cost in zip(plan["groups"], costs, strict=True)
    ]
    total = None if price is None else round(sum(costs), 2)
    return {**plan, "groups": groups, "estimated_cost_usd": total}


def build_preview(
    config: PipelineConfig, sources: list[str], progress: ProgressCallback | None = None
) -> dict:
    """Group the captured sources for review.

    Parameters
    ----------
    config: PipelineConfig
        Vault paths and clustering settings.
    sources: list[str]
        Paths relative to the input snapshot.
    progress: ProgressCallback | None
        Called with `(done, total)` as sources are embedded.

    Returns
    -------
    dict
        The preview artifact: metadata plus a list of group descriptors,
        each with a stable id, representative title, and members.
    """
    clusters = group_sources(config, sources, progress)

    groups: list[dict] = []
    for members in clusters:
        sized = [(rel, (config.raw_dir / rel).stat().st_size) for rel in members]
        representative = max(sized, key=lambda pair: pair[1])[0]
        groups.append(
            {
                "id": _group_id(members),
                "title": _read_title(config.raw_dir / representative),
                "members": [{"rel": rel, "bytes": size} for rel, size in sized],
            }
        )

    groups.sort(key=lambda group: len(group["members"]), reverse=True)
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "algorithm": config.clustering.algorithm,
        "enabled": config.clustering.enabled,
        "source_count": len(sources),
        "group_count": len(groups),
        "groups": groups,
    }


def run_preview(config: PipelineConfig, sources: list[str]) -> dict[str, int]:
    """Group the captured inputs, then replace the preview and clear its overrides.

    A stop request detected after grouping leaves both files untouched.
    """
    from second_brain.apps.compilation.services import build_progress

    started = build_progress.now_iso()

    def progress(done: int, total: int) -> None:
        build_progress.update_progress(
            phase="grouping", current=done, total=total, started_at=started
        )

    artifact = build_preview(config, sources, progress)
    if not build_progress.stop_requested():
        with vault_lock("grouping"):
            atomic_write(config.data_dir / CLUSTERS_FILENAME, json.dumps(artifact))
            (config.data_dir / OVERRIDES_FILENAME).unlink(missing_ok=True)
    return {"source_count": artifact["source_count"], "group_count": artifact["group_count"]}


def load_preview(data_dir: Path) -> dict | None:
    """Read the saved preview as JSON without validating its structure.

    Parameters
    ----------
    data_dir: Path
        Vault root containing the saved grouping preview.

    Returns
    -------
    dict | None
        Saved preview, or None when absent, unreadable, or invalid JSON.
    """
    path = data_dir / CLUSTERS_FILENAME
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Ignoring invalid cluster preview: %s", exc)
        return None


def _load_overrides(data_dir: Path) -> dict:
    """Return user corrections to the preview, or empty defaults."""
    path = data_dir / OVERRIDES_FILENAME
    if not path.exists():
        return {"excluded": [], "split_groups": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Ignoring invalid cluster overrides: %s", exc)
        return {"excluded": [], "split_groups": []}
    return {
        "excluded": list(data.get("excluded", [])),
        "split_groups": list(data.get("split_groups", [])),
    }


def get_grouping() -> dict | None:
    """Return the last preview and its current user corrections, or None.

    Returns
    -------
    dict | None
        Saved grouping preview with current overrides and what it would cost to build
        with the current model, or None if the preview file is missing, unreadable
        or contains invalid JSON.
    """
    root = get_vault_paths().data_dir
    with vault_lock("grouping"):
        plan = load_preview(root)
        if plan is None:
            return None
        overrides = _load_overrides(root)
    compilation = get_pipeline_config().compilation
    model = model_selection.model_for_estimates(compilation.provider, compilation.model)
    return {**with_estimates(plan, model and model.price), "overrides": overrides}


def update_grouping(overrides: dict) -> dict:
    """Validate member/group IDs against the current preview and atomically save corrections.

    Parameters
    ----------
    overrides: dict
        Excluded source paths and split-group IDs under the excluded and split_groups keys.
        All members and IDs must belong to the saved preview.

    Returns
    -------
    dict
        The validated overrides written to disk.
    """
    root = get_vault_paths().data_dir
    with vault_lock("grouping"):
        plan = load_preview(root)
        if plan is None:
            raise ServiceError("Create a grouping preview first.")
        if not set(overrides["excluded"]) <= preview_members(plan):
            raise ServiceError("An excluded source is not part of this preview.")
        if not set(overrides["split_groups"]) <= {group["id"] for group in plan["groups"]}:
            raise ServiceError("A split group is not part of this preview.")
        atomic_write(root / OVERRIDES_FILENAME, json.dumps(overrides))
    return overrides


def clear_grouping() -> None:
    """Discard the preview and corrections without changing source eligibility."""
    with vault_lock("grouping"):
        clear_preview(get_vault_paths().data_dir)


def apply_overrides(groups: list[dict], overrides: dict) -> list[list[str]]:
    """Resolve preview groups and user corrections into logical work units.

    A popped-out source and the members of a split group each become their
    own singleton; everything else keeps its computed grouping.

    Parameters
    ----------
    groups: list[dict]
        Group descriptors from the preview artifact.
    overrides: dict
        ``excluded`` member paths and ``split_groups`` ids.

    Returns
    -------
    list[list[str]]
        Groups of source paths after applying exclusions and splits.
    """
    excluded = set(overrides.get("excluded", []))
    split = set(overrides.get("split_groups", []))

    units: list[list[str]] = []
    for group in groups:
        member_rels = [member["rel"] for member in group["members"]]
        kept = [rel for rel in member_rels if rel not in excluded]
        popped = [rel for rel in member_rels if rel in excluded]
        if group["id"] in split:
            units.extend([rel] for rel in kept)
        elif kept:
            units.append(kept)
        units.extend([rel] for rel in popped)
    return units


def work_units_from_preview(data_dir: Path) -> list[list[str]] | None:
    """Return the work units implied by the preview plus user overrides.

    Parameters
    ----------
    data_dir: Path
        Vault root holding the artifact and overrides.

    Returns
    -------
    list[list[str]] | None
        Logical work units, or None when no preview artifact is present.
    """
    preview = load_preview(data_dir)
    if preview is None:
        return None
    return apply_overrides(preview["groups"], _load_overrides(data_dir))


def preview_members(preview: dict) -> set[str]:
    """Return every source path covered by a preview artifact.

    Parameters
    ----------
    preview: dict
        Grouping preview containing group member paths.

    Returns
    -------
    set[str]
        All source paths included in the preview groups.
    """
    return {member["rel"] for group in preview["groups"] for member in group["members"]}


def reconcile_work_units(data_dir: Path, staged: list[str]) -> list[list[str]] | None:
    """Map the reviewed preview onto the sources currently staged.

    Each reviewed group is narrowed to the members still staged, and any staged
    source the preview never covered is returned as its own unit. The result
    covers exactly ``staged``, so a drifted staged set keeps the user's grouping
    rather than discarding it.

    Parameters
    ----------
    data_dir: Path
        Vault root holding the preview artifact and overrides.
    staged: list[str]
        Source paths currently staged for the build.

    Returns
    -------
    list[list[str]] | None
        Work units covering exactly ``staged``, or None when no preview exists.
    """
    units = work_units_from_preview(data_dir)
    if units is None:
        return None

    staged_set = set(staged)
    covered: set[str] = set()
    reconciled: list[list[str]] = []

    for unit in units:
        covered.update(unit)
        kept = [rel for rel in unit if rel in staged_set]
        if kept:
            reconciled.append(kept)

    reconciled.extend([rel] for rel in staged if rel not in covered)
    return reconciled


def clear_preview(data_dir: Path) -> None:
    """Delete the saved preview and its overrides, ignoring missing files.

    Parameters
    ----------
    data_dir: Path
        Vault root containing the preview and override files.

    Returns
    -------
    None
    """
    (data_dir / CLUSTERS_FILENAME).unlink(missing_ok=True)
    (data_dir / OVERRIDES_FILENAME).unlink(missing_ok=True)
