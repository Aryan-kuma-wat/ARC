"""
ARC Execution-Pipeline Close Authorization Boundary (Milestone M5D.27 / Hardened M5D.28).

Threat model (explicitly bounded):
- This is an in-process execution-pipeline boundary protecting against accidental,
  direct, forged, replayed, cross-thread, inherited-ContextVar, or unvalidated
  close invocations across AppCloseAction, WindowCloseAction, and AppCloser.
- It is NOT an OS/hardware sandbox against privileged malicious Python code running
  in the same interpreter with arbitrary access to private module internals or
  sys.modules / ctypes.

Hardening guarantees (M5D.28):
- Grant issuance is restricted to registered ExecutionEngine instances operating
  inside an authorized, validated ExecutionEngine.execute_plan() close step.
- Holding an ExecutionEngine(allow_close=True) instance or spoofing boolean/dict
  attributes cannot obtain a grant via authorize_close_execution() directly.
- Each grant binds grant_id, action_name, id(action), normalized target,
  permission_key='close', engine_id, thread_id, and nonce via HMAC-SHA256.
- State transitions (action -> closer -> safe -> dispatch -> revoked) execute
  atomically under a threading.Lock so grants cannot be replayed concurrently
  across inherited ContextVars or threads.
"""

from contextlib import contextmanager
import contextvars
from dataclasses import dataclass
import hashlib
import hmac
import os
import secrets
import threading
from typing import Any, Callable, Dict, Iterator, Optional, Set, Tuple, TypeVar
import weakref


_ISSUER_SECRET: bytes = secrets.token_bytes(32)
# RLock: weakref finalizers (engine secret cleanup) can run during GC inside a
# critical section of the same thread; a plain Lock self-deadlocks there.
_LOCK = threading.RLock()
_DISPATCH_LOCK = threading.RLock()
_T = TypeVar("_T")
_REGISTERED_ENGINE_SECRETS: Dict[int, bytes] = {}
_REVOKED_GRANT_IDS: Set[str] = set()
_GRANT_AUDIT_COUNTERS: Dict[str, int] = {
    "issued": 0,
    "consumed": 0,
    "revoked": 0,
}


def get_grant_audit_counters() -> Dict[str, int]:
    """Return a point-in-time snapshot of grant issuance, dispatch consumption, and revocation counts."""
    with _LOCK:
        return dict(_GRANT_AUDIT_COUNTERS)


@dataclass(frozen=True)
class _CloseExecutionGrant:
    """Immutable execution-scoped grant issued inside ExecutionEngine.execute_plan()."""

    grant_id: str
    action_name: str
    action_id: int
    target: str
    permission_key: str
    engine_id: int
    thread_id: int
    nonce: str
    signature: str


@dataclass
class _GrantState:
    """Thread-safe mutable lifecycle state for an issued close execution grant."""

    grant: _CloseExecutionGrant
    engine_ref: Optional[weakref.ReferenceType] = None
    action_entered: bool = False
    closer_entered: bool = False
    safe_entered: bool = False
    dispatch_consumed: bool = False
    revoked: bool = False


_ACTIVE_GRANTS: Dict[str, _GrantState] = {}

_ACTIVE_CLOSE_GRANT: contextvars.ContextVar[Optional[_CloseExecutionGrant]] = (
    contextvars.ContextVar("_ACTIVE_CLOSE_GRANT", default=None)
)

_ACTIVE_ISSUANCE_PROOF: contextvars.ContextVar[Optional[Tuple[int, int, str]]] = (
    contextvars.ContextVar("_ACTIVE_ISSUANCE_PROOF", default=None)
)


def is_development_freeze_active() -> bool:
    """Return True whenever the ANTIGRAVITY_AGENT development freeze is active."""
    return os.environ.get("ANTIGRAVITY_AGENT") is not None


def is_close_dispatch_frozen() -> bool:
    """
    Atomically check under _LOCK whether development freeze is active, or whether an
    active close-grant context is revoked/expired or bound to a frozen controller_mode engine.
    Returns False when no active grant context exists and ANTIGRAVITY_AGENT is unset.
    """
    grant = _ACTIVE_CLOSE_GRANT.get()
    with _LOCK:
        if is_development_freeze_active():
            return True
        if grant is None:
            return False
        if not isinstance(grant, _CloseExecutionGrant) or not grant.grant_id:
            return True
        if grant.grant_id in _REVOKED_GRANT_IDS:
            return True
        state = _ACTIVE_GRANTS.get(grant.grant_id)
        if state is None or state.grant != grant or state.revoked:
            return True
        eng_obj = state.engine_ref() if state.engine_ref is not None else None
        if eng_obj is not None and bool(getattr(eng_obj, "controller_mode", False)):
            return True
        return False


def revoke_close_grant(grant_id: Optional[str] = None) -> bool:
    """
    Atomically revoke an active close execution grant (by ID or active ContextVar).
    Returns True if an unrevoked active grant was transitioned to revoked, False otherwise.
    """
    target_id = grant_id
    if target_id is None:
        active = _ACTIVE_CLOSE_GRANT.get()
        if isinstance(active, _CloseExecutionGrant):
            target_id = active.grant_id
    if not isinstance(target_id, str) or not target_id:
        return False
    with _LOCK:
        if target_id in _REVOKED_GRANT_IDS:
            return False
        state = _ACTIVE_GRANTS.pop(target_id, None)
        if state is not None:
            state.revoked = True
            state.dispatch_consumed = True
        _REVOKED_GRANT_IDS.add(target_id)
        _GRANT_AUDIT_COUNTERS["revoked"] += 1
        return True


def _normalize_target(target: Optional[str]) -> str:
    if not isinstance(target, str):
        return ""
    return target.strip().lower()


def _sign_grant(
    grant_id: str,
    action_name: str,
    action_id: int,
    target: str,
    permission_key: str,
    engine_id: int,
    thread_id: int,
    nonce: str,
) -> str:
    payload = (
        f"{grant_id}|{action_name}|{action_id}|{target}|{permission_key}|"
        f"{engine_id}|{thread_id}|{nonce}"
    ).encode("utf-8")
    return hmac.new(_ISSUER_SECRET, payload, hashlib.sha256).hexdigest()


def _extract_action_target(action: Any) -> str:
    params = getattr(action, "parameters", None)
    if not isinstance(params, dict):
        return ""
    raw_target = params.get("app_name")
    if raw_target is None:
        raw_target = params.get("target")
    return _normalize_target(raw_target)


def _register_engine_issuer(engine: Any) -> bytes:
    """
    Register an ExecutionEngine instance at initialization time with a private
    per-engine secret cleaned up automatically on GC.
    """
    eng_id = id(engine)
    secret = secrets.token_bytes(32)
    with _LOCK:
        _REGISTERED_ENGINE_SECRETS[eng_id] = secret

    def _cleanup(eid: int = eng_id, sec: bytes = secret) -> None:
        with _LOCK:
            if _REGISTERED_ENGINE_SECRETS.get(eid) == sec:
                _REGISTERED_ENGINE_SECRETS.pop(eid, None)

    weakref.finalize(engine, _cleanup)
    return secret


def verify_close_authorization(
    action_name: Optional[str] = None,
    target: Optional[str] = None,
    *,
    action_obj: Any = None,
    stage: str = "verify",
) -> Tuple[bool, str]:
    """
    Verify an active, thread-bound, authentic close authorization grant and
    atomically transition its single-use consumption stage.

    Stages:
    - "action": single entry into AppCloseAction.execute()
    - "closer": single entry into AppCloser.close_app()
    - "safe": single entry into AppCloser._close_app_window_safe()
    - "dispatch": single terminal destructive dispatch (Alt+F4, taskkill, or WindowCloseAction -> close_window)
    - "verify": read-only liveness check (requires non-consumed, non-revoked grant on issuing thread)
    """
    if is_development_freeze_active():
        return False, "Close actions are disabled in development mode."

    if stage not in ("action", "closer", "safe", "dispatch", "verify"):
        return False, f"Close execution denied: invalid verification stage '{stage}'."

    grant = _ACTIVE_CLOSE_GRANT.get()
    if grant is None:
        return (
            False,
            "Direct close execution denied: missing ExecutionEngine close authorization context.",
        )

    if not isinstance(grant, _CloseExecutionGrant):
        return (
            False,
            "Close execution denied: invalid close authorization context type.",
        )

    if not isinstance(grant.permission_key, str) or grant.permission_key != "close":
        return (
            False,
            "Close execution denied: authorization context does not grant 'close' capability.",
        )

    if not isinstance(grant.engine_id, int) or isinstance(grant.engine_id, bool) or grant.engine_id <= 0:
        return (
            False,
            "Close execution denied: invalid issuer identity in authorization context.",
        )

    if not isinstance(grant.action_id, int) or isinstance(grant.action_id, bool) or grant.action_id <= 0:
        return (
            False,
            "Close execution denied: invalid action identity in authorization context.",
        )

    if not isinstance(grant.thread_id, int) or isinstance(grant.thread_id, bool) or grant.thread_id <= 0:
        return (
            False,
            "Close execution denied: invalid thread identity in authorization context.",
        )

    expected_sig = _sign_grant(
        grant.grant_id,
        grant.action_name,
        grant.action_id,
        grant.target,
        grant.permission_key,
        grant.engine_id,
        grant.thread_id,
        grant.nonce,
    )
    if not isinstance(grant.signature, str) or not hmac.compare_digest(grant.signature, expected_sig):
        return (
            False,
            "Close execution denied: forged or tampered close authorization context.",
        )

    # Enforce thread isolation (inherited/passed grants cannot execute on another thread)
    current_tid = threading.get_ident()
    if current_tid != grant.thread_id:
        return (
            False,
            "Close execution denied: authorization context is bound to another thread.",
        )

    # Enforce exact action-name binding (no cross-action reuse e.g. WindowClose -> AppClose)
    if action_name is not None:
        if not isinstance(action_name, str) or not action_name.strip():
            return False, "Close execution denied: invalid action name."
        if grant.action_name != action_name:
            return (
                False,
                f"Close execution denied: authorization context for '{grant.action_name}' cannot authorize '{action_name}'.",
            )

    # Enforce exact action instance binding when provided
    if action_obj is not None and id(action_obj) != grant.action_id:
        return (
            False,
            "Close execution denied: authorization context is bound to a different action instance.",
        )

    # Enforce exact non-empty normalized target binding
    if target is not None:
        norm_req = _normalize_target(target)
        if not norm_req or norm_req != grant.target:
            return (
                False,
                f"Close execution denied: authorization target mismatch for '{target}'.",
            )

    # Atomic single-use validation & stage latching
    with _LOCK:
        if not isinstance(grant.grant_id, str) or not grant.grant_id:
            return False, "Close execution denied: invalid grant identifier."

        if grant.grant_id in _REVOKED_GRANT_IDS:
            return (
                False,
                "Close execution denied: authorization grant has already been revoked.",
            )

        state = _ACTIVE_GRANTS.get(grant.grant_id)
        if state is None or state.grant != grant or state.revoked:
            return (
                False,
                "Close execution denied: close authorization context is missing, expired, or revoked.",
            )

        if is_development_freeze_active():
            return False, "Close actions are disabled in development mode."

        eng_obj = state.engine_ref() if state.engine_ref is not None else None
        if eng_obj is not None and bool(getattr(eng_obj, "controller_mode", False)):
            return False, "Close actions are disabled in development mode."

        if state.dispatch_consumed:
            return (
                False,
                "Close execution denied: authorization grant has already been consumed.",
            )

        if grant.action_name == "WindowClose":
            if stage not in ("dispatch", "verify"):
                return (
                    False,
                    f"Close execution denied: invalid transition stage '{stage}' for WindowClose grant.",
                )
            if stage == "dispatch":
                if state.action_entered:
                    return False, "Close execution denied: WindowClose already consumed this grant."
                state.action_entered = True
                state.dispatch_consumed = True
                _GRANT_AUDIT_COUNTERS["consumed"] += 1
        else:
            if stage == "action":
                if state.action_entered or state.closer_entered or state.safe_entered:
                    return False, "Close execution denied: action execution already consumed this grant."
                state.action_entered = True
            elif stage == "closer":
                if not state.action_entered:
                    return False, "Close execution denied: invalid state transition ('closer' requires 'action')."
                if state.closer_entered or state.safe_entered:
                    return False, "Close execution denied: close dispatcher already consumed this grant."
                state.closer_entered = True
            elif stage == "safe":
                if not state.action_entered or not state.closer_entered:
                    return False, "Close execution denied: invalid state transition ('safe' requires 'action' and 'closer')."
                if state.safe_entered:
                    return False, "Close execution denied: window-safe close already consumed this grant."
                state.safe_entered = True
            elif stage == "dispatch":
                if not state.action_entered or not state.closer_entered:
                    return False, "Close execution denied: invalid state transition ('dispatch' requires 'action' and 'closer')."
                state.dispatch_consumed = True
                _GRANT_AUDIT_COUNTERS["consumed"] += 1
            # stage == "verify": checks non-revoked, non-consumed liveness without latching

    return True, "Close execution authorized."


@contextmanager
def authorize_close_execution(
    engine: Any,
    action: Any,
    *,
    plan: Any = None,
    _engine_secret: Optional[bytes] = None,
    _action_validated: bool = False,
) -> Iterator[Optional[_CloseExecutionGrant]]:
    """
    Restricted execution-pipeline grant issuer.

    Fails closed (PermissionError) if invoked outside an authorized, validated
    ExecutionEngine.execute_plan() step, even when the caller holds an
    ExecutionEngine(allow_close=True) instance.
    """
    if is_development_freeze_active() or bool(getattr(engine, "controller_mode", False)):
        raise PermissionError("Close actions are disabled in development mode.")

    if engine is None or action is None or plan is None or _action_validated is not True:
        raise PermissionError(
            "Grant issuance is restricted to an authorized, validated ExecutionEngine.execute_plan() step."
        )

    eng_id = id(engine)
    with _LOCK:
        registered_secret = _REGISTERED_ENGINE_SECRETS.get(eng_id)

    if (
        not isinstance(_engine_secret, bytes)
        or registered_secret is None
        or not hmac.compare_digest(_engine_secret, registered_secret)
    ):
        raise PermissionError("Grant issuance denied: unrecognized or forged ExecutionEngine issuer.")

    # Verify active pipeline proof matches this exact engine + action
    proof = _ACTIVE_ISSUANCE_PROOF.get()
    if proof != (eng_id, id(action), str(getattr(action, "name", ""))):
        raise PermissionError(
            "Grant issuance denied: missing active ExecutionEngine.execute_plan() pipeline step proof."
        )

    # Verify plan validity & membership
    if not getattr(plan, "is_valid", False) or not isinstance(getattr(plan, "actions", None), list):
        raise PermissionError("Grant issuance denied: invalid plan context.")
    if not any(step is action for step in plan.actions):
        raise PermissionError("Grant issuance denied: action does not belong to active validated plan.")

    # Verify engine config & explicit authorization
    if not getattr(engine, "_is_config_valid", False) or not getattr(engine, "_has_explicit_config", False):
        raise PermissionError("Explicit engine authorization is required for close actions.")
    perms = getattr(engine, "_permissions", {})
    if not isinstance(perms, dict) or perms.get("close") is not True:
        raise PermissionError("Engine 'close' permission is not explicitly authorized.")

    auth_ok, auth_msg = engine.is_action_authorized(action)
    if not auth_ok:
        raise PermissionError(f"Grant issuance denied: {auth_msg}")

    action_name = str(getattr(action, "name", ""))
    spec_perm = None
    snapshot_lookup = getattr(engine, "_lookup_capability_spec", None)
    if callable(snapshot_lookup):
        spec = snapshot_lookup(action_name)
    else:
        spec = getattr(getattr(engine, "action_registry", None), "get_spec", lambda _: None)(action_name)
    if spec is not None:
        spec_perm = getattr(spec, "required_permission", None)

    if spec is None or spec_perm != "close":
        raise PermissionError(
            f"Grant issuance denied: '{action_name}' is not an authoritative 'close' capability."
        )

    target = _extract_action_target(action)
    if not target:
        raise PermissionError("Grant issuance denied: close action target cannot be empty.")

    thread_id = threading.get_ident()
    nonce = secrets.token_hex(8)
    grant_id = secrets.token_hex(16)
    action_id = id(action)
    signature = _sign_grant(grant_id, action_name, action_id, target, "close", eng_id, thread_id, nonce)
    grant = _CloseExecutionGrant(
        grant_id=grant_id,
        action_name=action_name,
        action_id=action_id,
        target=target,
        permission_key="close",
        engine_id=eng_id,
        thread_id=thread_id,
        nonce=nonce,
        signature=signature,
    )

    try:
        eng_ref = weakref.ref(engine)
    except TypeError:
        eng_ref = None

    with _LOCK:
        if grant_id in _ACTIVE_GRANTS or grant_id in _REVOKED_GRANT_IDS:
            raise PermissionError("Grant issuance denied: duplicate grant identifier collision.")
        _ACTIVE_GRANTS[grant_id] = _GrantState(grant=grant, engine_ref=eng_ref)
        _GRANT_AUDIT_COUNTERS["issued"] += 1

    token = _ACTIVE_CLOSE_GRANT.set(grant)
    try:
        yield grant
    finally:
        with _LOCK:
            already_revoked = grant_id in _REVOKED_GRANT_IDS
            state = _ACTIVE_GRANTS.pop(grant_id, None)
            if state is not None:
                state.revoked = True
                state.dispatch_consumed = True
            _REVOKED_GRANT_IDS.add(grant_id)
            if not already_revoked:
                _GRANT_AUDIT_COUNTERS["revoked"] += 1
        _ACTIVE_CLOSE_GRANT.reset(token)


def dispatch_close_operation(
    action_name: Optional[str],
    target: Optional[str],
    dispatch_fn: Callable[[], _T],
    *,
    action_obj: Any = None,
    verify_fn: Optional[Callable[..., Tuple[bool, str]]] = None,
) -> Tuple[bool, str, Optional[_T]]:
    """
    Serialize close dispatch under _DISPATCH_LOCK, atomically verify/consume the
    single-use grant at stage='dispatch', and invoke dispatch_fn only if authorized.

    Threat-model note: Under in-process Python semantics, an unsynchronized writer
    mutating os.environ or controller_mode between the final check and an external
    C/OS call cannot be made strictly atomic; holding _DISPATCH_LOCK across
    verification and dispatch serializes competing dispatchers and narrows the window.
    """
    verifier = verify_fn if verify_fn is not None else verify_close_authorization
    with _DISPATCH_LOCK:
        auth_ok, auth_msg = verifier(
            action_name=action_name,
            target=target,
            action_obj=action_obj,
            stage="dispatch",
        )
        if not auth_ok:
            return False, auth_msg, None
        return True, auth_msg, dispatch_fn()
