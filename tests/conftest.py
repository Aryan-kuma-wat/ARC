"""
Pytest configuration and test-only adapters for ARC test suite (M5D.23 / M5D.28).

- Completely removes environment-variable compatibility flags from production code.
- Provides a function-scoped test-only legacy mock adapter strictly for the 11
  historical pre-M5D.21 Gate 5D test files using in-memory MockWindowResolver.
- Production ExecutionEngine, close_authorization, and ArcEngine remain 100%
  fail-closed and free of test compatibility branches or weakened grant paths.
"""

from contextlib import contextmanager
import os
import pytest

import actions as actions_mod
from actions import WindowCloseAction
from close_authorization import is_development_freeze_active
import execution_engine as execution_engine_mod
from execution_engine import ExecutionEngine
from permission import ApprovalDecision, PlanApprover
from window_resolver import MockWindowResolver
from windows_resolver import WindowsApiResolver


# Historical Gate 5D test files written before M5D.21 introduced engine-level authorization.
# Newer security/authorization suites (M5D.19+) and all non-5D tests run against unadapted production policy.
LEGACY_PRE_M5D21_TEST_FILES = frozenset({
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
})


def legacy_mock_authorize(engine: ExecutionEngine, action, orig_is_action_authorized):
    """
    Test-only legacy mock compatibility adapter.
    Permits unconfigured ExecutionEngine authorization ONLY when:
      1. Engine configuration is valid (_is_config_valid is True)
      2. No explicit authorization configuration was supplied (not _has_explicit_config)
      3. Action name maps cleanly in ActionRegistry (unknown actions still fail closed)
      4. Active resolver is a MockWindowResolver instance and NOT WindowsApiResolver
    """
    allowed, msg = orig_is_action_authorized(engine, action)
    if allowed:
        return True, msg

    if not getattr(engine, "_is_config_valid", False):
        return allowed, msg

    if getattr(engine, "_has_explicit_config", False):
        return allowed, msg

    if action is None or not hasattr(action, "name"):
        return allowed, msg

    action_name = str(action.name)
    perm_key = engine.action_registry.get_permission_key_for_action(action_name)
    if not perm_key:
        return allowed, msg

    resolver = getattr(engine, "window_resolver", None) or getattr(action, "window_resolver", None)
    if (
        resolver is not None
        and isinstance(resolver, MockWindowResolver)
        and not isinstance(resolver, WindowsApiResolver)
    ):
        return True, f"Action '{action_name}' authorized by test-only legacy mock adapter."

    return allowed, msg


# Files that test the permission prompt itself run against the production default (deny).
PERMISSION_PROMPT_TEST_FILES = frozenset({"test_permission_prompt.py"})


class ApproveEveryPlan(PlanApprover):
    """Test-only stand-in for a user who says yes."""

    def decide(self, request):
        return ApprovalDecision.APPROVED


@pytest.fixture(autouse=True)
def approve_plans_by_default(request, monkeypatch):
    """
    M10: production denies when no approver is configured. Tests written for other behaviour build engines
    without one, so for those files only the default approver says yes. An approver passed explicitly is
    always used, and no production code knows about this.
    """
    if os.path.basename(str(getattr(request, "path", ""))) not in PERMISSION_PROMPT_TEST_FILES:
        monkeypatch.setattr(execution_engine_mod, "default_plan_approver", ApproveEveryPlan)


@pytest.fixture(autouse=True)
def restore_antigravity_agent_env():
    """
    Preserve and restore ANTIGRAVITY_AGENT around every test function without modifying
    its initial value on entry.
    """
    had_var = "ANTIGRAVITY_AGENT" in os.environ
    orig_agy = os.environ.get("ANTIGRAVITY_AGENT")
    try:
        yield
    finally:
        if had_var and orig_agy is not None:
            os.environ["ANTIGRAVITY_AGENT"] = orig_agy
        else:
            os.environ.pop("ANTIGRAVITY_AGENT", None)


@pytest.fixture(autouse=True)
def legacy_mock_test_adapter(request, monkeypatch):
    """
    Function-scoped test-only adapter for historical pre-M5D.21 mock tests.
    Automatically reverts via monkeypatch after each test function (zero cross-test leakage).
    """
    test_filename = os.path.basename(str(getattr(request, "path", "")))
    if test_filename not in LEGACY_PRE_M5D21_TEST_FILES:
        return

    orig_fn = ExecutionEngine.is_action_authorized
    orig_win_close_exec = WindowCloseAction.execute
    orig_actions_verify = actions_mod.verify_close_authorization
    orig_exec_plan = ExecutionEngine.execute_plan

    def _adapted_is_action_authorized(self, action):
        return legacy_mock_authorize(self, action, orig_fn)

    def _adapted_win_close_execute(self):
        resolver = getattr(self, "window_resolver", None)
        if (
            not is_development_freeze_active()
            and resolver is not None
            and isinstance(resolver, MockWindowResolver)
            and not isinstance(resolver, WindowsApiResolver)
        ):
            def _legacy_mock_verify(action_name=None, target=None, **kwargs):
                if is_development_freeze_active():
                    return False, "Close actions are disabled in development mode."
                if kwargs.get("action_obj") is self and action_name == "WindowClose":
                    return True, "Legacy mock WindowCloseAction verified."
                return orig_actions_verify(action_name=action_name, target=target, **kwargs)

            prev = actions_mod.verify_close_authorization
            actions_mod.verify_close_authorization = _legacy_mock_verify
            try:
                return orig_win_close_exec(self)
            finally:
                actions_mod.verify_close_authorization = prev
        return orig_win_close_exec(self)

    def _adapted_execute_plan(self, plan):
        resolver = getattr(self, "window_resolver", None)
        if (
            not is_development_freeze_active()
            and not bool(getattr(self, "controller_mode", False))
            and getattr(self, "_is_config_valid", False)
            and not getattr(self, "_has_explicit_config", False)
            and resolver is not None
            and isinstance(resolver, MockWindowResolver)
            and not isinstance(resolver, WindowsApiResolver)
        ):
            proxy = ExecutionEngine(
                observer=self.observer,
                verifier=self.verifier,
                trace_logger=self.trace_logger,
                window_resolver=resolver,
                action_registry=self.action_registry,
                allow_focus=True,
                allow_minimize=True,
                allow_maximize=True,
                allow_restore=True,
                allow_close=True,
                allow_move=True,
                allow_resize=True,
                controller_mode=False,
            )
            return orig_exec_plan(proxy, plan)
        return orig_exec_plan(self, plan)

    monkeypatch.setattr(ExecutionEngine, "is_action_authorized", _adapted_is_action_authorized)
    monkeypatch.setattr(WindowCloseAction, "execute", _adapted_win_close_execute)
    monkeypatch.setattr(ExecutionEngine, "execute_plan", _adapted_execute_plan)


@pytest.fixture(autouse=True)
def _own_history_file(tmp_path_factory, monkeypatch):
    """arc.main() in a test must never read or write the history of the person who runs the tests."""
    folder = tmp_path_factory.getbasetemp() / "arc_history"
    monkeypatch.setattr("execution_memory.settings_dir", lambda: str(folder))
