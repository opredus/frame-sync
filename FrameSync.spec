# -*- mode: python ; coding: utf-8 -*-
# PyInstaller: gera dist/FrameSync/FrameSync.exe
# uso: pyinstaller FrameSync.spec --noconfirm

from PyInstaller.utils.hooks import collect_dynamic_libs

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=collect_dynamic_libs("av"),
    datas=[("assets/icon.png", "assets")],
    hiddenimports=[],
    excludes=["tkinter", "matplotlib", "scipy", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
              "PySide6.Qt3DCore", "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtMultimedia",
              "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtPdf"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="FrameSync",
    icon="assets/icon.ico",
    console=False,
    version="version_info.txt",
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="FrameSync")
