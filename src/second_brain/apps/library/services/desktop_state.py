"""Compose the desktop's read model from the services that own its data."""

from second_brain.apps.compilation.models import BuildRun
from second_brain.apps.compilation.services.build_log import list_build_actions
from second_brain.apps.compilation.services.clustering.preview import get_grouping
from second_brain.apps.inference.services.worker_status import read_worker_statuses
from second_brain.apps.ingestion.services.file_imports import list_imports
from second_brain.apps.ingestion.services.source_manifest import has_active_imports
from second_brain.apps.ingestion.services.triage.worker import read_triage_status
from second_brain.apps.library.services.library_state import get_state
from second_brain.apps.library.services.manual_triage import list_decisions
from second_brain.apps.preferences.services.user_settings import get_pipeline_config
from second_brain.django_config.paths import get_vault_paths


def update_blocker() -> str:
    """Return a reason to delay shutdown, or an empty string when idle."""
    if BuildRun.objects.filter(status__in=BuildRun.ACTIVE_STATUSES).exists():
        return "Wait for builds and grouping previews to finish."
    if has_active_imports():
        return "Wait for imports to finish."
    status = read_triage_status()
    if status and status["current_source"]:
        return "Wait for triage to finish."
    return ""


def get_desktop_state() -> dict:
    """Read library state, per-file imports, triage activity and build/preview runs.

    Database and filesystem reads do not form one atomic snapshot.

    Returns
    -------
    dict
        Library state, jobs with progress, imports, triage decisions, grouping, build
        actions, the selected provider and model, and inference status.
    """
    config = get_pipeline_config()
    jobs = BuildRun.objects.defer("payload", "config_snapshot").order_by("-created_at", "-id")
    displayed = list(jobs.filter(status__in=BuildRun.ACTIVE_STATUSES))
    latest = jobs.exclude(status__in=BuildRun.ACTIVE_STATUSES).first()
    if latest is not None:
        displayed.append(latest)
    return {
        "state": get_state(config),
        "jobs": [{"job": job, "progress": job.progress} for job in displayed],
        "imports": list_imports(),
        "triage": list_decisions(),
        "triage_status": read_triage_status(),
        "grouping_plan": get_grouping(),
        "build_actions": list_build_actions(),
        "compilation_provider": config.compilation.provider,
        "compilation_model": config.compilation.model,
        "inference": {"worker_statuses": read_worker_statuses(get_vault_paths().backend_dir)},
    }
