"""
W13: the Windows installer, on a machine that has never had ARC. Installs it, checks the installed program against
this checkout, and uninstalls it again.

DISPOSABLE CI RUNNER ONLY, like the rest of tests_live/. Needs the built installer in ARC_INSTALLER. The workflow
builds it with a marker in GEMINI_API_KEY and in a .env file (ARC_KEY_MARKER), to prove that neither is packed.
"""

import ast
import marshal
import os
import re
import subprocess
import sys
import tempfile
import types
import unittest
from functools import partial
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from installer import third_party_notices
from tests_live.arc_terminal import ArcTerminal, installed_program_env
from tests_live.test_live_windows_launch import LIVE_ENABLED, _notepad_pids, _wait_until

ROOT = Path(__file__).resolve().parent.parent
INSTALLER = os.environ.get("ARC_INSTALLER", "")
LOCAL = Path(os.environ.get("LOCALAPPDATA", ""))
APP = LOCAL / "Programs" / "ARC"
SETTINGS = LOCAL / "ARC"
SHORTCUT = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/ARC.lnk"
WINDOW_SHORTCUT = SHORTCUT.with_name("ARC Window.lnk")
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{6E0B0C0A-5C1B-4F0B-9B53-0D2C3C0A7A41}_is1"
QUIET = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]


def install():
    return subprocess.run([INSTALLER, *QUIET], timeout=300).returncode


def uninstall():
    return subprocess.run([str(APP / "unins000.exe"), *QUIET], timeout=300).returncode


def registered(hive):
    import winreg
    try:
        with winreg.OpenKey(getattr(winreg, hive), UNINSTALL_KEY) as key:
            return winreg.QueryValueEx(key, "DisplayName")[0]
    except FileNotFoundError:
        return None


def run(program, *args, **env):
    """One command without a terminal. Returns the exit code and what was printed."""
    done = subprocess.run([*program, *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=120,
                          cwd=Path.home(), env=installed_program_env(**env))
    text = (done.stdout + done.stderr).decode("utf-8", "replace").replace("\r", "")
    return done.returncode, re.sub(r"trace-[0-9a-f]+", "trace-ID", text)


def same_code(built, source):
    """The two code objects do the same, wherever their files are."""
    parts = ("co_code", "co_names", "co_varnames", "co_freevars", "co_cellvars", "co_argcount", "co_kwonlyargcount",
             "co_flags", "co_exceptiontable")
    if any(getattr(built, p) != getattr(source, p) for p in parts) or len(built.co_consts) != len(source.co_consts):
        return False
    return all(same_code(a, b) if isinstance(b, types.CodeType) and isinstance(a, types.CodeType)
               else type(a) is type(b) and a == b for a, b in zip(built.co_consts, source.co_consts))


def packed(program="ARC.exe"):
    """{module name: code} of everything inside an installed program, and arc.py itself."""
    from PyInstaller.archive.readers import CArchiveReader
    exe = CArchiveReader(str(APP / program))
    modules = exe.open_embedded_archive("PYZ.pyz")
    return {name: modules.extract(name) for name in modules.toc}, marshal.loads(exe.extract("arc"))


def needed_modules():
    """Every ARC module that arc.py imports, directly or through another one, also inside a function."""
    found, todo = set(), ["arc"]
    while todo:
        for node in ast.walk(ast.parse((ROOT / f"{todo.pop()}.py").read_bytes())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module] if isinstance(node, ast.ImportFrom) else []
            new = {n for n in names if n and (ROOT / f"{n}.py").is_file()} - found
            found |= new
            todo += new
    return found


@unittest.skipUnless(LIVE_ENABLED and INSTALLER, "needs Windows, ARC_LIVE_DESKTOP_TESTS=1 and ARC_INSTALLER")
class TestInstaller(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if APP.exists() or SHORTCUT.exists() or registered("HKEY_CURRENT_USER"):
            raise RuntimeError("ARC is already installed. This lane is only for a disposable machine.")
        assert install() == 0, "the installer failed"
        cls.addClassCleanup(lambda: APP.exists() and uninstall())

    def test_installed_for_this_user_only(self):
        names = {p.name for p in APP.iterdir()} - {"LICENSE.txt", "THIRD-PARTY-LICENSES.txt"}
        self.assertEqual(names, {"ARC.exe", "ARC-Window.exe", "_internal", "unins000.exe", "unins000.dat"})
        self.assertIn("ARC", registered("HKEY_CURRENT_USER"))
        self.assertIsNone(registered("HKEY_LOCAL_MACHINE"))

    def test_every_packed_library_has_its_licence(self):
        """third_party_notices.py also stops the build, but it sees only what PyInstaller lists."""
        files = [p.name for p in APP.rglob("*") if p.is_file()]
        self.assertGreater(len([n for n in files if third_party_notices.LIBRARY.search(n)]), 20)
        self.assertEqual(third_party_notices.unknown_libraries(files), ["ARC-Window.exe", "ARC.exe", "unins000.exe"])
        text = (APP / "THIRD-PARTY-LICENSES.txt").read_text(encoding="utf-8")
        for name in (*third_party_notices.IN_PYTHONS_LICENCE.values(), "Expat maintainers", "Stefan Krah", "Mark Adler",
                     "Makoto Matsumoto and Takuji Nishimura", "HACL* Contributors"):
            self.assertIn(name, text)

    def shortcut(self, path):
        """(program, keys, folder, arguments) of a Start menu shortcut."""
        read = (f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{path}'); "
                "$s.TargetPath; $s.Hotkey; $s.WorkingDirectory; '[' + $s.Arguments + ']'")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", read], capture_output=True, text=True,
                             check=True, timeout=60).stdout.split("\n")
        return [line.strip() for line in out[:4]]

    def test_start_menu_shortcuts(self):
        target, keys, folder, arguments = self.shortcut(WINDOW_SHORTCUT)
        self.assertEqual((target.lower(), keys, arguments), (str(APP / "ARC-Window.exe").lower(), "", "[]"))
        target, keys, folder, arguments = self.shortcut(SHORTCUT)
        self.assertEqual(target.lower(), str(APP / "ARC.exe").lower())
        self.assertEqual({k.lower() for k in keys.split("+")}, {"ctrl", "alt", "k"})
        self.assertEqual(folder.lower(), str(Path.home()).lower())
        self.assertEqual(arguments, "[]", "the shortcut must not turn on --live")

    def test_the_program_is_this_checkout(self):
        """Every ARC module inside the program is the source file here, with the permission prompt among them."""
        for program in ("ARC-Window.exe", "ARC.exe"):
            with self.subTest(program=program):
                self.check_program(program)

    def check_program(self, program):
        modules, main = packed(program)
        self.assertTrue(same_code(main, compile((ROOT / "arc.py").read_bytes(), "arc.py", "exec", dont_inherit=True)))
        ours = {p.stem for p in ROOT.glob("*.py")} & set(modules)
        self.assertIn("permission", needed_modules())
        self.assertEqual(needed_modules() - ours, set(), "ARC modules missing from the program")
        for name in sorted(ours):
            with self.subTest(module=name):
                source = compile((ROOT / f"{name}.py").read_bytes(), name, "exec", dont_inherit=True)
                self.assertTrue(same_code(modules[name], source), f"{name} differs from {name}.py")
        self.assertEqual([n for n in ours if n.startswith(("test_", "gate5", "verify_"))], [])

    def test_nothing_unwanted_is_packed(self):
        modules, _main = packed()
        unwanted = {"pyautogui", "win32gui", "win32api", "PIL", "mouseinfo", "fuzzywuzzy",
                    "Levenshtein", "numpy", "cv2", "pytest", "PyInstaller"}
        self.assertEqual({name.split(".")[0] for name in modules} & unwanted, set())

    def test_no_api_key_is_packed(self):
        marker = os.environ["ARC_KEY_MARKER"].encode()
        modules, main = packed()
        # The setup file and the modules in ARC.exe are compressed, so search what comes out of them instead.
        inside = {name: marshal.dumps(code) for name, code in modules.items() if code is not None}
        inside["arc"] = marshal.dumps(main)
        inside.update({str(p): p.read_bytes() for p in APP.rglob("*") if p.is_file()})
        for name, data in inside.items():
            self.assertNotIn(marker, data, name)
            self.assertIsNone(re.search(rb"AIza[0-9A-Za-z_\-]{35}", data), name)
        self.assertEqual([p for p in APP.rglob("*") if p.suffix == ".env"], [])

    def test_same_answers_as_arc_py(self):
        before = _notepad_pids()
        for args in (["help"], ["folders"], ["sites"], ["windows"], ["history"], ["routines"],
                     ["open", "notepad"], ["--trace", "delete", "x.txt"],
                     ["--live", "--trace", "please", "get", "my", "stuff", "ready"]):
            with self.subTest(args=args):
                built = run([str(APP / "ARC.exe")], *args)
                self.assertEqual(built, run([sys.executable, str(ROOT / "arc.py")], *args))
        self.assertEqual(_notepad_pids(), before, "without a terminal there is nobody to approve, so nothing may open")

    def test_the_api_key_comes_from_the_users_own_settings(self):
        """No key, then a made-up key: Google's refusal shows that the key was read and that HTTPS works."""
        goal = ["--live", "please", "get", "my", "stuff", "ready"]
        self.assertIn("GEMINI_API_KEY environment variable is missing", run([str(APP / "ARC.exe")], *goal)[1])
        self.assertRegex(run([str(APP / "ARC.exe")], *goal, GEMINI_API_KEY="not-a-real-key")[1], r"HTTP (error|status) 40\d")

    def test_asks_before_a_change_and_opens_an_exact_app_without_asking(self):
        """The permission rules of permission.py hold in the installed program."""
        folder = Path.home() / "Documents" / "ARC installer test"
        self.assertFalse(folder.exists())
        self.addCleanup(lambda: folder.exists() and folder.rmdir())
        goal = "Create a folder called ARC installer test in Documents"
        with ArcTerminal(program=str(APP / "ARC.exe")) as arc:
            arc.start()
            refused = arc.command(goal, answer="n")
            self.assertEqual(len(refused.plans), 1)
            self.assertIn("you did not approve the plan", refused.report)
            self.assertFalse(folder.exists())
            self.assertEqual(len(arc.command(goal, answer="y").plans), 1)
            self.assertTrue(folder.is_dir())

            # The history is a SQLite file, so this also shows that SQLite works in the installed program.
            self.assertIn("The history is on.", arc.command("history on").report)
            before = _notepad_pids()
            self.addCleanup(lambda: [subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
                                     for pid in _notepad_pids() - before])
            opened = arc.command("open notepad", answer="n")
            self.assertEqual(opened.plans, [])
            self.assertIn('Open app: "notepad"', opened.report)
            self.assertTrue(_wait_until(lambda: _notepad_pids() - before, 15))
            self.assertIn("open notepad: done", arc.command("history").report)
            self.assertIn("The history is off.", arc.command("history off").report)

    def test_an_open_arc_is_never_replaced_or_removed(self):
        with ArcTerminal(program=str(APP / "ARC.exe")) as arc:
            arc.start()
            self.assertNotEqual(install(), 0)
            self.assertNotEqual(uninstall(), 0)
            self.assertTrue((APP / "ARC.exe").is_file())
            self.assertTrue(registered("HKEY_CURRENT_USER"))
            self.assertIn("Approved folders:", arc.command("folders").report)

    def test_an_open_window_is_never_replaced_or_removed(self):
        arc = subprocess.Popen([str(APP / "ARC-Window.exe")], env=installed_program_env(), cwd=Path.home())
        self.addCleanup(arc.wait, 10)
        self.addCleanup(arc.kill)
        self.assertNotEqual(install(), 0)
        self.assertNotEqual(uninstall(), 0)
        self.assertIsNone(arc.poll())
        self.assertTrue((APP / "ARC-Window.exe").is_file())

    def test_installing_again_leaves_no_old_module(self):
        old = APP / "_internal" / "old_module.pyd"
        old.write_bytes(b"old")
        self.assertEqual(install(), 0)
        self.assertFalse(old.exists())
        self.assertEqual(run([str(APP / "ARC.exe")], "help")[0], 0)

    def test_uninstall_removes_the_program_and_keeps_the_settings(self):
        SETTINGS.mkdir(exist_ok=True)
        kept = SETTINGS / "installer_test.json"
        kept.write_text("{}")
        self.addCleanup(kept.unlink)
        self.addCleanup(lambda: self.assertEqual(install(), 0))  # the other tests need it
        self.assertEqual(uninstall(), 0)
        self.assertTrue(_wait_until(lambda: not APP.exists(), 30), "the program folder is still there")
        self.assertFalse(SHORTCUT.exists() or WINDOW_SHORTCUT.exists())
        self.assertIsNone(registered("HKEY_CURRENT_USER"))
        self.assertTrue(kept.exists())

    def test_programs_opened_by_the_build_do_not_get_its_folders(self):
        """
        Builds a small program with ARC.spec's own settings. It opens a Tk window as ARC does, and starts a Python that
        prints the DLL folder and the Tk folders it inherited. Before the window and after it, because the terminal
        ARC.exe never opens one.
        """
        child = ("import ctypes, os; b = ctypes.create_unicode_buffer(999); "
                 "ctypes.windll.kernel32.GetDllDirectoryW(999, b); "
                 "print('dll folder [' + b.value + ']', [n for n in ('TCL_LIBRARY', 'TK_LIBRARY') if n in os.environ])")
        probe = ("import subprocess, arc_window\n"
                 f"look = [{sys.executable!r}, '-c', {child!r}]\n"
                 "subprocess.run(look)\n"
                 "root = arc_window.start_tk()\n"
                 "print('tk', root.tk.eval('set tk_library').endswith('_tk_data'), flush=True)\n"
                 "subprocess.run(look)\n")
        spec = (ROOT / "ARC.spec").read_text()
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "probe.py"
            script.write_text(probe)
            changed = spec.replace("'arc.py'", repr(str(script))).replace("name='ARC'", "name='probe'")
            changed = changed.replace("program('ARC',", "program('probe',")
            changed = changed.replace("pathex=[]", f"pathex=[{str(ROOT)!r}]")
            for old in (repr(str(script)), "name='probe'", "program('probe',", str(ROOT).replace("\\", "\\\\")):
                self.assertIn(old, changed)
            changed = changed.replace("'installer/", repr(str(ROOT / "installer"))[:-1] + "/")
            (Path(tmp) / "probe.spec").write_text(changed)
            subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--log-level=WARN", "probe.spec"],
                           cwd=tmp, check=True, timeout=300)
            run = partial(subprocess.run, [str(Path(tmp) / "dist/probe/probe.exe")], capture_output=True, text=True,
                          timeout=60)
            out = run()
            # The user's own setting for other Tk programs: the window ignores it, and those programs still get it.
            theirs = run(env=dict(os.environ, TCL_LIBRARY=tmp))
        self.assertEqual(out.stdout.splitlines(), ["dll folder [] []", "tk True", "dll folder [] []"], out.stderr)
        self.assertEqual(theirs.stdout.splitlines(), ["dll folder [] ['TCL_LIBRARY']", "tk True",
                                                      "dll folder [] ['TCL_LIBRARY']"], theirs.stderr)


if __name__ == "__main__":
    unittest.main()
