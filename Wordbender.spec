# Build with build_windows.ps1 so the environment and metadata are verified first.
from pathlib import Path

root = Path(SPECPATH)

a = Analysis(
    [str(root / "wordbender_gui.py")],
    pathex=[str(root)],
    binaries=[],
    datas=[
        (str(root / "icons"), "icons"),
        (str(root / "THIRD_PARTY_NOTICES.md"), "."),
        (str(root / "THIRD_PARTY_NOTICES"), "THIRD_PARTY_NOTICES"),
        (str(root / "build" / "build-manifest.json"), "."),
        (str(root / "update_helper.ps1"), "."),
    ],
    hiddenimports=["packaged_smoke"],
    hookspath=[str(root / "packaging" / "hooks")],
    hooksconfig={},
    runtime_hooks=[],
    # QtCore/QtGui/QtWidgets hooks collect their DLLs and platform/image plugins.
    # The installed PySide metapackage also has these large, unused modules.
    excludes=["PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick", "PySide6.QtPdf", "PySide6.QtPdfWidgets"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Wordbender",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(root / "icons" / "Wordbender.ico"),
    version=str(root / "build" / "version_info.txt"),
    contents_directory="_internal",
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Wordbender")
