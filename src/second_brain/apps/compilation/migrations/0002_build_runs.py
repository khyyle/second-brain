"""Move build history and queued previews into compilation, retiring the jobs table."""

import uuid

from django.db import migrations, models


def transfer_runs(apps, schema_editor):
    if "jobs_job" not in schema_editor.connection.introspection.table_names():
        return

    # The two tables have different column orders. Copy by name in the same transaction.
    run = apps.get_model("compilation", "BuildRun")
    columns = ", ".join(schema_editor.quote_name(field.column) for field in run._meta.local_fields)
    schema_editor.execute(
        f"INSERT INTO build_runs ({columns}) SELECT {columns} FROM jobs_job "
        "WHERE kind IN ('build', 'preview')"
    )
    schema_editor.execute("DROP TABLE jobs_job")


class Migration(migrations.Migration):
    dependencies = [
        ("compilation", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="BuildRun",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("kind", models.CharField(max_length=40)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("queued", "Queued"),
                            ("running", "Running"),
                            ("succeeded", "Succeeded"),
                            ("failed", "Failed"),
                            ("cancelled", "Cancelled"),
                            ("interrupted", "Interrupted"),
                        ],
                        default="queued",
                        max_length=20,
                    ),
                ),
                ("payload", models.JSONField(default=dict)),
                ("config_snapshot", models.JSONField(default=dict)),
                ("result", models.JSONField(default=dict)),
                ("progress", models.JSONField(default=dict)),
                ("error", models.TextField(blank=True)),
                ("cancel_requested", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("started_at", models.DateTimeField(null=True)),
                ("finished_at", models.DateTimeField(null=True)),
            ],
            options={
                "db_table": "build_runs",
                "ordering": ["-created_at"],
                "indexes": [
                    models.Index(
                        fields=["status", "created_at"],
                        name="build_runs_status_60d07a_idx",
                    )
                ],
            },
        ),
        migrations.RunPython(transfer_runs),
    ]
