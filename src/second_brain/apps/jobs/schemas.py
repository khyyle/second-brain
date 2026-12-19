"""Public job records omit internal payloads and captured configuration."""

from typing import Any

from ninja import ModelSchema, Schema

from second_brain.apps.compilation.models import BuildRun


class JobOut(ModelSchema):
    class Meta:
        model = BuildRun
        fields = [
            "id",
            "kind",
            "status",
            "result",
            "error",
            "cancel_requested",
            "created_at",
            "started_at",
            "finished_at",
        ]


class JobPage(Schema):
    items: list[JobOut]
    total: int
    limit: int
    offset: int


class JobProgress(Schema):
    """Progress counters and activity for one build or preview."""

    job: JobOut
    progress: dict[str, Any]
