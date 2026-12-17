# ARC v1 roadmap (Dec 2026 to Apr 2027)

Status: proposed 2026-12-17, baseline `main` at `19c97df` (M8.4). Owner approval required for every merge.
Labels: **[F]** fact checked in the repo, **[E]** estimate or assumption.

## Targets

| Date | Gate | Definition of done |
|---|---|---|
| **2027-02-28** | **Phase 1: usable daily** | Natural-language goal -> LLM planner -> existing verified executor; 8-10 reliable workflows (apps, files/folders, basic browser); permission prompt plus "what I did" report; simple CLI or tray UI. |
| **2027-04-30** | **v1 wrap-up** | Packaged Windows installer, README and architecture docs, final test and audit pass, demo video. |

## Where we start [F]

- Pipeline: `arc.py` -> `ArcEngine` -> chain/intent parsing -> `GeminiReasoner` (only for keyword-triggered "abstract" goals, `gemini_reasoner.py:567`) -> deterministic `Planner.create_plan` -> `plan_validator` -> `ExecutionEngine` (Phase 1 whole-chain prevalidation, Phase 2 revalidate + dispatch) -> observer/verifier.
- Actions: app launch/close, file open, web open, create-file prepare, 7 window actions (focus, minimize, maximize, restore, close, move, resize). No file move/copy/rename, no folder creation, no in-page browser control.
- Reporting: human-readable reports and JSON trace export (M7). Multi-step honest outcomes and "close it" binding (M8 to M8.4).
- Tests: ~1,546 test functions in 80 files under `tests/`; `windows-latest` CI plus an opt-in live lane (`tests_live/`).
- Last audit (M8.4): 0 HIGH, 0 MEDIUM, 1 LOW, 3 INFO.
- Packaging seeds: `ARC.spec` (PyInstaller), AutoHotkey hotkey scripts. `arc-v2-ui/` (Electron) is frozen.

## Policy

- Hardening is capped: only HIGH and MEDIUM findings block a milestone. LOW findings go to a batch fixed in the April hardening window (W17).
- No new capability while a HIGH or MEDIUM is open (AGENTS.md rule 1 still holds).
- The LLM **proposes**; it never executes. Every LLM plan becomes typed `Intent`s checked against `ActionRegistry` and goes through the same `plan_validator` and two-phase engine as today. Schema-invalid output is rejected, not repaired by guessing.
- Planner work starts by **2027-01-04**.

## M6.9 executor-roots decision: finish this week

[F] The old WIP branch (`claude/m69-phase1-executor-roots`, 78 failing tests) is superseded. M6.9 was redone on current `main` as [PR 21](https://github.com/Aryan-kuma-wat/ARC/pull/21) (`claude/m69-launch-path-prevalidation`, +283/-7, fixtures fixed through one helper) and is in audit. Its finding, audit D1, is LOW and fail-late (the executor still refuses the launch at dispatch; earlier chain steps may already have run).
**Recommendation:** land PR 21 in W0 if the audit has no HIGH/MEDIUM; otherwise one remediation pass in W1, then stop. Do not let it push the planner start past 2027-01-04. Delete the old WIP branch only with owner approval.

## Weekly milestones

Weeks run Monday to Sunday. [E] Dec 21 to Jan 3 assumes reduced capacity (holidays); W1-W2 are sized for that.

### Phase 1 (to 2027-02-28)

| Wk | Dates | Milestone | Acceptance criteria |
|---|---|---|---|
| W0 | Dec 17-20 | M6.9 + roadmap | PR 21 audited (0 HIGH/MEDIUM) and merged on approval; roadmap merged on approval; LOW batch list created (M8.4 LOW-1). |
| W1 | Dec 21-27 | Workflow spec (+ M6.9 remediation if needed) | Any PR 21 HIGH/MEDIUM closed first (max 2 days). 8-10 target workflows written as example goals with expected plan and expected verified result; each marked existing-action or needs-new-action. |
| W2 | Dec 28-Jan 3 | Planner design | Design doc: plan JSON schema generated from `ActionRegistry`, prompt contract, reject rules, deterministic fast path kept. Reviewed by Claude before code. |
| W3 | Jan 4-10 | **M9 LLM planner core** | Goal -> LLM -> schema-validated `Intent` list -> existing `plan_validator`. Malformed, unknown-action and extra-field outputs rejected (adversarial tests). Transport mocked in `tests/`. |
| W4 | Jan 11-17 | M9.1 Planner in the engine | LLM path replaces the keyword trigger for non-trivial goals; deterministic parser stays first for exact commands. Whole-chain prevalidation and zero-side-effect-on-reject tests pass through the LLM path. Audit. |
| W5 | Jan 18-24 | M9.2 Planner eval set | 50+ recorded goals with expected plans; harness reports exact-match and reject rates. Gate: [E] >=85% correct plan or safe reject, 0 unsafe plans accepted. |
| W6 | Jan 25-31 | **M10 Permission prompt** | Before Phase 2, user sees the full validated plan and approves/denies; deny means zero side effects (test). Non-interactive mode denies by default. |
| W7 | Feb 1-7 | M11 File/folder actions | Create folder, move, rename, copy inside user-approved roots only; no delete. Path revalidation before dispatch, overwrite refused. Adversarial tests (traversal, links, TOCTOU swap). Audit. |
| W8 | Feb 8-14 | M12 Basic browser workflows | Open URL, web search, open a bookmark/known site in the default browser, composable in chains with app/window steps. No DOM control. |
| W9 | Feb 15-21 | M13 CLI/tray UI + "what I did" | One entry point (CLI REPL or tray with hotkey) shows plan, prompt, and the M7 report in plain language. |
| W10 | Feb 22-28 | **Phase 1 gate** | All 8-10 workflows pass in `tests/` and in the live CI lane where Windows-only; owner uses ARC daily for 3 days with a written log; audit has 0 HIGH/MEDIUM. |

### v1 wrap-up (to 2027-04-30)

| Wk | Dates | Milestone | Acceptance criteria |
|---|---|---|---|
| W11 | Mar 1-7 | Daily-use fixes | Every failure from the W10 log triaged; fixes only, no new actions. |
| W12 | Mar 8-14 | Reliability pass | Each workflow run 20x on the live lane; [E] >=95% verified or honest NOT_VERIFIED, 0 wrong-target actions. |
| W13 | Mar 15-21 | Installer build | PyInstaller build from `ARC.spec` plus installer (Inno Setup or MSIX); installs and uninstalls cleanly on a fresh Windows VM; API key read from user config, never bundled. |
| W14 | Mar 22-28 | Installer hardening | Signed or documented-unsigned build; first-run setup (API key, approved roots); upgrade over previous build works. |
| W15 | Mar 29-Apr 4 | Docs | README rewritten (install, workflows, limits); architecture doc with security boundary and threat model; honest limitations section. |
| W16 | Apr 5-11 | Full audit | Independent audit of everything since M8.4; findings classified. |
| W17 | Apr 12-18 | LOW batch + remediation | Audit HIGH/MEDIUM closed; LOW batch fixed or explicitly deferred with reason. |
| W18 | Apr 19-25 | Demo video | 3-5 min recording of real workflows, including a reject and a permission deny. |
| W19 | Apr 26-30 | **v1 release** | Tagged release, installer attached, CI green, release notes. |

Buffer: none explicit. If a week slips, cut from W14 and W18 first, never from audit weeks.

## Out of scope for v1 (v2)

- In-page browser automation (DOM clicks, forms, logins, scraping).
- File delete, bulk organize, anything irreversible without per-item confirmation.
- Learning from outcomes, memory, personalization.
- Voice input; the frozen Electron UI (`arc-v2-ui/`).
- Arbitrary app UI control (UI Automation, keystroke injection into apps).
- Multi-LLM support, local models, autonomous multi-turn agents.
- macOS/Linux support.
- Email, messaging, calendar or any outward-facing sends.

## Risks (honest)

1. **LLM planner, the biggest unknown.** [E] Quality of goal -> typed plan with a narrow action set is unproven here; the current reasoner only handles keyword-triggered goals. Mitigation: schema-constrained output, eval gate in W5, deterministic fast path. If the W5 gate fails, Phase 1 ships with a smaller workflow set rather than slipping.
2. **Latency and cost of the API call.** [E] Seconds per goal may feel slow for daily use. Mitigation: fast path for exact commands; measure in W5.
3. **Prompt injection via file names or web content.** The LLM sees user-controlled strings. Mitigation: LLM output is only ever a proposal checked by the validator and the permission prompt.
4. **File actions are the first write capability.** Highest security risk in Phase 1. Mitigation: approved roots, no delete, no overwrite, dedicated audit in W7.
5. **Windows-only verification.** Claude audits on Linux; native paths are only exercised in CI and on the owner's machine.
6. **Capacity.** [E] Single developer, final-year student; holidays and exams can cost whole weeks. Cut scope, not audits.
7. **Installer friction.** Unsigned builds trigger SmartScreen; signing costs money. Decide in W14.
