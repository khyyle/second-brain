"""HTTP contract for replacing watched-folder settings."""

from pathlib import Path

from django.test import Client


def test_duplicate_folder_name_does_not_replace_saved_settings(
    api_client: Client, tmp_path: Path
) -> None:
    folders_url = "/v1/watched-folders"
    folder = {
        "name": "papers",
        "path": str(tmp_path / "papers"),
        "enabled": True,
        "file_types": ["pdf"],
        "force_parse_lane": None,
    }
    saved = api_client.put(folders_url, [folder], content_type="application/json")
    assert saved.status_code == 200
    assert saved.json() == [folder]

    rejected = api_client.put(
        folders_url,
        [folder, {**folder, "path": str(tmp_path / "other")}],
        content_type="application/json",
    )
    assert rejected.status_code == 400
    assert (
        rejected.json()["detail"]
        == "Watched-folder names must be unique and cannot use built-in lanes."
    )
    assert api_client.get(folders_url).json() == [folder]
