"""
Unit tests for ARC CLI interface (arc.py).
Verifies:
1. Entry point imports and startup.
2. Single-command argument execution routes to ArcEngine.process_command().
3. Interactive loop exit and EOF handling.
4. Empty/whitespace input handling.
5. Error handling without crashing.
6. Safety boundary preservation (CLI never bypasses validation or reasoning).
"""

import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
from io import StringIO

import arc
from arc_engine import ArcEngine
from models import ExecutionStatus, FailureCategory


class TestArcCLI(unittest.TestCase):
    """Unit tests for ARC CLI interface (arc.py)"""

    @patch("arc_engine.ArcEngine.process_command")
    def test_cli_argument_mode_routes_to_engine(self, mock_process):
        """CLI arguments route directly to ArcEngine.process_command()"""
        mock_process.return_value = "Command output"
        test_args = ["arc.py", "open", "notepad"]
        
        with patch.object(sys, "argv", test_args):
            with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
                arc.main()
                mock_process.assert_called_once_with("open notepad")
                self.assertIn("Command output", mock_stdout.getvalue())

    @patch("arc_engine.ArcEngine.process_command")
    def test_cli_argument_mode_empty_input_handled(self, mock_process):
        """CLI with empty/whitespace argument exits cleanly without executing engine"""
        test_args = ["arc.py", "   "]
        
        with patch.object(sys, "argv", test_args):
            with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
                arc.main()
                mock_process.assert_not_called()
                self.assertEqual(mock_stdout.getvalue().strip(), "")

    @patch("arc_engine.ArcEngine.process_command")
    def test_cli_argument_mode_exception_handled_safely(self, mock_process):
        """Exceptions in engine.process_command() are caught and reported without crashing"""
        mock_process.side_effect = RuntimeError("Engine failure")
        test_args = ["arc.py", "failing_command"]
        
        with patch.object(sys, "argv", test_args):
            with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
                arc.main()
                self.assertIn("Error: Engine failure", mock_stdout.getvalue())

    @patch("arc_engine.ArcEngine.process_command")
    def test_version_is_shown_and_is_the_installers(self, mock_process):
        for typed in ("version", "--version", "Version"):
            with patch.object(sys, "argv", ["arc.py", typed]), patch("sys.stdout", new_callable=StringIO) as mock_stdout:
                arc.main()
            self.assertEqual(mock_stdout.getvalue().strip(), f"ARC {arc.VERSION}")
        mock_process.assert_not_called()
        script = Path(arc.__file__).with_name("installer") / "ARC.iss"
        self.assertEqual(re.findall('#define AppVersion "(.*)"', script.read_text(encoding="utf-8")), [arc.VERSION])

    def test_cli_interactive_exit_commands(self):
        """Interactive loop terminates cleanly on exit commands"""
        for exit_cmd in ["exit", "quit", "close"]:
            with self.subTest(exit_cmd=exit_cmd):
                test_args = ["arc.py"]
                with patch.object(sys, "argv", test_args):
                    with patch("builtins.input", side_effect=[exit_cmd]):
                        with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
                            arc.main()
                            self.assertIn("ARC is ready", mock_stdout.getvalue())

    def test_cli_interactive_eof_handled_cleanly(self):
        """Interactive loop terminates cleanly on EOFError (e.g. piped empty stdin)"""
        test_args = ["arc.py"]
        with patch.object(sys, "argv", test_args):
            with patch("builtins.input", side_effect=EOFError):
                with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
                    arc.main()
                    self.assertIn("Exiting ARC...", mock_stdout.getvalue())

    def test_cli_interactive_keyboard_interrupt_handled_cleanly(self):
        """Interactive loop terminates cleanly on KeyboardInterrupt"""
        test_args = ["arc.py"]
        with patch.object(sys, "argv", test_args):
            with patch("builtins.input", side_effect=KeyboardInterrupt):
                with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
                    arc.main()
                    self.assertIn("Exiting ARC...", mock_stdout.getvalue())

    def test_cli_preserves_engine_safety_boundaries(self):
        """
        CLI argument execution preserves all validation and target integrity checks:
        E.g., forbidden schemes and blocked executable extensions are rejected.
        """
        # Forbidden URL scheme check
        test_args = ["arc.py", "open", "javascript:alert(1)", "in", "chrome"]
        with patch.object(sys, "argv", test_args):
            with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
                arc.main()
                output = mock_stdout.getvalue()
                self.assertIn("Invalid URL scheme", output)

        # Forbidden executable extension check
        test_args_exe = ["arc.py", "open", "C:\\Windows\\notepad.exe"]
        with patch.object(sys, "argv", test_args_exe):
            with patch("sys.stdout", new_callable=StringIO) as mock_stdout_exe:
                arc.main()
                output_exe = mock_stdout_exe.getvalue()
                self.assertIn("not supported for security reasons", output_exe)


if __name__ == "__main__":
    unittest.main()
