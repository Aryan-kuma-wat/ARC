"""
PyInstaller runtime hook: runs inside the built ARC.exe, before arc.py.

PyInstaller's starter adds ARC's own folder to the Windows DLL search with SetDllDirectoryW, and every program that
ARC opens inherits that. Those programs could then load ARC's copy of a DLL instead of their own. Undo it, so that
they start exactly as they do from ``python arc.py``. ARC's own modules do not need it: Python looks for the DLLs of
an extension module next to that module.
"""

import ctypes

ctypes.windll.kernel32.SetDllDirectoryW(None)
