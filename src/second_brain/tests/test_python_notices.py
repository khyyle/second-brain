"""Exercise the Mac notice generator with real, minimal installed wheel records."""

import sysconfig
from pathlib import Path
from runpy import run_path

import pytest

GENERATOR = Path(__file__).resolve().parents[3] / "packaging/macos/python_notices.py"
write_notices = run_path(str(GENERATOR))["write_notices"]


@pytest.fixture
def wheel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "LICENSE.txt").write_text("Interpreter license")
    monkeypatch.setattr(sysconfig, "get_path", lambda name: str(tmp_path))
    info = tmp_path / "example-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Name: Example\nVersion: 1.0\n")
    (tmp_path / "unrelated_name").mkdir()
    (tmp_path / "unrelated_name/binary.so").touch()
    (info / "RECORD").write_text("unrelated_name/binary.so,,\n")
    return info


def test_select_wheels_by_frozen_files(wheel: Path) -> None:
    source = str(wheel.parent / "unrelated_name/binary.so")
    output = wheel.parent / "Python.txt"
    write_notices([], output)
    assert "example==" not in output.read_text()
    with pytest.raises(ValueError, match="example==1.0"):
        write_notices([source], output)

    notice = wheel / "licenses/vendor/font.txt"
    notice.parent.mkdir(parents=True)
    notice.write_bytes(b"Font \xa9 owner")
    (wheel / "NOTICE").write_text("Acknowledgements")
    with (wheel / "RECORD").open("a") as record:
        record.write(f"{wheel.name}/licenses/vendor/font.txt,,\n{wheel.name}/NOTICE,,\n")
    write_notices([source], output)
    text = output.read_text()
    assert "Interpreter license" in text
    assert "example==1.0" in text
    assert "Font © owner" in text
    assert "Acknowledgements" in text
