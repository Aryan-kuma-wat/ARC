# -*- mode: python ; coding: utf-8 -*-
# Builds dist/ARC, the program that installer/ARC.iss packs. See docs/INSTALLER.md.

# ARC does not use these. pyautogui imports them only if they are there.
#   mouseinfo: GPLv3, which does not fit ARC's MIT license.
#   tkinter:   PyInstaller would also set TCL_LIBRARY and TK_LIBRARY for every program that ARC opens.
#   cv2, numpy: large, and only for finding pictures on the screen.
UNUSED = ['mouseinfo', 'tkinter', '_tkinter', 'cv2', 'numpy']

a = Analysis(
    ['arc.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=['installer/restore_dll_search.py'],
    excludes=UNUSED,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='ARC',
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
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='ARC',
)
