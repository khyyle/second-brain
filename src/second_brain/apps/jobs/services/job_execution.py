"""Execute a claimed job with fixed inputs; model calls stay outside DB transactions."""

from second_brain.apps.compilation.models import BuildRun


def execute_job(run: BuildRun) -> dict:
    """Execute a build or preview from its captured inputs, outside the claim transaction."""
    from second_brain.apps.compilation.services.build_curation import finalize_build_curation
    from second_brain.apps.compilation.services.build_records import BuildStore
    from second_brain.apps.compilation.services.build_snapshots import verified_snapshot
    from second_brain.apps.compilation.services.clustering.planning import (
        group_sources,
        split_oversized,
    )
    from second_brain.apps.compilation.services.clustering.preview import run_preview
    from second_brain.apps.jobs.outcomes import StageOutcome
    from second_brain.apps.jobs.services import job_progress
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
            and not job_progress.stop_requested()
        ):
            finalize_build_curation(payload.get("curation_version"))
    return result
