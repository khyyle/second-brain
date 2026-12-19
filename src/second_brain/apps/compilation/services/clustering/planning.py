"""Group selected sources and bound the work assigned to each agent run."""

from second_brain.apps.compilation.services.clustering import cluster_scoped_sources, get_clusterer
from second_brain.apps.compilation.services.clustering.sources import ProgressCallback
from second_brain.pipeline_config import PipelineConfig


def group_sources(
    config: PipelineConfig, sources: list[str], progress: ProgressCallback | None = None
) -> list[list[str]]:
    """Group the supplied sources when no reviewed grouping is available."""
    if not config.clustering.enabled:
        return [[source] for source in sources]
    return cluster_scoped_sources(
        sources,
        config.raw_dir,
        get_clusterer(config.clustering),
        config.clustering.sources,
        signature_chars=config.clustering.signature_chars,
        progress=progress,
    )


def split_oversized(clusters: list[list[str]], max_size: int) -> list[list[str]]:
    """Split clusters larger than ``max_size`` into bounded batches.

    A single agent run stays a bounded, coherent unit, so any cluster
    larger than the cap is divided into batches that each fit one run.

    Parameters
    ----------
    clusters: list[list[str]]
        Source clusters to bound.
    max_size: int
        Maximum number of sources per agent run.

    Returns
    -------
    list[list[str]]
        Work units, each with at most ``max_size`` sources.
    """
    units: list[list[str]] = []
    for cluster in clusters:
        if len(cluster) <= max_size:
            units.append(cluster)
            continue
        for start in range(0, len(cluster), max_size):
            units.append(cluster[start : start + max_size])
    return units
