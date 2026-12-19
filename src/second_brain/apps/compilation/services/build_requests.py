"""Capture build inputs at request time"""

import json
from uuid import uuid4

from asgiref.sync import async_to_sync

from second_brain.apps.compilation.models import BuildRun
from second_brain.apps.compilation.services.build_curation import capture_curation_version
from second_brain.apps.compilation.services.build_snapshots import (
    copy_sources,
    discard_snapshot,
    snapshot_dir,
)
from second_brain.apps.compilation.services.clustering import preview as clustering
from second_brain.apps.compilation.services.staging import get_staging
from second_brain.apps.preferences.services.agent_provider import model_selection
from second_brain.apps.preferences.services.user_settings import (
    get_pipeline_config,
    get_preferences,
)
from second_brain.django_config.errors import ServiceError
from second_brain.django_config.paths import get_vault_paths
from second_brain.django_config.vault_storage import atomic_write, vault_lock


def request_build(*, full: bool = False, dry_run: bool = False, preview: bool = False) -> BuildRun:
    """
    Capture eligible Markdown and preferences before queuing a build or preview.

    Builds and dry runs use the reviewed grouping. A preview starts from scratch.

    Parameters
    ----------
    full: bool
        Include previously built versions. Chat triage eligibility still applies.
    dry_run: bool
        Plan the captured inputs without invoking the compilation agent.
    preview: bool
        Compute optional chat grouping instead of building wiki content.

    Returns
    -------
    BuildRun
        Durable queued attempt referencing its private input directory. New ingestion
        and preference edits cannot change these bytes or settings.

    Notes
    -----
    Inputs are copied before the run becomes visible. The worker reclaims
    abandoned copies on startup under the same lock used here for capture.
    Builds with eligible inputs check before enqueueing that a provider login is saved
    and offers the chosen model. This does not contact the provider or prove the login
    works. The worker checks again at execution time; secrets are never captured with
    these inputs.
    """
    preferences = get_preferences().model_dump(mode="json")
    config = get_pipeline_config(preferences)
    run_id = uuid4()
    with vault_lock("raw-sources"), vault_lock("grouping"):
        root = snapshot_dir(run_id)
        root.mkdir(parents=True, mode=0o700)
        try:
            sources = get_staging(config, full=full).ready
            payload = {"full": full, "dry_run": dry_run, "sources": sources}
            if sources and not dry_run and not preview:
                async_to_sync(model_selection.chosen_model)(
                    config.compilation.provider, config.compilation.model
                )
                payload["curation_version"] = capture_curation_version()
            if not preview:
                payload["work_units"] = clustering.reconcile_work_units(config.data_dir, sources)
            payload["hashes"] = copy_sources(config.data_dir, root, sources)
            return BuildRun.objects.create(
                id=run_id,
                kind="preview" if preview else "build",
                config_snapshot=preferences,
                payload=payload,
            )
        except BaseException:
            discard_snapshot(run_id)
            raise


def get_grouping() -> dict | None:
    """Return the last preview and its current user corrections, or None.

    Returns
    -------
    dict | None
        Saved grouping preview with current overrides and what it would cost to build
        with the model chosen now, or None if no valid preview exists.
    """
    root = get_vault_paths().data_dir
    with vault_lock("grouping"):
        plan = clustering.load_preview(root)
        if plan is None:
            return None
        overrides = clustering._load_overrides(root)
    compilation = get_pipeline_config().compilation
    model = model_selection.model_for_estimates(compilation.provider, compilation.model)
    return {**clustering.with_estimates(plan, model and model.price), "overrides": overrides}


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
        plan = clustering.load_preview(root)
        if plan is None:
            raise ServiceError("Create a grouping preview first.")
        if not set(overrides["excluded"]) <= clustering.preview_members(plan):
            raise ServiceError("An excluded source is not part of this preview.")
        if not set(overrides["split_groups"]) <= {group["id"] for group in plan["groups"]}:
            raise ServiceError("A split group is not part of this preview.")
        atomic_write(root / clustering.OVERRIDES_FILENAME, json.dumps(overrides))
    return overrides


def clear_grouping() -> None:
    """Discard the preview and corrections without changing source eligibility.

    Returns
    -------
    None
    """
    with vault_lock("grouping"):
        clustering.clear_preview(get_vault_paths().data_dir)
