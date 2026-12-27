"""
Writes THIRD-PARTY-LICENSES.txt, the licences of everything that the installer packs besides ARC. ARC.spec calls it.

Python's own LICENSE.txt for Windows holds most of them, so it is copied from the Python that builds ARC. The code of
others inside Python itself is in python_incorporated_software.txt, and the rest in third_party_notices.txt. LIBRARIES
says who made each packed library. A library that is not listed, or a licence that is missing, stops the build: someone
must then look up its licence first.
"""

import re
import sys
from pathlib import Path

PYTHON, MICROSOFT, OPENSSL, LIBFFI, SQLITE = "Python", "Microsoft", "OpenSSL", "libffi", "SQLite"
# Every file with one of these endings must be listed.
LIBRARY = re.compile(r"\.(dll|pyd|exe)$", re.IGNORECASE)
LIBRARIES = (
    (r"python3\d*\.dll", PYTHON),
    (rf"({'|'.join(map(re.escape, sorted(sys.stdlib_module_names)))})\.pyd", PYTHON),
    (r"vcruntime140(_1)?\.dll|ucrtbase\.dll|api-ms-win-[a-z0-9-]+\.dll", MICROSOFT),
    (r"lib(crypto|ssl)-3(-x64)?\.dll", OPENSSL),
    (r"libffi-8\.dll", LIBFFI),
    (r"sqlite3\.dll", SQLITE),
    (r"tcl86t\.dll|tk86t\.dll|zlib1\.dll", "Tcl/Tk"),
)
# Words that Python's LICENSE.txt must have for each part that this installer packs. The licences of OpenSSL and Tcl/Tk
# stand there without their names, so third_party_notices.txt says which ones they are.
IN_PYTHONS_LICENCE = {
    "Python": "PYTHON SOFTWARE FOUNDATION LICENSE", "Microsoft's runtime": "Microsoft Distributable Code",
    "bzip2": "libbzip2", "OpenSSL": "Apache License", "libffi": "libffi - Copyright",
    "Tcl/Tk": "Regents of the University of",
}
OWN_TEXT = Path(__file__).with_name("third_party_notices.txt")
INSIDE_PYTHON = Path(__file__).with_name("python_incorporated_software.txt")
INSIDE_PYTHON_VERSION = (3, 12)  # the Python whose documentation that file is from


def unknown_libraries(names):
    """The packed libraries whose maker is not in LIBRARIES."""
    names = [re.split(r"[\\/]", name)[-1] for name in names]
    return sorted({n for n in names if LIBRARY.search(n)
                   and not any(re.fullmatch(pattern, n, re.IGNORECASE) for pattern, _maker in LIBRARIES)})


def notices(python_licence):
    """The whole file. ``python_licence`` is the text of LICENSE.txt of the Python that is packed."""
    missing = [name for name, words in IN_PYTHONS_LICENCE.items() if words not in python_licence]
    if missing:
        raise SystemExit(f"Python's LICENSE.txt does not have the licence of {', '.join(missing)}. Find it first.")
    return (OWN_TEXT.read_text(encoding="utf-8") + "\n" + "=" * 78 + "\nPython, and the libraries that come with it\n"
            + "=" * 78 + "\n\n" + python_licence + "\n" + "=" * 78 + "\nCode of others inside Python itself\n"
            + "=" * 78 + "\n\n" + INSIDE_PYTHON.read_text(encoding="utf-8"))


def write(folder, packed_names):
    """Write the file into ``folder``, the finished program. ``packed_names`` are the names of the files in it."""
    if unknown := unknown_libraries(packed_names):
        raise SystemExit(f"No licence is known for {', '.join(unknown)}. Add them to installer/third_party_notices.py.")
    if sys.version_info[:2] != INSIDE_PYTHON_VERSION:
        raise SystemExit(f"{INSIDE_PYTHON.name} is about another Python than {sys.version}. Update it first.")
    licence = Path(sys.base_prefix, "LICENSE.txt").read_text(encoding="utf-8", errors="replace")
    Path(folder, "THIRD-PARTY-LICENSES.txt").write_text(notices(licence), encoding="utf-8")
