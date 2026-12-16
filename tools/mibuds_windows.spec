# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build specification for MiBuds Windows (onedir windowed bundle)."""

from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821

a = Analysis(
    [str(ROOT / "mibuds_app.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        (str(ROOT / "web_ui"), "web_ui"),
        (str(ROOT / "assets" / "icon.ico"), "assets"),
        (str(ROOT / "assets" / "icon.png"), "assets"),
        (str(ROOT / "assets" / "device_catalog.json"), "assets"),
        (str(ROOT / "assets" / "locales"), "assets/locales"),
        (str(ROOT / "assets" / "xiaomi_8_pro"), "assets/xiaomi_8_pro"),
    ],
    hiddenimports=[
        "controllers.bluetooth.windows_discovery",
        "controllers.bluetooth.discovery",
        "controllers.bluetooth.sdp",
        "controllers.audio.commute_sound",
        "webview",
        "webview.platforms.winforms",
        "webview.platforms.edgechromium",
        "clr",
        "clr_loader",
        "pythonnet",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["gi", "gtk", "tkinter", "matplotlib", "numpy", "scipy", "pytest"],
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MiBuds Windows",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "icon.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="MiBuds Windows",
)
