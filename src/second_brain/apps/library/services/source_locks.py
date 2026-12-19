"""Protect raw sources targeted by a parse or captured in a build/preview."""

from pathlib import Path

from second_brain.apps.compilation.models import BuildRun
from second_brain.apps.ingestion.services.source_manifest import managed_imports
from second_brain.apps.library.errors import SourceConflictError


def require_sources_idle(raw_paths: list[str]) -> None:
    """Check under the raw-sources lock, shared with publication and build capture."""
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

    active = BuildRun.objects.filter(
        kind__in=["build", "preview"], status__in=["queued", "running"]
    )
    if any(
        selected.intersection(p.get("sources", []))
        for p in active.values_list("payload", flat=True)
    ):
        raise SourceConflictError(
            "These sources belong to an active job. Finish or cancel it first."
        )
