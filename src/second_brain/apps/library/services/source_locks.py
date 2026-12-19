"""Protect raw sources targeted by a parse or captured in a build/preview."""

from pathlib import Path

from second_brain.apps.compilation.services import build_runs
from second_brain.apps.ingestion.services.source_manifest import managed_imports
from second_brain.apps.library.errors import SourceConflictError


def require_sources_idle(raw_paths: list[str]) -> None:
    """Check whether an import, build or preview is using any selected source.

    Raises
    ------
    SourceConflictError
        A parse could replace a selected source, or a queued or running build
        or preview has captured it.

    Notes
    -----
    This check does not reserve sources. The raw-sources lock prevents
    publication or a new capture between the check and a subsequent edit.
    """
    selected = set(raw_paths)
    processing = managed_imports().filter(status="processing")
    for path, source_type in processing.values_list("file_path", "source_type"):
        file = Path(path)
        # An export may replace any conversation; its output names aren't known until parsed.
        if file.suffix.lower() == ".json":
            affected = any(rel.startswith("chatgpt/") for rel in selected)
        else:
            affected = f"{source_type}/{file.stem}.md" in selected
        if affected:
            raise SourceConflictError("This source is being parsed. Try again when it finishes.")

    if build_runs.uses_sources(selected):
        raise SourceConflictError(
            "These sources belong to an active job. Finish or cancel it first."
        )
