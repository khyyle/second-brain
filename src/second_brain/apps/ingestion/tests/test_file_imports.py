"""HTTP contracts for uploading, retrying, and removing individual files."""

from pathlib import Path

import pytest

from second_brain.apps.library.models import Source


def _upload(client, *paths):
    return client.post(
        "/v1/imports",
        {"paths": list(map(str, paths)), "source_type": "auto"},
        content_type="application/json",
    )


def _remove(client, path):
    return client.delete("/v1/imports", query_params={"file_path": str(path)})


def test_import_receipt_and_queue_track_the_worker(api_client, config, tmp_path):
    from second_brain.apps.ingestion.services.file_ingestion import process_next_file

    original = tmp_path / "notes.md"
    original.write_text("# Notes\n\nA document that needs no provider.")
    response = _upload(api_client, original)
    assert response.status_code == 202
    receipt = response.json()
    assert set(receipt) == {"files"}
    managed_path = receipt["files"][0]["file_path"]
    assert managed_path != str(original)
    assert receipt["files"][0]["status"] == "pending"
    assert process_next_file(config)
    queue = api_client.get("/v1/imports").json()
    assert next(row for row in queue if row["file_path"] == managed_path)["status"] == "complete"
    assert original.exists()


def test_mixed_selection_preserves_same_named_files(api_client, tmp_path):
    first = tmp_path / "a" / "notes.md"
    second = tmp_path / "b" / "notes.md"
    for path in (first, second):
        path.parent.mkdir()
        path.write_text(str(path))
    export = tmp_path / "conversations.json"
    export.write_text("[]")
    response = _upload(api_client, first, second, export)
    assert response.status_code == 202
    assert len({row["file_path"] for row in response.json()["files"]}) == 3
    assert Source.objects.filter(source_type="documents").count() == 2
    assert Source.objects.filter(source_type="chatgpt").count() == 1


def test_import_validation_does_not_partially_copy_a_bad_selection(api_client, config, tmp_path):
    original = tmp_path / "notes.md"
    original.write_text("notes")
    assert _upload(api_client, original, tmp_path / "missing.md").status_code == 400
    assert Source.objects.count() == 0
    assert not list(config.drops_dir.rglob("*.md"))


def test_removal_is_immediate_and_explicit_upload_revives_same_version(api_client, tmp_path):
    original = tmp_path / "notes.md"
    original.write_text("notes")
    copied = Path(_upload(api_client, original).json()["files"][0]["file_path"])
    Source.objects.update(status="processing")
    assert _remove(api_client, copied).status_code == 204
    assert not copied.exists()
    assert api_client.get("/v1/imports").json() == []
    assert Source.objects.get().status == "removed"

    response = _upload(api_client, original)
    assert response.json()["files"][0]["status"] == "pending"
    assert copied.read_text() == original.read_text()
    assert Source.objects.get().file_path == str(copied)


def test_reupload_during_parse_replaces_claim_even_with_identical_bytes(api_client, tmp_path):
    original = tmp_path / "same.md"
    original.write_text("same content")
    _upload(api_client, original)
    Source.objects.update(status="processing")
    assert _upload(api_client, original).json()["files"][0]["status"] == "pending"


@pytest.mark.parametrize(
    "target", ["relative", "traversal", "hidden", "linked-file", "linked-dir"]
)
def test_retry_and_delete_reject_unsafe_drop_paths(api_client, config, tmp_path, target):
    outside = tmp_path / "keep.md"
    outside.write_text("keep this file")
    path = config.drops_dir / "note.md"
    if target == "relative":
        path = Path("drops/note.md")
    elif target == "traversal":
        path = config.drops_dir / ".." / ".." / outside.name
    elif target == "hidden":
        path = config.drops_dir / ".hidden.md"
    elif target == "linked-file":
        path.symlink_to(outside)
    else:
        directory = config.drops_dir / "linked"
        directory.symlink_to(tmp_path, target_is_directory=True)
        path = directory / outside.name
    response = api_client.post(
        "/v1/imports/retry", {"file_path": str(path)}, content_type="application/json"
    )
    assert response.status_code == 400
    assert _remove(api_client, path).status_code == 400
    assert outside.read_text() == "keep this file"
