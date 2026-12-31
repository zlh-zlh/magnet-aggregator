# -*- mode: python ; coding: utf-8 -*-

import os
import PySide6

_qt_qm = os.path.join(os.path.dirname(PySide6.__file__), 'translations', 'qtbase_zh_CN.qm')

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('data/sites.default.json', 'data'), ('data/nav_sources.default.json', 'data'), ('assets/app_icon.png', 'assets'), (_qt_qm, 'PySide6/translations')],
    hiddenimports=['lxml.etree', 'bs4', 'winreg'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'PySide6.QtNetwork', 'PySide6.QtQml'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='磁力聚合搜索',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['assets/app_icon.ico'],
)
