# -*- mode: python ; coding: utf-8 -*-
r"""PyInstaller spec: onedir release with bundled Chromium and demo assets.

Build (PowerShell):
    scripts/build.ps1
Or:
    $env:PLAYWRIGHT_BROWSERS_PATH="$repo\build\ms-playwright"
    python -m playwright install chromium
    pyinstaller --clean --noconfirm packaging/spec2manual.spec
"""

from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - injected by PyInstaller
SRC = ROOT / "src"
EXAMPLES = ROOT / "examples"
BROWSERS = ROOT / "build" / "ms-playwright"

datas = [
    (str(EXAMPLES), "examples"),
    (str(ROOT / "README.md"), "."),
    (str(ROOT / "LICENSE"), "."),
    (str(ROOT / "THIRD_PARTY_NOTICES.md"), "."),
    (str(ROOT / "docs"), "docs"),
    (str(SRC / "spec2manual" / "gui" / "web"), "gui/web"),
]
if BROWSERS.exists():
    datas.append((str(BROWSERS), "ms-playwright"))

try:
    datas += copy_metadata("spec2manual-agent")
except Exception:
    pass
datas += collect_data_files("playwright")
datas += collect_data_files("webview")
datas += collect_dynamic_libs("webview")

hiddenimports = (
    collect_submodules("spec2manual")
    + collect_submodules("playwright")
    + collect_submodules("webview")
    + [
        "clr",
        "clr_loader",
        "pythonnet",
        "webview.platforms.edgechromium",
        "webview.platforms.winforms",
        "sqlalchemy.dialects.sqlite",
        "sqlalchemy.dialects.postgresql",
        "sqlalchemy.dialects.mysql",
        "pydantic",
        "pydantic_core",
        "pypdf",
        "tkinter",
        "tkinter.ttk",
        "tkinter.filedialog",
        "tkinter.messagebox",
        "tkinter.scrolledtext",
        "typer",
        "rich",
        "docx",
        "PIL._tkinter_finder",
    ]
)

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "entrypoint.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "ruff", "PySide6", "PySide6_Essentials", "shiboken6"],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Spec2Manual",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Spec2Manual",
)
