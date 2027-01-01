# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec file producing a single windowed TightSpace.exe."""

from PyInstaller.utils.hooks import collect_all

zstd_datas, zstd_binaries, zstd_hiddenimports = collect_all("zstandard")

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=zstd_binaries,
    datas=zstd_datas,
    hiddenimports=[
        "tightspace",
        "tightspace.engine",
        "tightspace.journal",
        "tightspace.locking",
        "tightspace.validation",
        "tightspace.volume",
        "tightspace.zip_format",
        "tightspace.ui.main_window",
        "tightspace.ui.worker",
        "tightspace.ui.dialogs",
        "tightspace.ui.theme",
        *zstd_hiddenimports,
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="TightSpace",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
