"""
ARC Gate 5D Milestone M5D.25 Unit & Security Policy Audit Tests
Close Semantics & Development Freeze Policy Consistency Audit.

100% Mock / Offline Tests. ZERO Live Desktop Mutations.

COVERS:
- All close-related intent & ActionRegistry mappings (CLOSE, CLOSE_APP, CLOSE_TAB, CLOSE_WINDOW, WINDOW_CLOSE)
- 8-scenario Authorization x Development Freeze Matrix across AppCloseAction and WindowCloseAction
- Direct execution and user-facing entry-point consistency (ArcEngine, ExecutionEngine, arc.main)
- Zero unauthorized native PostMessageW/WM_CLOSE dispatches and zero unauthorized mock mutations
- Zero accidental process termination (taskkill / TerminateProcess never invoked by WindowCloseAction)
- Whole-chain prevalidation across close operations
- Target integrity: stale HWND, PID identity change, ambiguous target, invalid/non-positive HWND
- Consistent ExecutionStatus and FailureCategory verification
"""

import os
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from action_registry import ActionRegistry
from actions import (
    AppCloseAction,
    WindowCloseAction,
    WindowFocusAction,
)
from app_closer import AppCloser
from arc_engine import ArcEngine
from execution_engine import ExecutionEngine
from intent_parser import IntentParser
from models import (
    ExecutionStatus,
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
from verifier import Verifier
from window_resolver import MockWindowResolver
from windows_resolver import WindowsApiResolver


class BaseGate5D25Fixture(unittest.TestCase):
    """Shared deterministic mock environment and spies for close policy audit."""

    def setUp(self):
        self.registry = ActionRegistry()
        self.parser = IntentParser()
        self.mock_resolver = MockWindowResolver()
        self.w_notepad = WindowInfo(
            hwnd=1001,
            pid=2001,
            title="Untitled - Notepad",
            class_name="Notepad",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        self.w_report1 = WindowInfo(
            hwnd=1002,
            pid=2002,
            title="Report Q1 - Editor",
            class_name="Editor",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=False,
        )
        self.w_report2 = WindowInfo(
            hwnd=1003,
            pid=2003,
            title="Report Q2 - Editor",
            class_name="Editor",
            is_visible=True,
            is_responsive=True,
            display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        )
        self.mock_resolver.add_window(self.w_notepad)
        self.mock_resolver.add_window(self.w_report1)
        self.mock_resolver.add_window(self.w_report2)

    def _make_clean_env(self, with_freeze: bool) -> dict:
        env = dict(os.environ)
        if with_freeze:
            env["ANTIGRAVITY_AGENT"] = "1"
        else:
            env.pop("ANTIGRAVITY_AGENT", None)
        return env

    def _create_native_close_spy(self, allow_close: bool = False, window_present: bool = True) -> WindowsApiResolver:
        mock_user32 = MagicMock()
        state = {"present": window_present}

        mock_user32.IsWindow.side_effect = lambda h: 1 if (state["present"] and h == 1001) else 0
        mock_user32.IsWindowVisible.side_effect = lambda h: 1 if (state["present"] and h == 1001) else 0
        mock_user32.IsIconic.return_value = 0
        mock_user32.IsZoomed.return_value = 0
        mock_user32.IsHungAppWindow.return_value = 0
        mock_user32.GetWindowThreadProcessId.side_effect = lambda h, ptr: (
            (setattr(ptr._obj, "value", 2001) if (ptr and hasattr(ptr, "_obj")) else None) or 2001
        )
        mock_user32.GetWindowTextLengthW.return_value = 32
        mock_user32.GetWindowTextW.side_effect = lambda h, buf, _l: (
            setattr(buf, "value", "Untitled - Notepad" if (state["present"] and h == 1001) else "") or 18
        )
        mock_user32.GetClassNameW.side_effect = lambda h, buf, _l: setattr(buf, "value", "Notepad") or 7
        mock_user32.EnumWindows.side_effect = lambda cb, _lp: ((cb(1001, 0) if state["present"] else None) or True)
        mock_user32.GetForegroundWindow.return_value = 1003

        def _fake_post_message(hwnd, msg, wparam, lparam):
            if msg == 0x0010 and hwnd == 1001:
                state["present"] = False
            return 1

        mock_user32.PostMessageW.side_effect = _fake_post_message

        mock_kernel32 = MagicMock()
        mock_kernel32.OpenProcess.side_effect = lambda _acc, _inh, pid: 100 if pid == 2001 else 0

        def _fake_query_img(handle, _flags, buf, _plen):
            if handle == 100 and buf is not None:
                buf.value = r"C:\Windows\System32\notepad.exe"
                return 1
            return 0

        mock_kernel32.QueryFullProcessImageNameW.side_effect = _fake_query_img
        mock_kernel32.CloseHandle.return_value = 1

        resolver = WindowsApiResolver(user32=mock_user32, kernel32=mock_kernel32, allow_close=allow_close)
        resolver._spy_user32 = mock_user32
        resolver._state = state
        return resolver


# ==============================================================================
# 1. Close-Related Action & Intent Mapping Inventory Tests
# ==============================================================================
class TestCloseActionMappingsAndDistinctions(BaseGate5D25Fixture):
    """Verify parser and ActionRegistry distinguish process-level vs window-level close paths."""

    def test_intent_parser_close_commands_map_to_app_close_family(self):
        self.assertEqual(self.parser.parse("close").goal, IntentParser.INTENT_CLOSE)
        self.assertEqual(self.parser.parse("close it").goal, IntentParser.INTENT_CLOSE)
        self.assertEqual(self.parser.parse("close window").goal, IntentParser.INTENT_CLOSE)
        self.assertEqual(self.parser.parse("close chrome").goal, IntentParser.INTENT_CLOSE_APP)
        self.assertEqual(self.parser.parse("close tab").goal, IntentParser.INTENT_CLOSE_TAB)

    def test_action_registry_maps_all_five_close_goals(self):
        closer = MagicMock(spec=AppCloser)
        for goal in ["CLOSE", "CLOSE_APP"]:
            actions = self.registry.create_action(
                Intent(goal=goal, entities={"target_app": "notepad"}),
                app_closer=closer,
            )
            self.assertEqual(len(actions), 1)
            self.assertIsInstance(actions[0], AppCloseAction)
            self.assertEqual(actions[0].risk_level, RiskLevel.HIGH)

        # Targetless CLOSE and unsupported CLOSE_TAB must NOT construct AppCloseAction("active window")
        self.assertEqual(self.registry.create_action(Intent(goal="CLOSE", entities={}), app_closer=closer), [])
        self.assertEqual(self.registry.create_action(Intent(goal="CLOSE_TAB", entities={}), app_closer=closer), [])

        for goal in ["CLOSE_WINDOW", "WINDOW_CLOSE"]:
            actions = self.registry.create_action(
                Intent(goal=goal, entities={"target": "Notepad"}),
                window_resolver=self.mock_resolver,
            )
            self.assertEqual(len(actions), 1)
            self.assertIsInstance(actions[0], WindowCloseAction)
            self.assertEqual(actions[0].risk_level, RiskLevel.LOW)


# ==============================================================================
# 2. 8-Scenario Policy Consistency Matrix (Freeze x Engine x Native)
# ==============================================================================
class TestClosePolicyConsistencyMatrix(BaseGate5D25Fixture):
    """Audit every cell of the Normal/Freeze x EngineAuth x NativeAuth matrix."""

    def test_app_close_frozen_across_all_auth_combinations_when_antigravity_agent_set(self):
        """AppCloseAction / CLOSE_APP / CLOSE / CLOSE_TAB always BLOCKED under ANTIGRAVITY_AGENT=1."""
        mock_closer = MagicMock(spec=AppCloser)
        mock_closer.close_app.return_value = (True, "closed")

        with patch.dict(os.environ, self._make_clean_env(with_freeze=True), clear=True):
            for eng_allow in (False, True):
                for nat_allow in (False, True):
                    native_spy = self._create_native_close_spy(allow_close=nat_allow)
                    arc_eng = ArcEngine(
                        window_resolver=native_spy,
                        app_closer=mock_closer,
                        allow_close=eng_allow,
                    )
                    arc_eng.state = ArcEngine.STATE_ACTIVE

                    for cmd in ("close", "close notepad", "close tab", "open notepad then close it"):
                        res = arc_eng.process_command_to_result(cmd)
                        self.assertEqual(res.status, ExecutionStatus.BLOCKED)
                        self.assertEqual(res.failure_category, FailureCategory.SAFETY_BLOCKED)
                        self.assertIn("Close actions are disabled in development mode.", res.message)

                    # Direct ExecutionEngine invocation with forged is_valid=True Plan is also BLOCKED
                    forged = Plan(
                        intent=Intent(goal="CLOSE_APP", entities={"target_app": "notepad"}),
                        actions=[AppCloseAction("notepad", app_closer=mock_closer)],
                        is_valid=True,
                    )
                    res_eng = arc_eng.execution_engine.execute_plan(forged)
                    self.assertEqual(res_eng.status, ExecutionStatus.BLOCKED)
                    self.assertEqual(res_eng.failure_category, FailureCategory.SAFETY_BLOCKED)

                    self.assertEqual(native_spy._spy_user32.PostMessageW.call_count, 0)

        mock_closer.close_app.assert_not_called()

    def test_user_facing_arc_engine_enforces_close_window_policy_across_all_eight_scenarios(self):
        """User-facing ArcEngine.process_command_to_result enforces exact 8-cell policy for CLOSE_WINDOW and rejects hijacked proposals."""
        class CloseWindowReasoner(BaseReasoner):
            def propose(self, request):
                return ReasoningProposal(
                    status=ProposalStatus.PROPOSED,
                    proposed_intents=[Intent(goal="CLOSE_WINDOW", entities={"target": "Notepad"})],
                )

        scenarios = [
            (False, False, False, ExecutionStatus.FAILED,  FailureCategory.EXECUTION_FAILED, False),
            (False, True,  False, ExecutionStatus.FAILED,  FailureCategory.EXECUTION_FAILED, False),
            (False, False, True,  ExecutionStatus.FAILED,  FailureCategory.EXECUTION_FAILED, False),
            (False, True,  True,  ExecutionStatus.SUCCESS, None,                             True),
            (True,  False, False, ExecutionStatus.BLOCKED, FailureCategory.SAFETY_BLOCKED,   False),
            (True,  True,  False, ExecutionStatus.BLOCKED, FailureCategory.SAFETY_BLOCKED,   False),
            (True,  False, True,  ExecutionStatus.BLOCKED, FailureCategory.SAFETY_BLOCKED,   False),
            (True,  True,  True,  ExecutionStatus.BLOCKED, FailureCategory.SAFETY_BLOCKED,   False),
        ]

        for freeze, eng_allow, nat_allow, expected_status, expected_cat, expect_dispatch in scenarios:
            with self.subTest(freeze=freeze, eng_allow=eng_allow, nat_allow=nat_allow):
                with patch.dict(os.environ, self._make_clean_env(with_freeze=freeze), clear=True):
                    native_spy = self._create_native_close_spy(allow_close=nat_allow)
                    arc_eng = ArcEngine(
                        reasoner=CloseWindowReasoner(),
                        window_resolver=native_spy,
                        allow_close=eng_allow,
                    )
                    arc_eng.state = ArcEngine.STATE_ACTIVE

                    # M6.3: CLOSE_WINDOW is recognized at goal validation, still gated by runtime policy
                    ok, _ = arc_eng._validate_intents_supported(
                        [Intent(goal="CLOSE_WINDOW", entities={"target": "Notepad"})]
                    )
                    self.assertTrue(ok)

                    # Ambiguous/open command hijacked to CLOSE_WINDOW is still rejected at goal reconciliation
                    open_hijack_prop = arc_eng.reasoner.propose(None)
                    recon_ok, _ = arc_eng._reconcile_target_integrity("open notepad", open_hijack_prop)
                    self.assertFalse(recon_ok)

                    # Gemini-planned CLOSE_WINDOW ("shut Notepad gracefully") follows exact 8-cell Option A matrix
                    gem_res = arc_eng.process_command_to_result("shut Notepad gracefully")
                    self.assertEqual(gem_res.status, expected_status)
                    if expect_dispatch:
                        self.assertEqual(native_spy._spy_user32.PostMessageW.call_count, 1)
                    else:
                        self.assertEqual(native_spy._spy_user32.PostMessageW.call_count, 0)
                        self.assertEqual(gem_res.failure_category, expected_cat)

                    # Explicit NL "close window Notepad" also follows exact 8-cell Option A policy matrix
                    nl_spy = self._create_native_close_spy(allow_close=nat_allow)
                    arc_nl = ArcEngine(
                        reasoner=CloseWindowReasoner(),
                        window_resolver=nl_spy,
                        allow_close=eng_allow,
                    )
                    arc_nl.state = ArcEngine.STATE_ACTIVE
                    nl_res = arc_nl.process_command_to_result("close window Notepad")
                    self.assertEqual(nl_res.status, expected_status)
                    if expect_dispatch:
                        nl_spy._spy_user32.PostMessageW.assert_called_once_with(1001, 0x0010, 0, 0)
                    else:
                        self.assertEqual(nl_spy._spy_user32.PostMessageW.call_count, 0)
                        self.assertEqual(nl_res.failure_category, expected_cat)

    def test_window_close_execution_engine_eight_matrix_cells(self):
        """
        Verify exact ExecutionEngine + WindowsApiResolver behavior for WindowCloseAction across
        all 8 (freeze x engine_allow x native_allow) combinations under Option A unified policy.
        """
        scenarios = [
            # (freeze, eng_allow, nat_allow, expected_status, expected_cat, expect_dispatch)
            (False, False, False, ExecutionStatus.FAILED,  FailureCategory.EXECUTION_FAILED, False),
            (False, True,  False, ExecutionStatus.FAILED,  FailureCategory.EXECUTION_FAILED, False),
            (False, False, True,  ExecutionStatus.FAILED,  FailureCategory.EXECUTION_FAILED, False),
            (False, True,  True,  ExecutionStatus.SUCCESS, None,                             True),
            (True,  False, False, ExecutionStatus.BLOCKED, FailureCategory.SAFETY_BLOCKED,   False),
            (True,  True,  False, ExecutionStatus.BLOCKED, FailureCategory.SAFETY_BLOCKED,   False),
            (True,  False, True,  ExecutionStatus.BLOCKED, FailureCategory.SAFETY_BLOCKED,   False),
            (True,  True,  True,  ExecutionStatus.BLOCKED, FailureCategory.SAFETY_BLOCKED,   False),
        ]

        for freeze, eng_allow, nat_allow, expected_status, expected_cat, expect_dispatch in scenarios:
            with self.subTest(freeze=freeze, eng_allow=eng_allow, nat_allow=nat_allow):
                with patch.dict(os.environ, self._make_clean_env(with_freeze=freeze), clear=True):
                    native_spy = self._create_native_close_spy(allow_close=nat_allow)
                    observer = Observer(window_resolver=native_spy, timeout_seconds=0.1)
                    engine = ExecutionEngine(
                        observer=observer,
                        verifier=Verifier(),
                        window_resolver=native_spy,
                        action_registry=self.registry,
                        allow_close=eng_allow,
                    )
                    act = WindowCloseAction("Notepad", window_resolver=native_spy)
                    plan = Plan(intent=Intent(goal="CLOSE_WINDOW", entities={"target": "Notepad"}), actions=[act])
                    res = engine.execute_plan(plan)

                    self.assertEqual(res.status, expected_status)
                    if expect_dispatch:
                        native_spy._spy_user32.PostMessageW.assert_called_once_with(1001, 0x0010, 0, 0)
                    else:
                        self.assertEqual(native_spy._spy_user32.PostMessageW.call_count, 0)
                        self.assertEqual(res.failure_category, expected_cat)

    def test_zero_unauthorized_mock_mutations_on_denied_window_close(self):
        """Denied/blocked WindowCloseAction on MockWindowResolver must not remove or mutate mock windows."""
        for freeze in (False, True):
            with patch.dict(os.environ, self._make_clean_env(with_freeze=freeze), clear=True):
                engine = ExecutionEngine(
                    window_resolver=self.mock_resolver,
                    action_registry=self.registry,
                )
                act = WindowCloseAction("Notepad", window_resolver=self.mock_resolver)
                plan = Plan(intent=Intent(goal="CLOSE_WINDOW"), actions=[act])
                res = engine.execute_plan(plan)
                self.assertEqual(res.status, ExecutionStatus.BLOCKED if freeze else ExecutionStatus.FAILED)
                self.assertIsNotNone(self.mock_resolver.get_window_by_hwnd(1001))


# ==============================================================================
# 3. Direct Execution, Process Termination Exclusion & Target Safety
# ==============================================================================
class TestCloseTargetAndMutationSafety(BaseGate5D25Fixture):
    """Verify graceful close invariants, zero taskkill, whole-chain blocking, and identity checks."""

    def setUp(self):
        super().setUp()
        self._env_patch = patch.dict(os.environ, self._make_clean_env(with_freeze=False), clear=True)
        self._env_patch.start()

    def tearDown(self):
        self._env_patch.stop()
        super().tearDown()

    def test_window_close_never_invokes_taskkill_or_process_termination(self):
        """WindowCloseAction with WindowsApiResolver never launches taskkill or subprocesses."""
        native_spy = self._create_native_close_spy(allow_close=True)
        with patch.object(subprocess, "run") as mock_subp_run, \
             patch.object(subprocess, "Popen") as mock_subp_popen:
            engine = ExecutionEngine(
                observer=Observer(window_resolver=native_spy, timeout_seconds=0.1),
                verifier=Verifier(),
                window_resolver=native_spy,
                action_registry=self.registry,
                allow_close=True,
            )
            act = WindowCloseAction("Notepad", window_resolver=native_spy)
            res = engine.execute_plan(Plan(intent=Intent(goal="CLOSE_WINDOW"), actions=[act]))
            self.assertEqual(res.status, ExecutionStatus.SUCCESS)
            mock_subp_run.assert_not_called()
            mock_subp_popen.assert_not_called()
            native_spy._spy_user32.PostMessageW.assert_called_once_with(1001, 0x0010, 0, 0)

    def test_direct_native_window_close_denied_by_default(self):
        """Direct action.execute() on WindowCloseAction fails closed without engine auth and native opt-in."""
        native_spy = self._create_native_close_spy(allow_close=False)
        act = WindowCloseAction("Notepad", window_resolver=native_spy)
        valid, _ = act.validate()
        self.assertTrue(valid)
        succ, msg, data = act.execute()
        self.assertFalse(succ)
        self.assertEqual(data.get("status"), "AUTHORIZATION_REQUIRED")
        self.assertEqual(native_spy._spy_user32.PostMessageW.call_count, 0)

        # Even with engine allow_close=True, default native resolver still refuses PostMessageW
        eng = ExecutionEngine(window_resolver=native_spy, action_registry=self.registry, allow_close=True)
        res = eng.execute_plan(Plan(intent=Intent(goal="CLOSE_WINDOW"), actions=[WindowCloseAction("Notepad", window_resolver=native_spy)]))
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.action_results[0]["data"].get("status"), "ACTION_FAILED")
        self.assertEqual(native_spy._spy_user32.PostMessageW.call_count, 0)

    def test_stale_target_and_pid_identity_change_rejected_before_wm_close(self):
        """Stale HWND or PID change between validate() and execute() aborts with 0 PostMessageW."""
        # Case A: Stale target disappears
        native_spy = self._create_native_close_spy(allow_close=True, window_present=True)
        act = WindowCloseAction("Notepad", window_resolver=native_spy)
        valid, _ = act.validate()
        self.assertTrue(valid)
        native_spy._state["present"] = False

        succ, msg, data = act.execute()
        self.assertFalse(succ)
        self.assertEqual(data.get("status"), "STALE_TARGET")
        self.assertEqual(native_spy._spy_user32.PostMessageW.call_count, 0)

        # Case B: PID changed (HWND recycled)
        native_spy2 = self._create_native_close_spy(allow_close=True, window_present=True)
        act2 = WindowCloseAction("Notepad", window_resolver=native_spy2)
        valid2, _ = act2.validate()
        self.assertTrue(valid2)
        native_spy2._spy_user32.GetWindowThreadProcessId.side_effect = lambda h, ptr: (
            (setattr(ptr._obj, "value", 9999) if (ptr and hasattr(ptr, "_obj")) else None) or 9999
        )
        succ2, msg2, data2 = act2.execute()
        self.assertFalse(succ2)
        self.assertEqual(data2.get("status"), "IDENTITY_CHANGED")
        self.assertEqual(native_spy2._spy_user32.PostMessageW.call_count, 0)

    def test_ambiguous_and_invalid_targets_fail_closed(self):
        """Ambiguous matches and invalid/non-positive HWNDs fail closed before close dispatch."""
        act_ambig = WindowCloseAction("Report", window_resolver=self.mock_resolver, match_mode="title")
        succ, _, data = act_ambig.execute()
        self.assertFalse(succ)
        self.assertEqual(data.get("status"), "AMBIGUOUS_TARGET")
        self.assertIsNotNone(self.mock_resolver.get_window_by_hwnd(1002))
        self.assertIsNotNone(self.mock_resolver.get_window_by_hwnd(1003))

        native_spy = self._create_native_close_spy(allow_close=True)
        for bad_hwnd in (0, -1, "1001", None):
            self.assertFalse(native_spy.close_window(bad_hwnd))
        self.assertEqual(native_spy._spy_user32.PostMessageW.call_count, 0)

    def test_false_success_window_remains_open_fails_verification(self):
        """When WM_CLOSE returns 1 but window stays present, Observer/Verifier report FAILED."""
        native_spy = self._create_native_close_spy(allow_close=True, window_present=True)
        # Override PostMessageW so window refuses to close (e.g. unsaved prompt)
        native_spy._spy_user32.PostMessageW.side_effect = lambda h, m, w, l: 1
        engine = ExecutionEngine(
            observer=Observer(window_resolver=native_spy, timeout_seconds=0.05),
            verifier=Verifier(),
            window_resolver=native_spy,
            action_registry=self.registry,
            allow_close=True,
        )
        act = WindowCloseAction("Notepad", window_resolver=native_spy)
        res = engine.execute_plan(Plan(intent=Intent(goal="CLOSE_WINDOW"), actions=[act]))
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.VERIFICATION_FAILED)

    def test_whole_chain_prevalidation_blocks_prior_step_when_close_is_unauthorized(self):
        """Chain [Authorized Focus, Unauthorized WindowClose] blocks Step 1 Focus with zero mutations."""
        engine = ExecutionEngine(
            window_resolver=self.mock_resolver,
            action_registry=self.registry,
            allow_focus=True,
            allow_close=False,
        )
        plan = Plan(
            intent=Intent(goal="FOCUS_THEN_CLOSE"),
            actions=[
                WindowFocusAction("Untitled - Notepad", window_resolver=self.mock_resolver, match_mode="title"),
                WindowCloseAction("Untitled - Notepad", window_resolver=self.mock_resolver, match_mode="title"),
            ],
        )
        res = engine.execute_plan(plan)
        self.assertEqual(res.status, ExecutionStatus.FAILED)
        self.assertEqual(res.failure_category, FailureCategory.EXECUTION_FAILED)
        # Step 1 (Focus) must NOT have executed: foreground remains 1003, 1001 remains present
        self.assertEqual(self.mock_resolver.get_foreground_window().hwnd, 1003)
        self.assertIsNotNone(self.mock_resolver.get_window_by_hwnd(1001))


if __name__ == "__main__":
    unittest.main()
