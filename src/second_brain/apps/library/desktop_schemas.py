"""Desktop readiness and the shared JSON and SSE snapshot schema."""

from ninja import Schema

from second_brain.apps.compilation.schemas import BuildAction, GroupingPlan, JobProgress
from second_brain.apps.inference.schemas import InferenceStatusOut
from second_brain.apps.ingestion.schemas import ImportFile
from second_brain.apps.ingestion.services.triage.worker import TriageStatus
from second_brain.apps.library.schemas import LibraryState, TriageOut


class UpdateReadiness(Schema):
    ready: bool
    reason: str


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
