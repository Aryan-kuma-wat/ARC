"""
ARC Gate 5D Milestone M5D.24 Unit & Security Regression Audit Tests
Test Isolation Integrity & Development Freeze Verification.

100% Mock / Offline Tests. ZERO Live Desktop Mutations.

COVERS:
- Part 1: Legacy Test Compatibility Adapter Isolation & Teardown Audit
  - Exact 11 historical pre-M5D.21 allowlist verification
  - M5D.21–M5D.24 suites strictly excluded from legacy adapter
  - Function-scoped fixture activation, exclusion, and guaranteed cleanup on exceptions
  - Explicit False permissions, WindowsApiResolver, and unknown actions remain denied
  - Zero production module dependency on tests/conftest.py
- Part 2: Development Freeze (ANTIGRAVITY_AGENT) Enforcement & Isolation Audit
  - ANTIGRAVITY_AGENT=1 activates freeze and blocks destructive close commands
  - Non-destructive actions retain behavior under freeze
  - Test setup does not mask or strip active ANTIGRAVITY_AGENT
  - Local isolation and per-test environment restoration (even on exceptions)
  - Freeze cannot be bypassed via ArcEngine, ExecutionEngine, controller_mode tampering, or native opt-ins
"""

import inspect
import os
import shutil
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

from _pytest.monkeypatch import MonkeyPatch

import action_registry
from app_resolver import AppResolver
import actions
import arc_engine
import execution_engine
import plan_validator
import planner
import window_resolver
import windows_resolver
from action_registry import ActionRegistry
from actions import (
    Action,
    AppCloseAction,
    WindowCloseAction,
    WindowFocusAction,
    WindowMaximizeAction,
    WindowMinimizeAction,
    WindowMoveAction,
    WindowResizeAction,
    WindowRestoreAction,
)
from app_closer import AppCloser
from arc_engine import ArcEngine
from execution_engine import ExecutionEngine
from executor import Executor
from models import (
    ExecutionStatus,
    ExpectedState,
    FailureCategory,
    Intent,
    Plan,
    ProposalStatus,
    ReasoningProposal,
    RiskLevel,
    VerificationResult,
    WindowDisplayState,
    WindowInfo,
)
from observer import Observer
from reasoner import BaseReasoner
from tests.conftest import (
    LEGACY_PRE_M5D21_TEST_FILES,
    legacy_mock_authorize,
    legacy_mock_test_adapter,
    restore_antigravity_agent_env,
)
from verifier import Verifier
from window_resolver import MockWindowResolver
from windows_resolver import WindowsApiResolver
from tests.hermetic_support import use_executor_trusting


class BaseGate5D24Fixture(unittest.TestCase):
    """Shared deterministic mock fixtures for M5D.24 audit."""

    def setUp(self):
        self.registry = ActionRegistry()
        self.mock_resolver = MockWindowResolver()
        self.default_window = WindowInfo(
            hwnd=1001,
            pid=2001,
            title="Notepad",
            class_name="Notepad",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
            x=100,
            y=100,
            width=800,
            height=600,
        )
        self.mock_resolver.add_window(self.default_window)

    def _create_all_seven_window_actions(self, resolver):
        return [
            WindowFocusAction("Notepad", window_resolver=resolver),
            WindowMinimizeAction("Notepad", window_resolver=resolver),
            WindowMaximizeAction("Notepad", window_resolver=resolver),
            WindowRestoreAction("Notepad", window_resolver=resolver),
            WindowCloseAction("Notepad", window_resolver=resolver),
            WindowMoveAction("Notepad", x=250, y=250, window_resolver=resolver),
            WindowResizeAction("Notepad", width=900, height=700, window_resolver=resolver),
        ]

    def _create_native_spy_resolver(self, **kwargs) -> WindowsApiResolver:
        mock_user32 = MagicMock()
        mock_user32.IsWindow.return_value = 1
        mock_user32.IsWindowVisible.return_value = 1
        mock_user32.IsIconic.return_value = 0
        mock_user32.IsZoomed.return_value = 0
        mock_user32.IsHungAppWindow.return_value = 0
        mock_user32.GetWindowThreadProcessId.return_value = 2001
        mock_user32.GetWindowTextLengthW.return_value = 16
        mock_user32.GetWindowTextW.side_effect = lambda h, b, l: setattr(b, "value", "Notepad") or 7
        mock_user32.GetClassNameW.side_effect = lambda h, b, l: setattr(b, "value", "Notepad") or 7
        mock_user32.EnumWindows.side_effect = lambda cb, lp: cb(1001, 0) or True
        mock_user32.GetForegroundWindow.return_value = 1001
        mock_user32.SetForegroundWindow.return_value = 1
        mock_user32.ShowWindow.return_value = 1
        mock_user32.PostMessageW.return_value = 1
        mock_user32.SetWindowPos.return_value = 1
        mock_kernel32 = MagicMock()
        mock_kernel32.OpenProcess.side_effect = lambda _acc, _inh, pid: 100 if pid == 2001 else 0

        def _fake_query_img(handle, _flags, buf, _plen):
            if handle == 100 and buf is not None:
                buf.value = r"C:\Windows\System32\notepad.exe"
                return 1
            return 0

        mock_kernel32.QueryFullProcessImageNameW.side_effect = _fake_query_img
        mock_kernel32.CloseHandle.return_value = 1
        resolver = WindowsApiResolver(user32=mock_user32, kernel32=mock_kernel32, **kwargs)
        resolver._spy_user32 = mock_user32
        return resolver


# ==============================================================================
# Part 1 — Legacy Test Adapter Isolation & Authorization Fixture Audit
# ==============================================================================
class TestLegacyAdapterIsolationAudit(BaseGate5D24Fixture):
    """Verify legacy_mock_test_adapter scoping, exclusion, exception cleanup, and zero leakage."""

    def test_legacy_allowlist_covers_exact_eleven_historical_files_and_excludes_security_suites(self):
        expected_legacy = {
            "test_unit_gate5d3_window_actions.py",
            "test_unit_gate5d4_window_observation.py",
            "test_unit_gate5d6_lr_bounded_verification.py",
            "test_unit_gate5d6_real_focus.py",
            "test_unit_gate5d7_real_minimize.py",
            "test_unit_gate5d8_real_restore.py",
            "test_unit_gate5d9_real_maximize.py",
            "test_unit_gate5d10_real_close.py",
            "test_unit_gate5d12_window_move.py",
            "test_unit_gate5d13_window_resize.py",
            "test_unit_gate5d18_cross_action_audit.py",
        }
        self.assertEqual(set(LEGACY_PRE_M5D21_TEST_FILES), expected_legacy)

        tests_dir = os.path.dirname(__file__)
        for fname in expected_legacy:
            self.assertTrue(os.path.isfile(os.path.join(tests_dir, fname)), f"Missing {fname}")

        excluded_security_suites = [
            "test_unit_gate5d19_target_identity_revalidation.py",
            "test_unit_gate5d20_native_focus_authorization.py",
            "test_unit_gate5d21_engine_authorization.py",
            "test_unit_gate5d22_authorization_policy_consistency.py",
            "test_unit_gate5d23_production_authorization_boundary.py",
            "test_unit_gate5d24_test_isolation_freeze_integrity.py",
        ]
        for fname in excluded_security_suites:
            self.assertNotIn(fname, LEGACY_PRE_M5D21_TEST_FILES)

    def test_m5d24_does_not_receive_legacy_adapter_and_denies_all_seven_by_default(self):
        self.assertEqual(ExecutionEngine.is_action_authorized.__name__, "is_action_authorized")
        self.assertEqual(ExecutionEngine.is_action_authorized.__qualname__, "ExecutionEngine.is_action_authorized")

        engine = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)
        for act in self._create_all_seven_window_actions(self.mock_resolver):
            ok, msg = engine.is_action_authorized(act)
            self.assertFalse(ok, f"Default engine in M5D.24 must deny {act.name}")
            self.assertIn("not authorized by the engine policy", msg)

    def test_fixture_activation_exclusion_and_cleanup_after_exception(self):
        # 1. Exclusion: non-legacy request path leaves ExecutionEngine.is_action_authorized unpatched
        mp_excluded = MonkeyPatch()
        non_legacy_req = types.SimpleNamespace(path=os.path.join("tests", "test_unit_gate5d24_test_isolation_freeze_integrity.py"))
        legacy_mock_test_adapter.__wrapped__(non_legacy_req, mp_excluded)
        self.assertEqual(ExecutionEngine.is_action_authorized.__qualname__, "ExecutionEngine.is_action_authorized")
        mp_excluded.undo()

        # 2. Activation + exception cleanup: legacy request path patches, then undo restores on exception
        mp_legacy = MonkeyPatch()
        legacy_req = types.SimpleNamespace(path=os.path.join("tests", "test_unit_gate5d3_window_actions.py"))
        try:
            legacy_mock_test_adapter.__wrapped__(legacy_req, mp_legacy)
            self.assertNotEqual(ExecutionEngine.is_action_authorized.__qualname__, "ExecutionEngine.is_action_authorized")
            eng = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)
            ok, _ = eng.is_action_authorized(WindowFocusAction("Notepad", window_resolver=self.mock_resolver))
            self.assertTrue(ok)
            raise RuntimeError("Simulated test failure inside legacy test")
        except RuntimeError:
            pass
        finally:
            mp_legacy.undo()

        # Guaranteed restoration after exception
        self.assertEqual(ExecutionEngine.is_action_authorized.__qualname__, "ExecutionEngine.is_action_authorized")
        eng_after = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)
        ok_after, _ = eng_after.is_action_authorized(WindowFocusAction("Notepad", window_resolver=self.mock_resolver))
        self.assertFalse(ok_after)

    def test_explicit_false_native_resolver_and_unknown_actions_remain_denied_under_adapter(self):
        native_all_true = self._create_native_spy_resolver(
            allow_focus=True, allow_minimize=True, allow_maximize=True,
            allow_restore=True, allow_close=True, allow_move=True, allow_resize=True,
        )
        native_engine = ExecutionEngine(window_resolver=native_all_true, action_registry=self.registry)

        for act in self._create_all_seven_window_actions(native_all_true):
            ok, msg = legacy_mock_authorize(native_engine, act, ExecutionEngine.is_action_authorized)
            self.assertFalse(ok, f"Legacy adapter must never authorize native resolver for {act.name}")
            self.assertIn("not authorized by the engine policy", msg)

        # Explicit False per capability cannot be overridden
        for cap, factory in [
            ("focus", lambda: WindowFocusAction("Notepad", window_resolver=self.mock_resolver)),
            ("minimize", lambda: WindowMinimizeAction("Notepad", window_resolver=self.mock_resolver)),
            ("maximize", lambda: WindowMaximizeAction("Notepad", window_resolver=self.mock_resolver)),
            ("restore", lambda: WindowRestoreAction("Notepad", window_resolver=self.mock_resolver)),
            ("close", lambda: WindowCloseAction("Notepad", window_resolver=self.mock_resolver)),
            ("move", lambda: WindowMoveAction("Notepad", 100, 100, window_resolver=self.mock_resolver)),
            ("resize", lambda: WindowResizeAction("Notepad", 800, 600, window_resolver=self.mock_resolver)),
        ]:
            explicit_deny_engine = ExecutionEngine(
                window_resolver=self.mock_resolver,
                action_registry=self.registry,
                **{f"allow_{cap}": False},
            )
            ok, _ = legacy_mock_authorize(explicit_deny_engine, factory(), ExecutionEngine.is_action_authorized)
            self.assertFalse(ok, f"Explicit allow_{cap}=False must remain denied")

        # Unknown / malformed actions remain denied
        class UnknownAction(Action):
            def __init__(self):
                super().__init__(name="WindowShadowMutate", parameters={}, risk_level=RiskLevel.LOW)
            def validate(self): return True, ""
            def execute(self): return True, "", {}
            def observe(self): return True, ""
            def rollback(self): return False, ""
            def get_expected_state(self): return ExpectedState()

        unconfigured = ExecutionEngine(window_resolver=self.mock_resolver, action_registry=self.registry)
        for bad_act in (UnknownAction(), None, object()):
            ok, _ = legacy_mock_authorize(unconfigured, bad_act, ExecutionEngine.is_action_authorized)
            self.assertFalse(ok)

    def test_no_production_module_imports_test_adapter(self):
        prod_modules = [
            action_registry, actions, arc_engine, execution_engine,
            plan_validator, planner, window_resolver, windows_resolver,
        ]
        for mod in prod_modules:
            src = inspect.getsource(mod)
            self.assertNotIn("legacy_mock_authorize", src, f"{mod.__name__} references test adapter")
            self.assertNotIn("conftest", src, f"{mod.__name__} references conftest")
            self.assertNotIn("ARC_TEST_LEGACY_MOCK_COMPAT", src, f"{mod.__name__} references legacy env bypass")


# ==============================================================================
# Part 2 — Development Freeze (ANTIGRAVITY_AGENT) Integrity & Environment Audit
# ==============================================================================
class TestDevelopmentFreezeIntegrityAudit(BaseGate5D24Fixture):
    """Verify ANTIGRAVITY_AGENT development freeze cannot be bypassed or masked by test setup."""

    def test_conftest_does_not_strip_antigravity_agent_before_test_execution(self):
        """
        Verify conftest.py no longer uses a session-scoped fixture to strip ANTIGRAVITY_AGENT,
        while preserving and restoring ANTIGRAVITY_AGENT per test function.
        """
        import tests.conftest as conftest_mod
        src = inspect.getsource(conftest_mod)
        self.assertNotIn('scope="session"', src)
        self.assertTrue(hasattr(conftest_mod, "restore_antigravity_agent_env"))

        # Simulate entering a test when ANTIGRAVITY_AGENT=1 is already present in host env:
        # restore_antigravity_agent_env must NOT pop it on entry.
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            gen = restore_antigravity_agent_env.__wrapped__()
            next(gen)
            self.assertEqual(os.environ.get("ANTIGRAVITY_AGENT"), "1")
            engine = ArcEngine()
            self.assertTrue(engine.controller_mode)
            try:
                next(gen)
            except StopIteration:
                pass

    def test_environment_state_restored_after_mutation_and_exception(self):
        # Case A: Variable initially absent -> mutated during test -> exception raised -> restored absent
        clean_env = dict(os.environ)
        clean_env.pop("ANTIGRAVITY_AGENT", None)
        with patch.dict(os.environ, clean_env, clear=True):
            gen = restore_antigravity_agent_env.__wrapped__()
            next(gen)
            self.assertNotIn("ANTIGRAVITY_AGENT", os.environ)
            os.environ["ANTIGRAVITY_AGENT"] = "1"
            try:
                gen.throw(RuntimeError("Simulated failure after env mutation"))
            except RuntimeError:
                pass
            self.assertNotIn("ANTIGRAVITY_AGENT", os.environ)

        # Case B: Variable initially "1" -> popped locally -> exception raised -> restored to "1"
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            gen = restore_antigravity_agent_env.__wrapped__()
            next(gen)
            os.environ.pop("ANTIGRAVITY_AGENT", None)
            try:
                gen.throw(RuntimeError("Simulated failure after local pop"))
            except RuntimeError:
                pass
            self.assertEqual(os.environ.get("ANTIGRAVITY_AGENT"), "1")

    def test_antigravity_agent_activates_freeze_and_blocks_destructive_close_commands(self):
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            with patch.object(AppCloser, "close_app", return_value=(True, "closed")) as mock_close, \
                 patch.object(Executor, "execute_app", return_value=(True, "launched")) as mock_launch:
                tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_5d24_")
                self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
                for name in ("notepad.exe", "chrome.exe"):
                    with open(os.path.join(tmp_dir, name), "wb") as f:
                        f.write(b"MZ")
                herm_res = AppResolver(
                    trusted_roots=(tmp_dir,),
                    app_index={
                        "notepad": os.path.join(tmp_dir, "notepad.exe"),
                        "chrome": os.path.join(tmp_dir, "chrome.exe"),
                    },
                    start_menu_roots=[],
                    install_roots=[],
                    path_dirs=[],
                    uwp_index={},
                    enable_execution_alias=False,
                )
                engine = ArcEngine()
                engine.app_resolver = herm_res
                engine.planner.app_resolver = herm_res
                use_executor_trusting(engine, herm_res)
                engine.state = ArcEngine.STATE_ACTIVE
                self.assertTrue(engine.controller_mode)

                for cmd in ["close", "close chrome", "close tab", "open notepad then close it"]:
                    res = engine.process_command_to_result(cmd)
                    self.assertEqual(res.status, ExecutionStatus.BLOCKED, f"Expected BLOCKED for '{cmd}'")
                    self.assertEqual(res.failure_category, FailureCategory.SAFETY_BLOCKED)
                    self.assertIn("Close actions are disabled in development mode.", res.message)

                mock_close.assert_not_called()
                mock_launch.assert_not_called()

    def test_non_destructive_actions_retain_behavior_under_freeze(self):
        verify_ok = VerificationResult(
            verified=True, status=ExecutionStatus.SUCCESS, category=None, details="Verified"
        )
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            with patch.object(Executor, "execute_app", return_value=(True, "Notepad launched")) as mock_launch, \
                 patch.object(Observer, "observe_state", return_value={"telemetry_available": True, "process_running": True}), \
                 patch.object(Verifier, "verify", return_value=verify_ok):
                tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_5d24_")
                self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
                for name in ("notepad.exe", "chrome.exe"):
                    with open(os.path.join(tmp_dir, name), "wb") as f:
                        f.write(b"MZ")
                herm_res = AppResolver(
                    trusted_roots=(tmp_dir,),
                    app_index={
                        "notepad": os.path.join(tmp_dir, "notepad.exe"),
                        "chrome": os.path.join(tmp_dir, "chrome.exe"),
                    },
                    start_menu_roots=[],
                    install_roots=[],
                    path_dirs=[],
                    uwp_index={},
                    enable_execution_alias=False,
                )
                engine = ArcEngine()
                engine.app_resolver = herm_res
                engine.planner.app_resolver = herm_res
                use_executor_trusting(engine, herm_res)
                engine.state = ArcEngine.STATE_ACTIVE
                res = engine.process_command_to_result("open notepad")
                self.assertEqual(res.status, ExecutionStatus.SUCCESS)
                self.assertTrue(res.success)
                mock_launch.assert_called_once()

    def test_freeze_cannot_be_bypassed_through_arc_or_execution_engine_or_controller_tampering(self):
        mock_closer = MagicMock(spec=AppCloser)
        mock_closer.close_app.return_value = (True, "closed")

        class CloseProposingReasoner(BaseReasoner):
            def propose(self, request):
                return ReasoningProposal(
                    status=ProposalStatus.PROPOSED,
                    proposed_intents=[Intent(goal="CLOSE_APP", entities={"target_app": "notepad"})],
                )

        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            # 1. Tampering engine.controller_mode = False cannot defeat live env freeze
            arc_eng = ArcEngine(reasoner=CloseProposingReasoner(), app_closer=mock_closer)
            arc_eng.state = ArcEngine.STATE_ACTIVE
            arc_eng.controller_mode = False

            res1 = arc_eng.process_command_to_result("close notepad")
            self.assertEqual(res1.status, ExecutionStatus.BLOCKED)
            self.assertEqual(res1.failure_category, FailureCategory.SAFETY_BLOCKED)

            res2 = arc_eng.process_command_to_result("shut down notepad")
            self.assertEqual(res2.status, ExecutionStatus.BLOCKED)

            # 2. Direct ExecutionEngine.execute_plan with pre-marked valid plan is STILL blocked
            exec_eng = ExecutionEngine()
            close_action = AppCloseAction(app_name="notepad", app_closer=mock_closer)
            forged_plan = Plan(
                intent=Intent(goal="CLOSE_APP", entities={"target_app": "notepad"}),
                actions=[close_action],
                is_valid=True,
            )
            res3 = exec_eng.execute_plan(forged_plan)
            self.assertEqual(res3.status, ExecutionStatus.BLOCKED)
            self.assertEqual(res3.failure_category, FailureCategory.SAFETY_BLOCKED)
            self.assertIn("Close actions are disabled in development mode.", res3.message)
            mock_closer.close_app.assert_not_called()

    def test_native_resolver_opt_ins_do_not_override_development_freeze(self):
        native_spy = self._create_native_spy_resolver(
            allow_focus=True, allow_minimize=True, allow_maximize=True,
            allow_restore=True, allow_close=True, allow_move=True, allow_resize=True,
        )
        mock_closer = MagicMock(spec=AppCloser)
        mock_closer.close_app.return_value = (True, "closed")

        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            tmp_dir = tempfile.mkdtemp(prefix="arc_hermetic_5d24_nat_")
            self.addCleanup(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
            for name in ("notepad.exe", "chrome.exe"):
                with open(os.path.join(tmp_dir, name), "wb") as f:
                    f.write(b"MZ")
            herm_res = AppResolver(
                trusted_roots=(tmp_dir,),
                app_index={
                    "notepad": os.path.join(tmp_dir, "notepad.exe"),
                    "chrome": os.path.join(tmp_dir, "chrome.exe"),
                },
                start_menu_roots=[],
                install_roots=[],
                path_dirs=[],
                uwp_index={},
                enable_execution_alias=False,
            )
            arc_eng = ArcEngine(
                window_resolver=native_spy,
                app_closer=mock_closer,
                allow_focus=True,
                allow_minimize=True,
                allow_maximize=True,
                allow_restore=True,
                allow_close=True,
                allow_move=True,
                allow_resize=True,
            )
            arc_eng.app_resolver = herm_res
            arc_eng.planner.app_resolver = herm_res
            use_executor_trusting(arc_eng, herm_res)
            arc_eng.state = ArcEngine.STATE_ACTIVE

            for cmd in ["close", "close notepad", "close chrome", "open notepad then close it"]:
                res = arc_eng.process_command_to_result(cmd)
                self.assertEqual(res.status, ExecutionStatus.BLOCKED, f"Expected freeze block for '{cmd}'")
                self.assertEqual(res.failure_category, FailureCategory.SAFETY_BLOCKED)

            # Even direct ExecutionEngine configured with all allow_* + native allow_close=True blocks AppCloseAction
            forged_plan = Plan(
                intent=Intent(goal="CLOSE_APP", entities={"target_app": "notepad"}),
                actions=[AppCloseAction("notepad", app_closer=mock_closer)],
                is_valid=True,
            )
            res_direct = arc_eng.execution_engine.execute_plan(forged_plan)
            self.assertEqual(res_direct.status, ExecutionStatus.BLOCKED)
            self.assertEqual(res_direct.failure_category, FailureCategory.SAFETY_BLOCKED)

        mock_closer.close_app.assert_not_called()
        native_spy._spy_user32.PostMessageW.assert_not_called()


if __name__ == "__main__":
    unittest.main()
