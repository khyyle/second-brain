"""Build and preview attempts, and compilation results for specific source versions."""

import uuid

from django.db import models


class BuildRun(models.Model):
    """One user-requested build or grouping preview, including its captured inputs."""

    class Status(models.TextChoices):
        QUEUED = "queued"
        RUNNING = "running"
        SUCCEEDED = "succeeded"
        FAILED = "failed"
        CANCELLED = "cancelled"
        INTERRUPTED = "interrupted"

    ACTIVE_STATUSES = (Status.QUEUED, Status.RUNNING)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=40)
    status = models.CharField(max_length=20, choices=Status, default=Status.QUEUED)
    payload = models.JSONField(default=dict)
    config_snapshot = models.JSONField(default=dict)
    result = models.JSONField(default=dict)
    progress = models.JSONField(default=dict)
    error = models.TextField(blank=True)
    cancel_requested = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "build_runs"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "created_at"])]


class CompiledSource(models.Model):
    raw_path = models.TextField(primary_key=True)
    compiled_at = models.DateTimeField()
    content_hash = models.TextField(null=True)

    class Meta:
        db_table = "compiled"


class DeferredSource(models.Model):
    raw_path = models.TextField(primary_key=True)
    reason = models.TextField()
    deferred_at = models.DateTimeField()
    retryable = models.BooleanField(default=True)
    content_hash = models.TextField(null=True)

    class Meta:
        db_table = "deferred_sources"
