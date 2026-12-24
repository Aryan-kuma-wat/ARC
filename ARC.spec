# -*- mode: python ; coding: utf-8 -*-
# Builds dist/ARC, the program that installer/ARC.iss packs. See docs/INSTALLER.md.
# ARC.exe is the terminal and ARC-Window.exe the window. Both are arc.py; only the second has no console.

# ARC does not use these. pyautogui imports them only if they are there.
#   mouseinfo: GPLv3, which does not fit ARC's MIT license.
#   cv2, numpy: large, and only for finding pictures on the screen.
UNUSED = ['mouseinfo', 'cv2', 'numpy']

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

# PyInstaller's own Tk hook sets TCL_LIBRARY and TK_LIBRARY for good, so every program that ARC opens would get them,
# and other Tk programs would break. arc_window.start_tk sets them only while Tk starts.
TK_HOOK = 'pyi_rth__tkinter'
if TK_HOOK not in [name for name, _path, _kind in a.scripts]:
    raise SystemExit(f'{TK_HOOK} was not found. Check how this PyInstaller sets TCL_LIBRARY before you build.')
scripts = [entry for entry in a.scripts if entry[0] != TK_HOOK]

pyz = PYZ(a.pure)


def program(name, console):
    return EXE(
        pyz,
        scripts,
        [],
        exclude_binaries=True,
        name=name,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=console,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )


coll = COLLECT(
    program('ARC', console=True),
    program('ARC-Window', console=False),
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='ARC',
)
