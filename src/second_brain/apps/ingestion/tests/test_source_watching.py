"""Discover each stable, eligible file version exactly once."""

from pathlib import Path

from second_brain.apps.ingestion.services.file_ingestion import process_next_file
from second_brain.apps.ingestion.services.source_watching import SourceWatcher
from second_brain.apps.library.models import Source
from second_brain.file_hashing import hash_file
from second_brain.pipeline_config import PipelineConfig, SourceConfig


def test_discover_changed_drops_without_retrying_unchanged_failures(config, manifest):
    watcher = SourceWatcher()
    path = config.drops_dir / "documents" / "note.md"
    path.write_text("first")
    watcher.scan(config)
    assert not Source.objects.exists()
    path.write_text("second revision")
    watcher.scan(config)
    assert not Source.objects.exists()
    watcher.scan(config)
    assert manifest.get_entry(path).sha256 == hash_file(path)
    Source.objects.filter(pk=str(path)).update(status="failed", error="parser unavailable")
    restarted = SourceWatcher()
    restarted.scan(config)
    restarted.scan(config)
    assert manifest.get_entry(path).status == "failed"
    path.write_text("repaired")
    restarted.scan(config)
    assert manifest.get_entry(path).status == "failed"
    restarted.scan(config)
    assert manifest.get_entry(path).status == "pending"
    assert manifest.get_entry(path).sha256 == hash_file(path)


def test_running_watcher_recaptures_a_forgotten_source(watched_config, api_client):
    original = watched_config.sources["research"].path / "paper.md"
    original.write_text("unchanged original")
    watcher = SourceWatcher()
    watcher.scan(watched_config)
    watcher.scan(watched_config)
    assert process_next_file(watched_config)
    assert (
        api_client.delete(
            "/v1/sources", query_params={"raw_path": "research/paper.md"}
        ).status_code
        == 204
    )
    assert not Source.objects.exists()

    watcher.scan(watched_config)
    files = api_client.get("/v1/imports").json()
    assert [(Path(f["file_path"]).name, f["status"]) for f in files] == [("paper.md", "pending")]
    assert process_next_file(watched_config)
    assert "unchanged original" in (watched_config.raw_dir / "research/paper.md").read_text()


def test_removed_watched_original_stays_removed_until_a_new_version(
    watched_config, manifest, api_client
):
    original = watched_config.sources["research"].path / "note.md"
    original.write_text("first revision")
    watcher = SourceWatcher()
    watcher.scan(watched_config)
    watcher.scan(watched_config)
    path = Path(manifest.get_origin_copy(original).file_path)
    original_hash = hash_file(original)
    response = api_client.delete("/v1/imports", query_params={"file_path": str(path)})
    assert response.status_code == 204

    restarted = SourceWatcher()
    restarted.scan(watched_config)
    restarted.scan(watched_config)
    assert api_client.get("/v1/imports").json() == []
    assert not path.exists()
    assert manifest.get_origin_copy(original).origin_sha256 == original_hash
    original.write_text("updated original")
    restarted.scan(watched_config)
    assert not path.exists()
    restarted.scan(watched_config)
    assert path.read_text() == "updated original"
    assert manifest.get_origin_copy(original).status == "pending"


def test_source_filters_apply_to_watched_originals_and_direct_drops(
    config: PipelineConfig, tmp_path: Path
) -> None:
    watched = tmp_path / "watched"
    watched.mkdir()
    documents = config.drops_dir / "documents"
    disabled = config.drops_dir / "paused"
    disabled.mkdir()
    config.sources.update(
        {
            "research": SourceConfig(path=watched, file_types=("pdf",)),
            "documents": SourceConfig(path=documents, file_types=("txt",)),
            "paused": SourceConfig(path=disabled, file_types=("md",), enabled=False),
        }
    )
    nested = watched / ".hidden"
    nested.mkdir()
    for path in [
        watched / "real.pdf",
        watched / "wrong.txt",
        nested / "secret.pdf",
        documents / "real.txt",
        documents / "wrong.pdf",
        disabled / "ignored.md",
    ]:
        path.write_text("source")
    (watched / "link.pdf").symlink_to(watched / "real.pdf")
    (documents / ".hidden.txt").write_text("hidden")
    (documents / "linkdir").symlink_to(watched, target_is_directory=True)
    watcher = SourceWatcher()
    watcher.scan(config)
    watcher.scan(config)
    assert {(Path(row.file_path).name, row.source_type) for row in Source.objects.all()} == {
        ("real.pdf", "research"),
        ("real.txt", "documents"),
    }
