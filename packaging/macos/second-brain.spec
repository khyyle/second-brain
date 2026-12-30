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

# SwiftPM embeds the build Mac's toolchain path. Other Macs load Swift from /usr/lib.
swift = work / "SecondBrainBar"
for cmd, _, data in MachO(str(swift)).headers[0].commands:
    if cmd.cmd == LC_RPATH and data.startswith(b"/") and not data.startswith(b"/usr/lib/"):
        path = data.rstrip(b"\0").decode()
        subprocess.run(["xcrun", "install_name_tool", "-delete_rpath", path, swift], check=True)

# PyInstaller misses modules that Django, Docling and MLX import by name at runtime.
datas, binaries, hidden = collect_all("docling")
datas += collect_data_files("second_brain.apps.wiki", subdir="obsidian")
hidden += collect_submodules("second_brain", filter=lambda name: "tests" not in name.split("."))
hidden += collect_submodules("mlx_vlm.models")
hidden += ["mlx._reprlib_fix"]
for package in ("docling_core", "docling_ibm_models", "mlx", "llama_cpp"):
    datas += collect_data_files(package)

# docling-parse 5.8 uses the top-level font metrics when a PDF omits character widths.
# It skips the duplicates and undefined subdirectories.
unused_pdf_data = [
    "fonts/custom/Microsoft/duplicates/**", "fonts/custom/Microsoft/undefined/**",
    "glyphs/custom/TeX/**", "glyphs/custom/MathematicalPi/MathematicalPi.dat*",
    "cmap-resources.txt", "cmap-resources/deprecated/**", "cmap-resources/Adobe-Identity-0/**",
    "cmap-resources/Adobe-Japan1-7/jis*.txt",
]
datas += collect_data_files(
    "docling_parse", excludes=[f"pdf_resources/{pattern}" for pattern in unused_pdf_data],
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
    excludes=["datasets", "pyarrow", "lxml.isoschematron"],
    # pyz+py includes the Python source required by these packages' MPL licenses.
    module_collection_mode={"certifi": "pyz+py", "tqdm": "pyz+py"},
)

# Transformers checks wheel metadata to decide whether datasets and pyarrow are installed.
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
# PyInstaller treats the console backend as a background app. The Swift menu bar needs windows.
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
