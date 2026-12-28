# ARC agent rules

Shared rules for every AI agent working in this repository: Google Antigravity
(reads this file natively as an always-on workspace rule) and Claude Code (reads it
through `CLAUDE.md`). Keep this file under ~8 KB; it is loaded on every request.

## What ARC is

ARC (Action & Reasoning Core) turns natural-language goals into authorized,
verified actions on a Windows desktop. Pipeline:

`arc.py` CLI (or its window, `arc_window.py`) -> `arc_engine.ArcEngine` -> `chain_parser` -> `intent_parser` /
`gemini_reasoner` -> `context_resolver` -> `planner` -> `plan_validator` ->
`execution_engine.ExecutionEngine` (Phase 1 whole-chain prevalidation, `permission.py`
approval prompt, Phase 2 per-action revalidation + dispatch) -> `actions.*Action` -> `executor` /
`app_closer` / `window_resolver` (`MockWindowResolver`) / `windows_resolver`
(`WindowsApiResolver`, ctypes Win32) -> `observer` -> `verifier` -> `models.ExecutionResult`.

Security-critical files (treat every change as an audit target): `execution_engine.py`,
`actions.py`, `executor.py`, `close_authorization.py`, `app_resolver.py`,
`windows_resolver.py`, `permission.py`, `arc_engine.py`, `intent_parser.py`, `context_resolver.py`, `models.py`,
`offered_replies.py`, `goal_planner.py`, `reasoning_transport.py`, `file_access.py`, `file_actions.py` (docs/FILE_ACTIONS_DESIGN.md), `web_resolver.py`, `web_command_parser.py`,
`saved_sites.py` (docs/BROWSER_ACTIONS_DESIGN.md), `execution_memory.py`, `recovery.py`, `arc_window.py`.

## Non-negotiable engineering principles

1. **Security before capability.** No new desktop/file/browser capability while an
   audit has open HIGH or MEDIUM findings.
2. **Fail closed.** If an action cannot be shown to be valid, authorized and aimed at
   the intended target, reject it. Never guess, never pick the first match.
3. **Whole-chain prevalidation.** Validate and authorize every step of a chain before
   the first side effect.
4. **Per-action revalidation.** Re-check target identity (HWND, PID, executable
   identity, resolved path) immediately before dispatch.
5. **Allowlists over denylists.** Prefer "target must resolve to a known app/window"
   over growing regex lists of forbidden phrasings.
6. **Explicit authorization.** Native actions stay opt-in (`allow_*=False` by default).
   Never weaken authorization, freeze checks or `allow_test_doubles=False` to make a
   test or demo pass. Never infer test mode from pytest, env vars or object shape.
7. **Honest results.** Keep `SUCCESS`, `PARTIAL`, `NOT_VERIFIED`, `FAILED` and rejected
   distinct. A command issued is not an outcome verified. No invented rollback.
8. **Preserve architecture.** Read the existing classes, call paths and tests before
   adding code. No parallel implementations or duplicate abstractions.
9. **Document limits.** Python private attributes are not isolation; Win32
   revalidate-then-act is not atomic. Say so in docstrings and reports.

## Testing

- Run: `python -m pytest -q` from the repo root (`pytest.ini` sets `testpaths = tests`).
  Root-level `test_*.py` and `gate5*_test.py` are manual scripts: never run them in
  automation, they launch real apps.
- `tests_live/` holds real-desktop tests (they open apps, a browser and
  files, and change ARC's settings). Only the CI job
  `pytest-windows-live` on the disposable windows-latest runner runs them; never run
  them on a personal machine without the owner's consent.
- The suite targets Windows. On Linux, `windows_resolver` fails at construction
  (`ctypes.WINFUNCTYPE`) and resolver tests need real Windows apps, so a Linux run is
  partial evidence only. CI on `windows-latest` (`.github/workflows/tests.yml`) is the
  reference run.
- Every security fix ships with adversarial tests: forged/duck-typed objects, field
  mutation between Phase 1 and Phase 2, malformed properties, direct `.execute()`
  bypass, multi-step chains with a bad later step (assert zero side effects), resolver
  exceptions mid-chain (assert prior results and trace survive).
- Prefer adding tests to the existing component test file over a new
  `test_unit_<milestone>.py` file. New milestone files are acceptable only for
  audit-probe regressions, named for the behaviour, not just the milestone.
- Report exact counts: passed, failed, skipped, subtests, warnings. A green suite is
  not proof of security; map tests to the threat model.

## Git rules

- `main` is the integration branch. Work happens on one branch per milestone:
  `feat/<milestone>-<slug>`, `fix/<milestone>-<slug>`, or `claude/<slug>` for Claude.
- Commit only when the owner has authorized it for the current milestone. Once
  authorized, commit at a green checkpoint with a message `<type>(<milestone>): <summary>`.
- Never, without explicit per-operation authorization from the owner: push to `main`,
  force-push, `reset`, `stash`, `clean`, `checkout` over a dirty tree, revert, rebase,
  or delete files. Never assume uncommitted or untracked files are disposable.
- Never commit secrets (`GEMINI_API_KEY`, `.env`), build output (`ARC_Distribution/`,
  `dist/`, `build/`) or caches.
- Uncommitted work is invisible to every other agent and reviewer. A milestone is not
  ready for review until its changes are pushed to its branch.

## Milestone handoff between Antigravity and Claude

Roles: **Antigravity implements** in the local Windows checkout. **Claude reviews**
from GitHub (architecture, adversarial audit, next prompt). Either may write code if
the owner assigns it, but the implementer of a milestone never audits it.

1. **Plan.** The owner (with Claude) writes the milestone scope: findings to fix,
   invariants, acceptance tests, forbidden operations.
2. **Implement (Antigravity).** Inspect the real repo first. Minimal targeted change.
   Run targeted tests, then the full suite.
3. **Checkpoint.** Commit and push to the milestone branch (once authorized). Open or
   update a PR against `main`.
4. **Report.** Put the implementation report in the PR description (template below).
5. **Audit (Claude).** Check out the PR branch, reproduce tests, run adversarial probes,
   review the diff. Verdict PASS / CONDITIONAL PASS / FAIL with findings as
   CRITICAL / HIGH / MEDIUM / LOW / INFO, posted on the PR.
6. **Loop.** Any open HIGH or MEDIUM -> next remediation milestone on the same branch.
   PASS -> owner merges to `main`.

Always label evidence as **reported** (an agent said so) or **reproduced** (re-run
independently). Never present one as the other.

### Implementation report template

```
Milestone: <id>   Branch: <name>   HEAD: <sha>
Problem / root cause:
Files, classes, functions changed:
Design decisions:
New tests (name -> threat covered):
Targeted run: <N passed, N failed, N skipped, N subtests, warnings>
Full run:     <same>
Known limitations / residual risk:
Git: staged/modified/untracked counts; no unauthorized git operations performed.
```

## Do not

- Expand features while an audit is open.
- Describe ARC as production-ready, fully autonomous, or secure against code
  running in the same Python process.
- Touch `ARC_Distribution/` or `arc-v2-ui/` unless the milestone is about them.
- Hardcode personal machine paths or API keys.
