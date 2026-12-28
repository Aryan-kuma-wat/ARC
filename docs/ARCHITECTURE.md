# ARC architecture and threat model

This page says how ARC is built, what it protects against, and what it does not. It describes the code as it is.
Details are in the design documents for [files](FILE_ACTIONS_DESIGN.md), [the browser](BROWSER_ACTIONS_DESIGN.md) and
[the language model](PLANNER_DESIGN.md).

ARC is in active development and not production-ready.

## 1. The path of a command

Every command takes the same path, whether you type it in the terminal, type it in the window, run it as a routine or
let a language model suggest the steps.

```mermaid
graph TD
    U[You type a command] --> S["arc.Session: settings commands are answered here"]
    S --> P["Fixed grammar: phrase_normalizer, chain_parser, intent_parser"]
    P -->|not understood, and --live or --local| M["Language model proposes typed steps"]
    M --> G["Checks that the proposal fits what you typed"]
    P --> R["context_resolver, planner, plan_validator"]
    G --> R
    R --> A["Phase 1: every step of the chain is validated and authorized"]
    A --> Q["Permission prompt: the validated plan, with real paths, addresses and windows"]
    Q -->|yes| B["Phase 2: each step is checked again, then runs"]
    B --> O["observer and verifier: what really happened"]
    O --> T["Report and trace"]
```

If Phase 1 refuses one step, no step runs. If you say no, no step runs. If a step fails in Phase 2, the chain stops and
the report says what was done and what was not. ARC does not undo steps.

| Part | Files |
|---|---|
| Terminal, window, settings commands | `arc.py`, `arc_window.py` |
| Orchestration | `arc_engine.py` |
| Understanding text | `phrase_normalizer.py`, `offered_replies.py`, `chain_parser.py`, `intent_parser.py`, `file_command_parser.py`, `web_command_parser.py`, `context_resolver.py` |
| Language model | `gemini_reasoner.py`, `goal_planner.py`, `reasoning_transport.py` |
| Finding the target | `app_resolver.py`, `file_resolver.py`, `web_resolver.py`, `window_resolver.py`, `windows_resolver.py` |
| Plan, permission, execution | `planner.py`, `action_registry.py`, `plan_validator.py`, `permission.py`, `execution_engine.py`, `close_authorization.py` |
| Acting on the desktop | `actions.py`, `executor.py`, `app_closer.py`, `file_actions.py`, `file_access.py`, `windows_resolver.py` |
| Checking the result | `observer.py`, `verifier.py`, `activity_report.py`, `trace_report.py` |
| Kept between sessions | `file_access.py` (approved folders), `saved_sites.py`, `window_setting.py`, `execution_memory.py` |

## 2. What ARC trusts

| Source | Trust |
|---|---|
| You, at the terminal or window | Trusted. Only you can approve a plan or change a setting |
| Windows, and ARC's own program files | Trusted |
| The language model's answer | Not trusted. It can only suggest |
| File names, window titles, web addresses, app names | Not trusted. They are data, and are shown escaped |
| ARC's settings files and history | Checked when loaded, and they never replace the prompt. See section 5 |
| Other programs running as you | Out of scope. They can do everything that ARC can, without ARC |

**Assets:** your files, unsaved work in open windows, the text you type, your Gemini key, and the truth of ARC's report.

## 3. Rules that hold everywhere

1. **A closed list of actions.** `ActionRegistry` lists every action, and `ExecutionEngine` accepts only those exact
   classes. There is no action that runs a shell command, deletes a file or types keys.
2. **Changing things is opt-in.** `ExecutionEngine` refuses window and file actions unless it was built with the matching
   `allow_*` flag. `arc.py` sets the window flags only after you typed `windows on`. File changes need an approved folder.
3. **No approval, no action.** The prompt is built from the validated steps, not from the words that you or the model
   used. With nobody there to ask, the answer is no. One case skips the question, by the owner's decision: a single app
   or website that you named exactly.
4. **What you approved is what runs.** The plan is locked before the prompt and compared after it. Just before each
   step, ARC checks the target again: the window with its process, the program file, or the file's identity.
5. **Ambiguity is an error.** Two matching windows or apps lead to a refusal, not to a guess.
6. **Results are evidence, not hope.** `SUCCESS` needs a check after the step. Otherwise the result is `PARTIAL`,
   `NOT_VERIFIED`, `FAILED` or `BLOCKED`.

## 4. Threats and defences

| Threat | Defence | Tests |
|---|---|---|
| A misread or vague command | Typed intents, refusal of ambiguous targets, the prompt | `test_unit_intent_parser.py`, `test_phase1_workflows.py` |
| A model that is wrong, or steered by a file name or window title | Closed list of goals, strict answer format, and rules that compare the proposal with your words ([R1 to R10](PLANNER_DESIGN.md#5-reject-rules-all-before-phase-1-zero-side-effects)). It can't suggest file changes or web searches, except in a plan for a [whole goal](PLANNER_DESIGN.md#14-whole-goals-m45), where it only picks steps from a short list and ARC writes them. Its plan always asks | `test_unit_reasoning_input_hardening.py`, `test_unit_gemini_reasoner.py`, `test_goal_planner.py` |
| A bad step hidden late in a chain | The whole chain is checked before step 1 | `test_unit_gate5c13_atomic_preflight.py` |
| Text that fakes or hides a line of the prompt | Values are quoted on one line, invisible and reordering characters are shown as codes, and a value too long to show is refused | `test_permission_prompt.py` |
| A second ARC window uses or brings back a permission that you took away | The settings are read again before every command and every change, and the list of approved folders also just before each file change | `test_window_setting.py`, `test_file_actions.py` |
| An earlier step changes what a later step was checked against | File steps that depend on each other are refused before step 1 | `test_file_actions.py` |
| "Open an app, then act on its window" acts on another window | The window must belong to the process that step 1 started. A Store app's window must be in front, show the app that was opened, and be new. If no new one comes within 5 seconds, the app's only window that is not hidden will do, but never for a step that closes | `test_store_app_windows.py`, `test_permission_prompt.py` |
| "close it" typed in ARC's own window acts on another window | "it" is the one window that ARC's last step opened or used, noted when that step ended, and never one that came later. ARC looks it up again and binds it by handle, process ID, program and title, and checks all four again just before it acts. Several windows, a window that is gone, or a last step without one certain window (a website, a file) are refused. That applies only if the window in front is certain to be ARC's own (by handle or process, never by title); anything else in front is still a conflict. If only the app is known, its name is used, but never for closing. ARC never closes the window it runs in | `test_follow_up_commands.py`, `test_unit_m634_live_foreground_identity.py`, `test_store_app_windows.py` |
| The target changes between the prompt and the action | Locked plan, second check of the identity just before the action | `test_unit_gate5d19_target_identity_revalidation.py` |
| The wrong window closes | Closing needs a single-use grant, bound to one step of one engine. Each window gets `WM_CLOSE`, the usual request to close, so an app can still ask about unsaved work. No keys are sent | `test_unit_gate5d27_direct_close_boundary.py`, `test_store_app_windows.py` |
| A fake program under a known name | A program must be in a trusted install folder, shortcuts are followed to the program that they start, and links are refused | `test_unit_execution_boundary.py` |
| A fake Windows tool in the current folder | ARC starts its Windows tools by their full path | `test_unit_execution_boundary.py` |
| Harmful code in a package that ARC depends on | There is none: ARC uses only Python's standard library. The installed program also holds Python, Tcl/Tk and PyInstaller's starter | `test_unit_execution_boundary.py` |
| Leaving an approved folder with `..`, a link or a short name | Strict path reading, and a check of the real path | `test_file_actions.py` |
| Overwriting or losing a file | Windows refuses an existing target. There is no delete action | `test_file_actions.py` |
| An address that is not what it seems | Only `http` and `https`, no user names in addresses, and the prompt shows the real host | `test_web_actions.py` |
| A program that ARC started writes into ARC's terminal | It gets its own console and no access to ARC's input or output | `test_unit_execution_boundary.py` |
| Claiming a success that did not happen | The report comes from the observer. The live tests check it by other means | `test_unit_m62_truthful_verification.py`, `tests_live/` |

## 5. Data and network

ARC keeps its settings in `%LOCALAPPDATA%\ARC`. Nothing there is encrypted.

| File | Holds | If another program changes it |
|---|---|---|
| `approved_folders.json` | Folders where ARC may change files | Protected places are refused again on loading. The prompt shows the full path of every change |
| `saved_sites.json` | Your names for websites | Addresses are checked again. `open <name>` shows the real address |
| `window_controls.json` | Whether `windows on` is set | Every window action still asks |
| `history.db` | Routines, and the history if you turned it on | A record gives no permission. A routine always asks |

`reasoning_transport.py` is the only file that makes network connections:

- Without `--live` or `--local`: none.
- With `--live`: a command that the fixed grammar can't handle goes to Google's Gemini service over HTTPS. If the
  command refers to something earlier ("it", "that file"), the matching name goes along: the last app, browser, file or
  website, or the active app. Of a file only its own name is sent, and of an
  address only the site. The history, file contents and environment variables are not sent. The key goes only in the
  request's header.
- A whole goal sends the goal, the names of approved folders, which words of the goal are in file names, and why a first
  answer could not be used, never a path or a file name.
- With `--local`: the same text goes to Ollama at `127.0.0.1`. Ollama's cloud models are refused.

Websites that ARC opens are loaded by your browser, not by ARC.

## 6. Limits

These are known and accepted. The prompt is the last defence for most of them.

- **ARC is not a sandbox.** Code in the same Python process can call its functions, read its key and skip the prompt.
  Private names in Python are a convention, not isolation.
- **Another program running as you can interfere.** It can send clicks or keys to ARC, cover the prompt, change the
  settings files or edit the history.
- **A program that ARC starts can still reach ARC's terminal on purpose** (`AttachConsole`). It could then write a line
  that looks like ARC's.
- **Check and action are two steps.** Another program could change a window or a file in the short time between them.
- **Two open ARC windows share the settings.** `windows off` in one reaches the other at its next command. A plan that is
  already on the other's screen can still be approved.
- **ARC approves a path or an address, not its content.** A document can change after you said yes, and a website can
  redirect.
- **Opening is not limited to approved folders.** Only changes are. Documents open in the program that Windows has set
  for them, and that program's own weaknesses are outside ARC.
- **The prompt works only if you read it.** A wrong but allowed plan, such as the right action on the wrong file, is
  stopped by you and not by ARC.
- **Trust in installed programs.** Trusted folders include some in your own profile, because apps such as Chrome and VS
  Code install there. Another program could put a file there too.
- **Websites are at best `PARTIAL`.** ARC sees that a browser started, not which page it shows.
- **Programs that run as administrator** are out of ARC's reach: Windows doesn't let an ordinary program control their
  windows.
- **The installer is not signed.** Windows can't tell who made it.
- **What the tests don't show.** The Windows CI runner is a clean Windows Server. The Store versions of Notepad and
  Calculator and unusual setups are seen only in daily use. Models are scored on 67 cases written for ARC
  (`eval/README.md`), which is not a measure of everyday wording.

## 7. Adding a capability

1. Add the action class and its entry in `ActionRegistry`, with an `allow_*` flag if it changes anything.
2. Resolve the target to one exact thing, and refuse if there are none or several.
3. Add its prompt text in `permission.py`, built from the resolved target.
4. Check the target again just before the action, and add an observer and verifier check for the result.
5. Keep it out of the model's list until there is a rule that ties the proposal to the user's own words.
6. Add tests for a changed target, a forged action, a bad later step in a chain, and a denied prompt.
7. Add a row to section 4, and get an independent audit before merging.
