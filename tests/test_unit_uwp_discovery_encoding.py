"""
Gate 1/2 Reliability Remediation Tests: UWP Application Discovery Encoding

Offline / mocked subprocess & controlled pipe-decoding tests (zero live desktop mutation).
Covers:
1. ASCII application names and subprocess call options (PowerShell UTF-8 setup + Python encoding="utf-8", errors="replace", timeout=10).
2. Non-ASCII Unicode application names (valid UTF-8 preservation including BOM stripping).
3. Previously failing byte 0xe6 / malformed byte sequence exercised through REAL subprocess._readerthread pipe decoding AND bytes mocks, with zero unhandled thread warnings.
4. Empty PowerShell output (returncode=0).
5. PowerShell command failure (non-zero returncode -> fallback).
6. TimeoutExpired -> fallback.
7. Missing PowerShell executable (FileNotFoundError -> fallback).
8. Subprocess / OSError fallback behavior vs non-swallowing of unrelated bugs.
9. Integration through AppResolver._get_uwp_index() and _find_uwp_app().
"""

import os
import subprocess
import sys
import tempfile
import unittest
import warnings
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app_resolver import AppResolver
from executor import windows_program


class TestUwpDiscoveryEncoding(unittest.TestCase):
    """Verify UTF-8 encoding and safe decoding in AppResolver._discover_uwp_apps()."""

    def test_01_ascii_app_names_and_explicit_utf8_configuration(self):
        """1. ASCII names parse cleanly and subprocess/PowerShell configure explicit UTF-8 + timeout=10."""
        resolver = AppResolver()
        captured = {}

        def _fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return MagicMock(
                returncode=0,
                stdout="Calculator|Microsoft.WindowsCalculator_8wekyb3d8bbwe!App\r\nPhotos|Microsoft.Windows.Photos_8wekyb3d8bbwe!App\r\n",
            )

        with patch("app_resolver.subprocess.run", side_effect=_fake_run):
            uwp = resolver._discover_uwp_apps()

        self.assertEqual(uwp["calculator"], "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App")
        self.assertEqual(uwp["photos"], "Microsoft.Windows.Photos_8wekyb3d8bbwe!App")
        self.assertEqual(captured["cmd"][0], windows_program("powershell.exe"))
        self.assertIn("[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)", captured["cmd"][-1])
        self.assertIn("$OutputEncoding = [System.Text.UTF8Encoding]::new($false)", captured["cmd"][-1])
        self.assertTrue(captured["kwargs"].get("text"))
        self.assertEqual(captured["kwargs"].get("encoding"), "utf-8")
        self.assertEqual(captured["kwargs"].get("errors"), "replace")
        self.assertEqual(captured["kwargs"].get("timeout"), 10)

    def test_02_non_ascii_unicode_app_names_preserved(self):
        """2. Non-ASCII UTF-8 Unicode display names (and optional UTF-8 BOM) are preserved accurately."""
        resolver = AppResolver()
        unicode_stdout = (
            "\ufeff\u00b5Torrent|UWP.MicroTorrent\r\n"
            "Caf\u00e9 Notes|Company.CafeNotes!App\r\n"
            "\u65e5\u672c\u8a9e\u30a2\u30d7\u30ea|Vendor.JapaneseApp!App\r\n"
        )

        with patch("app_resolver.subprocess.run", return_value=MagicMock(returncode=0, stdout=unicode_stdout)):
            uwp = resolver._discover_uwp_apps()

        self.assertEqual(uwp["\u00b5torrent"], "UWP.MicroTorrent")
        self.assertEqual(uwp["caf\u00e9 notes"], "Company.CafeNotes!App")
        self.assertEqual(uwp["\u65e5\u672c\u8a9e\u30a2\u30d7\u30ea"], "Vendor.JapaneseApp!App")

    def test_03_malformed_0xe6_byte_in_real_subprocess_readerthread_emits_zero_warnings(self):
        """
        3. Exercise REAL subprocess._readerthread decoding with raw byte 0xe6 and valid UTF-8 lines:
        assert zero UnicodeDecodeError / PytestUnhandledThreadExceptionWarning and preserved valid entries.
        """
        resolver = AppResolver()
        real_subp_run = subprocess.run

        # Spawn real Python child writing raw 0xe6 byte alongside valid UTF-8 UWP output
        child_code = (
            "import sys; "
            "sys.stdout.buffer.write(b'\\xe6Torrent|C:\\\\Apps\\\\uTorrent.exe\\r\\n'); "
            "sys.stdout.buffer.write('\\u00b5TorrentUTF8|UWP.MicroUtf8\\r\\nCalculator|Calc.App\\r\\n'.encode('utf-8'))"
        )

        def _redirect_to_python_pipe(cmd, **kwargs):
            return real_subp_run([sys.executable, "-c", child_code], **kwargs)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with patch("app_resolver.subprocess.run", side_effect=_redirect_to_python_pipe):
                uwp = resolver._discover_uwp_apps()

        thread_warnings = [w for w in caught if "UnicodeDecodeError" in str(w.message) or "Thread" in type(w.message).__name__]
        self.assertEqual(thread_warnings, [])
        self.assertEqual(uwp.get("\u00b5torrentutf8"), "UWP.MicroUtf8")
        self.assertEqual(uwp.get("calculator"), "Calc.App")
        # Replacement character allows malformed line to decode without crashing valid sibling entries
        self.assertIn("\ufffdtorrent", uwp)

        # Also exercise bytes stdout path in case a custom mock returns raw bytes directly
        with patch("app_resolver.subprocess.run", return_value=MagicMock(returncode=0, stdout=b"\xe6Torrent|App1\nCalc|App2")):
            uwp_bytes = resolver._discover_uwp_apps()
        self.assertEqual(uwp_bytes.get("calc"), "App2")
        self.assertEqual(uwp_bytes.get("\ufffdtorrent"), "App1")

    def test_04_empty_powershell_output_returns_empty_dict_cleanly(self):
        """4. Empty stdout with returncode=0 returns empty mapping cleanly."""
        resolver = AppResolver()
        with patch("app_resolver.subprocess.run", return_value=MagicMock(returncode=0, stdout="   \r\n  ")):
            uwp = resolver._discover_uwp_apps()
        self.assertEqual(uwp, {})

    def test_05_powershell_nonzero_exit_falls_back(self):
        """5. PowerShell non-zero returncode triggers fallback UWP essentials."""
        resolver = AppResolver()
        with patch("app_resolver.subprocess.run", return_value=MagicMock(returncode=1, stdout="")):
            uwp = resolver._discover_uwp_apps()
        self.assertEqual(uwp, resolver._get_fallback_uwp_apps())

    def test_06_timeout_expired_falls_back(self):
        """6. subprocess.TimeoutExpired preserves timeout=10 and falls back cleanly."""
        resolver = AppResolver()
        with patch(
            "app_resolver.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="powershell", timeout=10),
        ):
            uwp = resolver._discover_uwp_apps()
        self.assertEqual(uwp, resolver._get_fallback_uwp_apps())

    def test_07_missing_powershell_executable_falls_back(self):
        """7. FileNotFoundError (powershell missing) triggers fallback UWP essentials."""
        resolver = AppResolver()
        with patch("app_resolver.subprocess.run", side_effect=FileNotFoundError("powershell not found")):
            uwp = resolver._discover_uwp_apps()
        self.assertEqual(uwp, resolver._get_fallback_uwp_apps())

    def test_08_os_error_falls_back_while_unexpected_bugs_are_not_swallowed(self):
        """8. OSError/SubprocessError fall back cleanly; unrelated non-subprocess errors propagate."""
        resolver = AppResolver()
        with patch("app_resolver.subprocess.run", side_effect=OSError("spawn failed")):
            uwp = resolver._discover_uwp_apps()
        self.assertEqual(uwp, resolver._get_fallback_uwp_apps())

        # Unrelated bug in mocked result object (missing returncode attribute) is not silently masked
        bad_result = object()
        with patch("app_resolver.subprocess.run", return_value=bad_result):
            with self.assertRaises(AttributeError):
                resolver._discover_uwp_apps()

    def test_09_resolver_lookup_uses_discovered_unicode_app_and_caches_index(self):
        """9. AppResolver._find_uwp_app and _get_uwp_index expose decoded Unicode app entries cleanly."""
        resolver = AppResolver()
        with patch(
            "app_resolver.subprocess.run",
            return_value=MagicMock(returncode=0, stdout="\u00b5Torrent|UWP.MicroTorrent\n"),
        ) as mock_run:
            res1 = resolver._find_uwp_app("\u00b5torrent")
            res2 = resolver._find_uwp_app("\u00b5torrent")

        self.assertEqual(res1, "uwp:UWP.MicroTorrent")
        self.assertEqual(res2, "uwp:UWP.MicroTorrent")
        mock_run.assert_called_once()

    def test_10_failed_uwp_discovery_resolves_notepad_to_system32_builtin(self):
        """10. M6.4 G1: When UWP discovery fails, 'notepad' resolves to trusted System32 builtin, never uwp:."""
        with tempfile.TemporaryDirectory() as tmp_windir:
            real_windir = os.path.realpath(tmp_windir)
            sys32 = os.path.join(real_windir, "System32")
            os.makedirs(sys32, exist_ok=True)
            sys32_notepad = os.path.join(sys32, "notepad.exe")
            with open(sys32_notepad, "wb") as f:
                f.write(b"MZ")

            resolver = AppResolver(
                trusted_roots=(real_windir,),
                app_index={},
                start_menu_roots=[],
                install_roots=[],
                path_dirs=[],
                enable_execution_alias=False,
            )
            self.assertNotIn("notepad", resolver._get_fallback_uwp_apps())

            with patch.dict(os.environ, {"WINDIR": real_windir, "SystemRoot": real_windir}):
                with patch("app_resolver.subprocess.run", return_value=MagicMock(returncode=1, stdout="")) as mock_run:
                    with patch("app_resolver.shutil.which", return_value=None):
                        resolved = resolver.resolve("notepad")

            mock_run.assert_called_once()
            self.assertIsNotNone(resolved)
            self.assertFalse(resolved.lower().startswith("uwp:"))
            self.assertEqual(os.path.normcase(resolved), os.path.normcase(sys32_notepad))


if __name__ == "__main__":
    unittest.main()
