"""One desktop read model, shared by the JSON endpoint and SSE snapshots."""

from ninja import Schema

from second_brain.apps.compilation.schemas import BuildAction, GroupingPlan
from second_brain.apps.inference.schemas import InferenceStatusOut
from second_brain.apps.ingestion.schemas import ImportFile
from second_brain.apps.jobs.schemas import JobProgress
from second_brain.apps.library.schemas import LibraryState, TriageOut


class TriageStatus(Schema):
    current_source: str | None
    started_at: str | None
    error: str | None


class DesktopState(Schema):
    state: LibraryState
    jobs: list[JobProgress]
    imports: list[ImportFile]
    triage: list[TriageOut]
    triage_status: TriageStatus | None
    grouping_plan: GroupingPlan | None
    build_actions: list[BuildAction]
    compilation_provider: str
    compilation_model: str
    inference: InferenceStatusOut
