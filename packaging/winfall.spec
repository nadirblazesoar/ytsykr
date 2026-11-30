# PyInstaller spec: single-file Windows exe (no Python needed to run).
# Build on Windows:  pip install pyinstaller ".[capture,voice,background,app]"
#                    pyinstaller packaging/winfall.spec
# Produces dist/winfall.exe. Not code-signed; SmartScreen will warn
# until releases are signed (roadmap).
from PyInstaller.utils.hooks import collect_submodules

hidden = collect_submodules("winfall")

a = Analysis(
    ["../src/winfall/__main__.py"],
    pathex=["../src"],
    binaries=[],
    datas=[],
    hiddenimports=hidden,
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="winfall",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,  # CLI + tray app share one exe; console shows logs
    disable_windowed_traceback=False,
)
