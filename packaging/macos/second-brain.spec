# PyInstaller owns the macOS code/resource split, relative links and ad hoc signing.
# The Swift executable, not the frozen console helper, owns the app identity.
import os
import plistlib
import subprocess
import sys
from pathlib import Path

from macholib.mach_o import LC_RPATH
from macholib.MachO import MachO
from PyInstaller.utils.hooks import (
    collect_all, collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata,
)

from second_brain.macos_release import bundle_versions

sys.path.insert(0, SPECPATH)
from python_notices import write_notices

root = Path(SPECPATH).parents[1]
resources = root / "gui/SecondBrainBar/Resources"
info = plistlib.loads((resources / "Info.plist").read_bytes())
info.update(bundle_versions(root))
work = root / "build/macos"
venv = Path(sys.prefix)
pi = "second_brain/cloud_llm/pi"
helper = Path(os.environ["PI_DIRECTORY"])

# SwiftPM adds an absolute fallback to its own toolchain. Only the OS Swift
# runtime belongs on the search path of the staged, arm64-only executable.
swift = work / "SecondBrainBar"
for cmd, _, data in MachO(str(swift)).headers[0].commands:
    if cmd.cmd == LC_RPATH and data.startswith(b"/") and not data.startswith(b"/usr/lib/"):
        path = data.rstrip(b"\0").decode()
        subprocess.run(["xcrun", "install_name_tool", "-delete_rpath", path, swift], check=True)

# Django, Docling and MLX resolve modules by name at runtime.
datas, binaries, hidden = collect_all("docling")
datas += collect_data_files("second_brain.apps.wiki", subdir="obsidian")
hidden += collect_submodules("second_brain", filter=lambda name: "tests" not in name.split("."))
hidden += collect_submodules("mlx_vlm.models")
hidden += ["mlx._reprlib_fix"]
for package in ("docling_core", "docling_ibm_models", "mlx", "llama_cpp"):
    datas += collect_data_files(package)
# Exclude fallback metrics without confirmed redistribution terms, plus unused maps.
excluded_pdf_data = [
    "fonts/custom/Microsoft/**",
    "glyphs/custom/TeX/**", "glyphs/custom/MathematicalPi/MathematicalPi.dat*",
    "cmap-resources.txt", "cmap-resources/deprecated/**", "cmap-resources/Adobe-Identity-0/**",
    "cmap-resources/Adobe-Japan1-7/jis*.txt",
]
datas += collect_data_files(
    "docling_parse", excludes=[f"pdf_resources/{pattern}" for pattern in excluded_pdf_data],
)
for distribution in (
    "docling-core", "docling-ibm-models", "docling-parse", "llama-cpp-python",
    "mlx", "mlx-vlm", "django-ninja", "mcp", "second-brain",
):
    datas += copy_metadata(distribution)
for package in ("llama_cpp", "sqlite_vec"):
    binaries += collect_dynamic_libs(package)

datas += [
    (str(resources / "MenuBarIcon.png"), "."),
    (str(root / "LICENSE"), "licenses/second-brain"),
    (str(Path(SPECPATH) / "notices/docling-parse"), "licenses/docling-parse"),
    (str(Path(SPECPATH) / "notices/native"), "licenses/native"),
    (str(venv / "bin/node.LICENSE"), "licenses"),
    (str(Path(SPECPATH) / "notices/NODE-SUPPLEMENT.txt"), "licenses"),
    (str(venv / "share/doc/git/licenses"), "licenses"),
    (str(helper / "pi-helper.mjs"), pi),
    (str(helper / "node_modules"), f"{pi}/node_modules"),
]
analysis = Analysis(
    ["entry.py"], binaries=binaries, datas=datas, hiddenimports=hidden,
    # Local inference needs neither training datasets nor XML Schematron validation.
    excludes=["datasets", "pyarrow", "lxml.isoschematron"],
    # Ship the source alongside the bytecode of these MPL-covered modules.
    module_collection_mode={"certifi": "pyz+py", "tqdm": "pyz+py"},
)
# Transformers can discover an excluded package via leftover wheel metadata.
# The local API uses neither the Django admin site nor translations (USE_I18N=False).
unused_data = (
    "datasets-", "pyarrow-", "django/contrib/admin/static/", "django/contrib/gis/static/",
    "docx/templates/", "pptx/templates/", "jsonschema/benchmarks/",
    "sklearn/datasets/data/", "sklearn/datasets/descr/", "sklearn/datasets/images/",
    "sklearn/datasets/tests/",
)
app_data = [
    entry for entry in analysis.datas
    if not entry[0].startswith(unused_data)
    # The local wheel's installation metadata records the builder's checkout path.
    and not entry[0].endswith((".dist-info/direct_url.json", ".dist-info/uv_cache.json"))
    and not (entry[0].startswith("django/") and entry[0].endswith((".mo", ".po")))
]
notices = work / "Python.txt"
write_notices(
    (src for table in (analysis.pure, analysis.scripts, analysis.binaries, app_data)
     for _, src, kind in table if kind != "SYMLINK"),
    notices,
)
app_data.append(("licenses/Python.txt", str(notices), "DATA"))
backend = EXE(
    PYZ(analysis.pure), analysis.scripts, [], exclude_binaries=True,
    name="second-brain", console=True, target_arch="arm64", upx=False,
)
# Override the console bootloader's default; this is an LSUIElement app.
info.update(LSBackgroundOnly=False, LSMinimumSystemVersion=os.environ["MACOSX_DEPLOYMENT_TARGET"])
executables = [
    ("SecondBrainBar", str(swift), "EXECUTABLE"),
    ("node", str(venv / "bin/node"), "EXECUTABLE"),
    ("git", str(venv / "bin/git"), "EXECUTABLE"),
]
app = BUNDLE(
    executables, backend, analysis.binaries, app_data,
    name="Second Brain.app", icon=str(work / "AppIcon.icns"), info_plist=info,
)
# Docling enumerates this directory and parses every file, even a placeholder.
Path(app.name, "Contents/Resources/docling_parse/pdf_resources/fonts/custom/Microsoft").mkdir()
