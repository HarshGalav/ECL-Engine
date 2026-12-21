# PyInstaller spec: `uv run --group build pyinstaller packaging/ecl.spec --noconfirm`
# Output: dist/ecl/ (a folder; copy it whole). See ADR 0022.
import json
import subprocess
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).parent
import sys

sys.path.insert(0, str(ROOT / "src"))
from ecl.audit.manifest import KEY_PACKAGES  # noqa: E402


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


info = ROOT / "build" / "build_info.json"
info.parent.mkdir(exist_ok=True)
info.write_text(json.dumps({"commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain"))}))

datas = [
    (str(info), "."),
    (str(ROOT / "uv.lock"), "."),
    (str(ROOT / "configs"), "configs"),
    (str(ROOT / "docs" / "assumptions.md"), "docs"),
    (str(ROOT / "docs" / "decisions" / "README.md"), "docs/decisions"),
    (str(ROOT / "src" / "ecl" / "report" / "templates"), "ecl/report/templates"),
    *collect_data_files("docx"),
]
for package in KEY_PACKAGES:
    datas += copy_metadata(package)

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT / "src")],
    datas=datas,
    hiddenimports=collect_submodules("ecl"),
    excludes=["anthropic", "numba", "shap", "sklearn", "formulas", "hypothesis", "matplotlib", "mypy", "pyarrow", "pytest", "streamlit", "tkinter"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="ecl", console=True)
COLLECT(exe, a.binaries, a.datas, name="ecl")
