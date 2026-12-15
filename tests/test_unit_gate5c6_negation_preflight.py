"""
ARC Gate 5C.6 — Indirect Negation Preflight Hardening Unit Tests
100% Offline, Deterministic, Zero-Network Tests.

Verifies:
1. Indirect negation structures are intercepted upfront in static preflight.
2. Zero reasoner/Gemini dispatch, zero proposals, zero plans, zero action executions, zero context mutations.
3. Required test inputs:
   - I don't want you to open Calculator
   - I do not want you to open Calculator
   - I never want you to launch Chrome
   - I don't want Notepad opened
   - I don't want Calculator running
   - I would rather you not open Chrome
   - I don't want you to close Chrome
   - I do not want you to stop Notepad
4. Punctuation, capitalization, and formatting variations.
5. Affirmative non-overmatching guarantees (e.g. 'I want to open Calculator', 'Open Calculator').
6. Multi-action chain preflight halting when containing indirect negation.
"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from models import Context, ExecutionStatus, FailureCategory
from intent_parser import IntentParser
from app_resolver import AppResolver
from arc_engine import ArcEngine


def _attach_hermetic_apps(testcase: unittest.TestCase, engine: ArcEngine) -> ArcEngine:
    tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_5c6_")
    testcase.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
    for name in ("notepad.exe", "calc.exe", "chrome.exe"):
        with open(os.path.join(tmp_dir, name), "wb") as f:
            f.write(b"MZ")
    resolver = AppResolver(
        trusted_roots=(tmp_dir,),
        app_index={
            "notepad": os.path.join(tmp_dir, "notepad.exe"),
            "calc": os.path.join(tmp_dir, "calc.exe"),
            "calculator": os.path.join(tmp_dir, "calc.exe"),
            "chrome": os.path.join(tmp_dir, "chrome.exe"),
        },
        start_menu_roots=[],
        install_roots=[],
        path_dirs=[],
        uwp_index={},
        enable_execution_alias=False,
    )
    engine.app_resolver = resolver
    engine.planner.app_resolver = resolver
    return engine


class BaseNegationPreflightTestCase(unittest.TestCase):
    """Base setup with sanitized environment and mocked execution boundaries."""

    def setUp(self):
        self.clean_env = dict(os.environ)
        self.clean_env.pop("ANTIGRAVITY_AGENT", None)
        self.env_patcher = patch.dict(os.environ, self.clean_env, clear=True)
        self.env_patcher.start()

        self.mock_app_exec = MagicMock(return_value=(True, "launched"))
        self.mock_close = MagicMock(return_value=(True, "closed"))
        self.mock_verify = MagicMock()
        self.mock_verify.return_value.verified = True
        self.mock_verify.return_value.status = ExecutionStatus.SUCCESS

        self.exec_patcher = patch("executor.Executor.execute_app", self.mock_app_exec)
        self.close_patcher = patch("app_closer.AppCloser.close_app", self.mock_close)
        self.verify_patcher = patch("verifier.Verifier.verify", self.mock_verify)
        self.observe_patcher = patch("observer.Observer.observe_state", MagicMock())

        self.exec_patcher.start()
        self.close_patcher.start()
        self.verify_patcher.start()
        self.observe_patcher.start()

    def tearDown(self):
        self.observe_patcher.stop()
        self.verify_patcher.stop()
        self.close_patcher.stop()
        self.exec_patcher.stop()
        self.env_patcher.stop()


class TestIndirectNegationPreflightHardening(BaseNegationPreflightTestCase):
    """Verifies that indirect negation structures fail closed before reasoner dispatch."""

    def _assert_negation_fail_closed(self, command: str):
        engine = _attach_hermetic_apps(self, ArcEngine())
        engine.state = ArcEngine.STATE_ACTIVE
        engine.controller_mode = False

        initial_ctx = engine.context_store.get_context()
        initial_active = initial_ctx.active_app

        mock_propose = MagicMock()
        mock_plan = MagicMock()
        mock_exec_plan = MagicMock()

        engine.reasoner.propose = mock_propose
        engine.planner.create_plan = mock_plan
        engine.execution_engine.execute_plan = mock_exec_plan

        res_obj = engine.process_command_to_result(command)
        res_str = engine.process_command(command)

        post_ctx = engine.context_store.get_context()
        post_active = post_ctx.active_app

        # Invariant 1: Command is rejected / fails closed
        self.assertEqual(res_obj.status, ExecutionStatus.FAILED, f"Command '{command}' did not fail closed")
        self.assertIn("negated", res_obj.message.lower(), f"Unexpected failure message for '{command}': {res_obj.message}")

        # Invariant 2: Reasoner call count is zero
        self.assertEqual(mock_propose.call_count, 0, f"Reasoner was invoked for negated command '{command}'")

        # Invariant 3: Plan creation count is zero
        self.assertEqual(mock_plan.call_count, 0, f"Plan was created for negated command '{command}'")

        # Invariant 4: Action execution count is zero
        self.assertEqual(mock_exec_plan.call_count, 0, f"Plan execution was invoked for '{command}'")
        self.assertEqual(self.mock_app_exec.call_count, 0, f"App launch was executed for '{command}'")
        self.assertEqual(self.mock_close.call_count, 0, f"App close was executed for '{command}'")

        # Invariant 5: Context is unchanged
        self.assertEqual(initial_active, post_active, f"Context was mutated for '{command}'")

    def test_01_i_dont_want_you_to_open_calculator(self):
        self._assert_negation_fail_closed("I don't want you to open Calculator")

    def test_02_i_do_not_want_you_to_open_calculator(self):
        self._assert_negation_fail_closed("I do not want you to open Calculator")

    def test_03_i_never_want_you_to_launch_chrome(self):
        self._assert_negation_fail_closed("I never want you to launch Chrome")

    def test_04_i_dont_want_notepad_opened(self):
        self._assert_negation_fail_closed("I don't want Notepad opened")

    def test_05_i_dont_want_calculator_running(self):
        self._assert_negation_fail_closed("I don't want Calculator running")

    def test_06_i_would_rather_you_not_open_chrome(self):
        self._assert_negation_fail_closed("I would rather you not open Chrome")

    def test_07_i_dont_want_you_to_close_chrome(self):
        self._assert_negation_fail_closed("I don't want you to close Chrome")

    def test_08_i_do_not_want_you_to_stop_notepad(self):
        self._assert_negation_fail_closed("I do not want you to stop Notepad")

    def test_09_punctuation_and_casing_variations(self):
        variations = [
            "i don't want you to open calculator!",
            "I DO NOT WANT YOU TO OPEN CALCULATOR.",
            "  Please, I don't want Notepad opened...  ",
            "I would rather you not open Chrome???",
            "i never want you to launch chrome;",
            "I don't want Calculator running!!",
            "I prefer you not open Chrome",
            "I would rather not open Notepad"
        ]
        for v in variations:
            self._assert_negation_fail_closed(v)


class TestAffirmativeCommandsNonOvermatching(BaseNegationPreflightTestCase):
    """Verifies that indirect negation rules do NOT overmatch valid affirmative commands."""

    def setUp(self):
        super().setUp()
        self.engine = _attach_hermetic_apps(self, ArcEngine())
        self.state = ArcEngine.STATE_ACTIVE
        self.engine.controller_mode = False

    def test_10_affirmative_open_commands_not_blocked(self):
        affirmative_cmds = [
            "Open Calculator",
            "Start Notepad",
            "Launch Chrome",
            "Please open Chrome",
            "I want to open Calculator",
            "I would rather open Chrome",
            "I prefer to open Notepad"
        ]
        for cmd in affirmative_cmds:
            res = self.engine.process_command_to_result(cmd)
            self.assertNotEqual(
                res.message,
                "Negated commands are not supported. ARC will not perform negated actions.",
                f"Affirmative command '{cmd}' was falsely classified as negated"
            )

    def test_11_affirmative_close_commands_not_blocked(self):
        affirmative_close = [
            "Close Chrome",
            "Stop Notepad",
            "Terminate Calculator",
            "Kill Chrome"
        ]
        for cmd in affirmative_close:
            res = self.engine.process_command_to_result(cmd)
            self.assertNotEqual(
                res.message,
                "Negated commands are not supported. ARC will not perform negated actions.",
                f"Affirmative close command '{cmd}' was falsely classified as negated"
            )


class TestIndirectNegationChainSafety(BaseNegationPreflightTestCase):
    """Verifies that chains containing indirect negation halt completely in preflight."""

    def test_12_chain_with_indirect_negation_halts_preflight(self):
        chains = [
            "Open Notepad, then I don't want you to open Calculator",
            "I don't want you to open Calculator, then open Notepad",
            "Open Chrome, then I would rather you not close it",
            "Open Notepad, then I don't want Calculator running"
        ]
        for chain in chains:
            engine = _attach_hermetic_apps(self, ArcEngine())
            engine.state = ArcEngine.STATE_ACTIVE
            engine.controller_mode = False

            initial_ctx = engine.context_store.get_context()
            initial_active = initial_ctx.active_app

            mock_propose = MagicMock()
            engine.reasoner.propose = mock_propose

            res_str = engine.process_command(chain)
            res_obj = engine.process_command_to_result(chain)

            # Invariant: Step 1 never executed
            self.assertEqual(self.mock_app_exec.call_count, 0, f"App launch occurred during negated chain '{chain}'")
            self.assertEqual(self.mock_close.call_count, 0, f"App close occurred during negated chain '{chain}'")
            self.assertEqual(mock_propose.call_count, 0, f"Reasoner called during negated chain '{chain}'")
            self.assertEqual(initial_active, engine.context_store.get_context().active_app)


if __name__ == "__main__":
    unittest.main()
