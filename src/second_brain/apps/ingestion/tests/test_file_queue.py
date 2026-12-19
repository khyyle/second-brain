"""The claim is a version of a managed file, not permission to consume its replacement."""

from pathlib import Path

import pytest

from second_brain.apps.ingestion.services.file_ingestion import process_next_file, recover_files
from second_brain.apps.ingestion.services.parsing import text_handler
from second_brain.apps.ingestion.services.source_manifest import Manifest
from second_brain.apps.library.models import Source
from second_brain.django_config.vault_storage import vault_lock
from second_brain.errors import SecondBrainError


def _queue(config, name, text):
    path = config.drops_dir / "documents" / name
    path.write_text(text)
    Manifest().record_pending(path, "documents")
    return path


@pytest.mark.parametrize("status", ["pending", "processing"])
def test_only_managed_copies_are_consumed(config, tmp_path, api_client, status):
    original = tmp_path / "legacy.md"
    original.write_text("do not touch the original")
    row = Manifest().record_pending(original, "documents")
    Source.objects.filter(pk=row.pk).update(status=status)
    recover_files(config.data_dir, respawn=False)
    assert not process_next_file(config)
    assert api_client.get("/v1/imports").json() == []
    assert Source.objects.get().status == status
    assert original.read_text() == "do not touch the original"


@pytest.mark.parametrize(
    "action", ["remove", "requeue", "edit", "replace-same-bytes", "edit-then-error"]
)
def test_changed_claim_never_publishes_or_deletes_a_replacement(config, monkeypatch, action):
    drop = _queue(config, "notes.md", "initial")
    parse = text_handler.process_text_file

    def change_during_parse(path, stage):
        md = parse(path, stage)
        assert Source.objects.get().status == "processing"
        assert not list(config.raw_dir.rglob("*.md"))
        with vault_lock("imports", blocking=False), vault_lock("raw-sources", blocking=False):
            if action == "remove":
                drop.unlink()
                Source.objects.all().delete()
            elif action == "requeue":
                Manifest().record_pending(drop, "documents")
            elif action == "replace-same-bytes":
                replacement = drop.with_suffix(".new")
                replacement.write_bytes(drop.read_bytes())
                replacement.replace(drop)
            else:
                drop.write_text("updated")
                if action == "edit-then-error":
                    raise SecondBrainError("Error parsing the old version.")
        return md

    with monkeypatch.context() as patch:
        patch.setattr(text_handler, "process_text_file", change_during_parse)
        assert process_next_file(config)
    assert not list(config.raw_dir.rglob("*.md"))
    if action == "remove":
        assert not Source.objects.exists()
        assert not process_next_file(config)
    else:
        assert drop.is_file()
        assert Source.objects.get().status == "pending"
        assert process_next_file(config)
        assert Source.objects.get().status == "complete"
        assert not drop.exists()


def test_duplicate_uses_existing_output_and_preserves_origin(config, monkeypatch, tmp_path):
    _queue(config, "first.txt", "same bytes")
    assert process_next_file(config)
    other = config.drops_dir / "documents" / "other.txt"
    other.write_text("same bytes")
    origin = tmp_path / "original.txt"
    Manifest().record_pending(other, "documents", origin_path=origin)
    monkeypatch.setattr(
        text_handler, "process_text_file", lambda *_: pytest.fail("parsed duplicate")
    )

    assert process_next_file(config)
    row = Source.objects.get(pk=str(other))
    assert (row.status, row.raw_output, row.origin_path) == (
        "duplicate",
        "documents/first.md",
        str(origin),
    )
    assert not other.exists()
    assert not process_next_file(config)


@pytest.mark.parametrize("slot_reused", [False, True])
def test_cleanup_never_unlinks_a_racing_replacement(config, monkeypatch, slot_reused):
    drop = _queue(config, "notes.txt", "published")
    replacement = drop.with_suffix(".new")
    replacement.write_text("arrived during cleanup")
    rename = Path.rename

    def replace_before_capture(path, target):
        if path == drop:
            replacement.replace(drop)
        captured = rename(path, target)
        if path == drop and slot_reused:
            drop.write_text("arrived after capture")
        return captured

    monkeypatch.setattr(Path, "rename", replace_before_capture)
    assert process_next_file(config)
    assert Source.objects.get().status == "complete"
    if slot_reused:
        assert drop.read_text() == "arrived after capture"
        (saved,) = (config.data_dir / ".trash").rglob("notes.txt")
        assert saved.read_text() == "arrived during cleanup"
    else:
        assert drop.read_text() == "arrived during cleanup"


def test_direct_edit_during_publication_restores_old_output(config, monkeypatch):
    drop = _queue(config, "notes.txt", "version to supersede")
    destination = config.raw_dir / "documents/notes.md"
    destination.parent.mkdir()
    destination.write_text("previously published")
    replace = Path.replace

    def edit_during_move(path, target):
        if target == destination:
            drop.write_text("new version")
        return replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", edit_during_move)
        assert process_next_file(config)
    assert destination.read_text() == "previously published"
    assert not destination.with_suffix(".json").exists()
    assert Source.objects.get().status == "pending"
    assert process_next_file(config)
    assert "new version" in destination.read_text()


def test_unsafe_sidecar_rolls_back_markdown_and_preserves_input(config, tmp_path):
    drop = _queue(config, "notes.md", "new content")
    output = config.raw_dir / "documents" / "notes.md"
    output.parent.mkdir()
    output.write_text("previous version")
    target = tmp_path / "outside.json"
    target.write_text("leave alone")
    output.with_suffix(".json").symlink_to(target)

    assert process_next_file(config)
    assert Source.objects.get().status == "failed"
    assert target.read_text() == "leave alone"
    assert output.read_text() == "previous version"
    assert drop.is_file()


def test_text_files_run_in_pending_order_ahead_of_older_pdfs(config):
    pdf = _queue(config, "paper.pdf", "not a pdf")
    first = _queue(config, "z-last-alphabetically.TeX", "latex notes")
    second = _queue(config, "a-first-alphabetically.txt", "plain notes")
    assert process_next_file(config)
    assert not first.exists()
    assert second.exists() and pdf.exists()
    assert process_next_file(config)
    assert not second.exists() and pdf.exists()


def _queue_export(config):
    import json

    _queue(
        config,
        "chat.JSON",
        json.dumps(
            [
                {
                    "title": "Hello",
                    "id": "123",
                    "mapping": {
                        "1": {
                            "message": {
                                "author": {"role": "user"},
                                "content": {"parts": ["question"]},
                            }
                        }
                    },
                }
            ]
        ),
    )


def test_lanes_claim_only_their_own_files_in_order(config):
    pdf = _queue(config, "paper.pdf", "not a pdf")
    notes = [_queue(config, f"{ext}-note.{ext}", ext) for ext in ("TeX", "txt", "md")]
    _queue_export(config)

    assert process_next_file(config, lane="standard")
    assert (config.raw_dir / "chatgpt/hello-123.md").exists()
    assert pdf.exists() and all(note.exists() for note in notes)
    for note in notes:
        assert process_next_file(config, lane="lightweight")
        assert not note.exists()
    assert not process_next_file(config, lane="lightweight")
    assert pdf.exists()
    assert process_next_file(config, lane="standard")
    assert Source.objects.get(pk=str(pdf)).status == "failed"
    _queue(config, "late.md", "late")
    assert not process_next_file(config, lane="standard")


@pytest.mark.parametrize("name, content", [("other.txt", "same bytes"), ("paper.md", "new text")])
def test_lightweight_claim_waits_for_the_same_hash_or_output(config, name, content):
    paper = _queue(config, "paper.pdf", "same bytes")
    Source.objects.filter(pk=str(paper)).update(status="processing")
    note = _queue(config, name, content)
    assert not process_next_file(config, lane="lightweight")
    assert Source.objects.get(pk=str(note)).status == "pending"
    Source.objects.filter(pk=str(paper)).update(status="failed")
    assert process_next_file(config, lane="lightweight")
    assert Source.objects.get(pk=str(note)).status == "complete"


def test_respawn_requeues_text_that_was_in_flight_with_a_pdf(config):
    pdf = _queue(config, "paper.pdf", "crashed")
    note = _queue(config, "note.md", "interrupted")
    Source.objects.filter(pk__in=[str(pdf), str(note)]).update(status="processing")
    recover_files(config.data_dir, respawn=True)
    assert Source.objects.get(pk=str(pdf)).status == "failed"
    assert process_next_file(config, lane="lightweight")
    assert (config.raw_dir / "documents/note.md").is_file()


@pytest.mark.parametrize("resurfaced", [False, True])
def test_reimport_honors_skip_even_after_build_purged_holding(config, triage_store, resurfaced):
    rel = "chatgpt/hello-123.md"
    triage_store.record(rel, "skip", 1.0)
    active = config.raw_dir / rel
    if resurfaced:
        active.parent.mkdir()
        active.write_text("stale re-import")
    _queue_export(config)
    assert process_next_file(config)
    assert Source.objects.get().status == "complete"
    assert not active.exists()
    assert "question" in (config.raw_dir / ".skipped" / rel).read_text()
    assert active.with_suffix(".json").is_file()


def test_exports_precede_documents_and_only_publication_wakes_triage(config):
    _queue(config, "first.txt", "document")
    _queue_export(config)
    observed = []

    def on_publish():
        observed.append(Source.objects.get(status="complete").raw_output)

    assert process_next_file(config, on_publish=on_publish)
    assert observed == ["chatgpt/hello-123.md"]
    assert process_next_file(config, on_publish=on_publish)
    assert observed == ["chatgpt/hello-123.md"]
