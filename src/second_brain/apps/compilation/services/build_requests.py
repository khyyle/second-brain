"""Capture inputs and queue builds and grouping previews."""

from uuid import uuid4

from asgiref.sync import async_to_sync

from second_brain.apps.compilation.models import BuildRun
from second_brain.apps.compilation.services.build_curation import capture_curation_version
from second_brain.apps.compilation.services.build_snapshots import (
    copy_sources,
    discard_snapshot,
    snapshot_dir,
)
from second_brain.apps.compilation.services.clustering.preview import reconcile_work_units
from second_brain.apps.compilation.services.staging import get_staging
from second_brain.apps.preferences.services.agent_provider import model_selection
from second_brain.apps.preferences.services.user_settings import (
    get_pipeline_config,
    get_preferences,
)
from second_brain.django_config.vault_storage import vault_lock, work_admission


def request_build(*, full: bool = False, dry_run: bool = False, preview: bool = False) -> BuildRun:
    """
    Capture eligible Markdown and preferences before queuing a build or preview.

    Builds and dry runs use the reviewed grouping. A preview starts from scratch.

    Parameters
    ----------
    full: bool
        Include previously built and deferred versions that pass triage.
    dry_run: bool
        Request a plan without compiling any sources.
    preview: bool
        Request a new grouping preview instead of a build.

    Returns
    -------
    BuildRun
        Durable queued attempt referencing its private input directory. New ingestion
        and preference edits cannot change these bytes or settings.

    Notes
    -----
    For a nonempty build, this checks that a saved login offers the chosen
    model. The check does not contact the provider or verify the credentials.
    Dry runs and previews skip it. The snapshot excludes the saved login.
    """
    preferences = get_preferences().model_dump(mode="json")
    config = get_pipeline_config(preferences)
    run_id = uuid4()
    with work_admission(), vault_lock("raw-sources"), vault_lock("grouping"):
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
                payload["work_units"] = reconcile_work_units(config.data_dir, sources)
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
