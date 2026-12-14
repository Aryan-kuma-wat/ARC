"""
ARC Milestone 2B.5 - Gate 1 (NBI-1) Unit & Regression Test Suite
Covers:
1. G1.2 - Process mapping for 'code' in AppCloser
2. G1.3 - Wrapper/launcher resolution in AppLaunchAction (e.g. bin\\code, bin/code.cmd)
3. G1.4 - Non-executing verification that 'open code' and all VS Code aliases produce ExpectedState(process_name='Code.exe')
4. Target isolation - Ensures unknown launchers/apps do not fabricate false process names
"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from models import ExpectedState, Intent
from app_closer import AppCloser
from app_resolver import AppResolver
from actions import AppLaunchAction
from planner import Planner
from arc_engine import ArcEngine


class TestMilestone2B5Nbi1Remediation(unittest.TestCase):
    """NBI-1 remediation and wrapper path normalization tests"""

    def setUp(self):
        self.closer = AppCloser()
        tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_nbi1_")
        self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        for name in ("Code.exe", "notepad.exe"):
            with open(os.path.join(tmp_dir, name), "wb") as f:
                f.write(b"MZ")
        self.resolver = AppResolver(
            trusted_roots=(tmp_dir,),
            app_index={
                "visual studio code": os.path.join(tmp_dir, "Code.exe"),
                "notepad": os.path.join(tmp_dir, "notepad.exe"),
            },
            start_menu_roots=[],
            install_roots=[],
            path_dirs=[],
            uwp_index={},
            enable_execution_alias=False,
        )

    def test_01_app_closer_canonical_mappings(self):
        """
        Verify AppCloser maps 'code' and all canonical VS Code aliases to 'Code.exe'.
        """
        self.assertEqual(self.closer.resolve_app_name_to_process("code"), "Code.exe")
        self.assertEqual(self.closer.resolve_app_name_to_process("CODE"), "Code.exe")
        self.assertEqual(self.closer.resolve_app_name_to_process("vscode"), "Code.exe")
        self.assertEqual(self.closer.resolve_app_name_to_process("vs code"), "Code.exe")
        self.assertEqual(self.closer.resolve_app_name_to_process("visual studio code"), "Code.exe")

    def test_02_extensionless_wrapper_resolution(self):
        """
        Verify AppLaunchAction.get_expected_state() correctly derives 'Code.exe'
        from extensionless wrapper scripts (e.g., bin\\code, bin/code).
        """
        # Windows-style path with extensionless wrapper
        action_win = AppLaunchAction("code", app_resolver=self.resolver)
        action_win.resolved_path = r"C:\Users\user\AppData\Local\Programs\Microsoft VS Code\bin\code"
        exp_win = action_win.get_expected_state()
        self.assertEqual(exp_win.process_name, "Code.exe")
        self.assertTrue(exp_win.expect_process_running)

        # Forward-slash relative path
        action_rel = AppLaunchAction("code", app_resolver=self.resolver)
        action_rel.resolved_path = "bin/code"
        exp_rel = action_rel.get_expected_state()
        self.assertEqual(exp_rel.process_name, "Code.exe")
        self.assertTrue(exp_rel.expect_process_running)

        # Script wrapper with .cmd extension
        action_cmd = AppLaunchAction("visual studio code", app_resolver=self.resolver)
        action_cmd.resolved_path = r"C:\Programs\VSCode\bin\code.cmd"
        exp_cmd = action_cmd.get_expected_state()
        self.assertEqual(exp_cmd.process_name, "Code.exe")
        self.assertTrue(exp_cmd.expect_process_running)

    def test_03_fallback_expected_state_without_resolved_path(self):
        """
        Verify get_expected_state() falls back to canonical app alias mapping
        when resolved_path is not yet populated or resolution returns None.
        """
        action = AppLaunchAction("code", app_resolver=self.resolver)
        with patch.object(action.app_resolver, "resolve", return_value=None):
            exp = action.get_expected_state()
            self.assertEqual(exp.process_name, "Code.exe")
            self.assertTrue(exp.expect_process_running)

    def test_04_planner_expected_state_for_open_code(self):
        """
        Verify Planner generates an AppLaunchAction with ExpectedState(process_name='Code.exe')
        for the 'open code' intent without launching any real process.
        """
        planner = Planner(app_resolver=self.resolver)
        intent = Intent(goal="OPEN_APP", entities={"target_app": "code"})
        
        with patch.object(self.resolver, "resolve", return_value=r"C:\Local\Programs\Microsoft VS Code\bin\code"):
            plan = planner.create_plan(intent)
            self.assertIsNotNone(plan)
            self.assertEqual(len(plan.actions), 1)
            action = plan.actions[0]
            self.assertIsInstance(action, AppLaunchAction)
            exp_state = action.get_expected_state()
            self.assertEqual(exp_state.process_name, "Code.exe")
            self.assertTrue(exp_state.expect_process_running)

    def test_05_unknown_wrapper_does_not_fabricate_process_name(self):
        """
        Verify that unknown scripts or extensionless tools do NOT fabricate
        a false process name.
        """
        action = AppLaunchAction("custom_tool_9876", app_resolver=self.resolver)
        action.resolved_path = r"C:\tools\bin\custom_tool_9876"
        exp = action.get_expected_state()
        self.assertIsNone(exp.process_name)
        self.assertFalse(exp.expect_process_running)

    def test_06_visual_studio_negative_match_preserved(self):
        """
        Verify that 'visual studio' (IDE) does not accidentally map to 'Code.exe'
        or trigger VS Code resolution.
        """
        # AppCloser should not map 'visual studio' to 'Code.exe'
        self.assertIsNone(self.closer.resolve_app_name_to_process("visual studio"))
        
        # AppResolver canonical aliases must not map 'visual studio' to 'visual studio code'
        self.assertNotIn("visual studio", self.resolver.CANONICAL_APP_ALIASES)


if __name__ == "__main__":
    unittest.main()
