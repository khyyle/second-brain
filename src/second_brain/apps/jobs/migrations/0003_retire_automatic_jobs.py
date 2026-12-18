from django.db import migrations


def retire_automatic_jobs(apps, schema_editor):
    # Source rows and wiki page hashes, not historical attempts, own this work.
    jobs = apps.get_model("jobs", "Job").objects.using(schema_editor.connection.alias)
    jobs.filter(kind__in=["ingest", "index"]).delete()


class Migration(migrations.Migration):
    dependencies = [("jobs", "0002_job_heartbeat_at_job_progress")]

    operations = [migrations.RunPython(retire_automatic_jobs, migrations.RunPython.noop)]
