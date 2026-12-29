"""Collect attribution for wheels used by the frozen app, not the development environment."""

import re
import sys
import sysconfig
from collections.abc import Iterable
from importlib.metadata import PackagePath, distributions
from pathlib import Path

# Missing or abbreviated wheel texts. Recheck the upstream release on version changes.
SUPPLEMENTS = {
    "antlr4-python3-runtime==4.9.3": "ANTLR.txt",
    "pyobjc-core==12.1": "PyObjC.txt",
    "pyobjc-framework-coreml==12.1": "PyObjC.txt",
    "pyobjc-framework-vision==12.1": "PyObjC.txt",
    "rapidocr==3.8.0": "RapidOCR.txt",
    "sentencepiece==0.2.1": "Apache-2.0.txt",
    "sqlite-vec==0.1.9": "sqlite-vec.txt",
    "tokenizers==0.22.2": "Apache-2.0.txt",
}


def _is_notice(file: PackagePath) -> bool:
    # PEP 639 includes arbitrary filenames, e.g. the PDFium build's component licenses.
    if ".dist-info/licenses/" in str(file):
        return True
    pattern = r"(licen[cs]e|copying|copyright|notice|authors)([._-].*)?"
    return file.suffix not in {".py", ".pyc"} and bool(re.fullmatch(pattern, file.name, re.I))


def _read_text(path: Path) -> str:
    data = path.read_bytes()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        # PDFium's FreeType notice uses a Latin-1 copyright symbol.
        return data.decode("latin-1")


def write_notices(sources: Iterable[str], output: Path) -> None:
    """Match PyInstaller input paths to wheel RECORDs and preserve the original notices.

    Parameters
    ----------
    sources : iterable of str
        Paths of selected modules, hooks, data and native libraries before freezing.
    output : Path
        Text resource to include before the bundle is signed.
    """
    selected = {Path(path) for path in sources}
    parts = [
        "Python runtime and package notices\n"
        "This software uses the FreeType Project and is based in part on the work of "
        "the Independent JPEG Group.\n"
        "For the MPL-covered certifi and tqdm modules, source is included in the "
        "certifi and tqdm directories under Contents/Resources.\n",
        f"CPython {sys.version.split()[0]}\n",
        (Path(sysconfig.get_path("stdlib")) / "LICENSE.txt").read_text(encoding="utf-8"),
    ]
    # Setuptools adds its _vendor directory to sys.path. Its files are already in its RECORD.
    wheels = distributions(path=[sysconfig.get_path("purelib")])
    for dist in sorted(wheels, key=lambda item: item.name.lower()):
        name = dist.name.lower().replace("_", "-")
        if name in {"second-brain", "astral-dev-toolchain-git"}:  # Packaged separately.
            continue
        files = dist.files
        if not files:
            raise ValueError(f"Missing wheel file list for {dist.name}")
        if not any(file.locate() in selected for file in files):
            continue
        key = f"{name}=={dist.version}"
        texts = {str(f): f.locate() for f in sorted(files) if _is_notice(f)}
        if key in SUPPLEMENTS:
            supplement = SUPPLEMENTS[key]
            texts[supplement] = Path(__file__).with_name("notices") / supplement
        if not texts:
            raise ValueError(f"Review missing license text for {key}")
        parts.append(f"\n{'=' * 72}\n{key}\n")
        for label, path in texts.items():
            parts.extend([f"--- {label} ---", _read_text(path)])
    output.write_text("\n".join(parts), encoding="utf-8")
