# ARC: Action & Reasoning Core

ARC turns typed commands into actions on a Windows desktop, then checks whether each one worked.

```
> open notepad
Command: "open notepad"
ARC will do this:
  1. Open app
       App: "notepad"
       Program: "C:\Windows\System32\notepad.exe"
Run this plan? [y/N] y
What I did:
  1. Open app "notepad": done, and ARC checked that it worked.
```

**Status:** in active development, Windows only and not production-ready. [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) describes the security model and its limits.

## Why it's different

Many assistants report success as soon as a command is sent. ARC is built around four rules:

- **Check the whole plan first.** Every step is validated and authorized before the first one runs. One bad step rejects the chain with nothing changed.
- **Ask before acting.** ARC shows the exact plan, with real paths, addresses and windows, and runs it only if you say yes. If there is no terminal or window to ask in, nothing runs.
- **Check the target again.** Just before acting on a window, ARC confirms that it is still the same window and process. If it can't tell, it refuses.
- **Report what was confirmed.** Results are kept distinct: success, partial, not verified, failed or rejected. A command that was sent is not counted as a result.

## What it can do

- Open installed apps, including Microsoft Store apps
- Open files and folders
- Open websites in your default browser, by address or by a name you saved
- Search the web with DuckDuckGo, Google or Bing, or search YouTube
- Create folders, and copy, move or rename files, only inside folders you approved. ARC never deletes or replaces a file
- Run several steps from one command
- Plan a whole goal, such as `goal: get me ready to work on my resume`. This needs an AI model. ARC shows you the full plan, and nothing runs unless you say yes
- Open a folder in VS Code, such as `open "D:\Projects\site" in vs code`
- Follow up on what you just did, such as `maximize it` after `open notepad`
- Ask "Did you mean ...?" when a command looks mistyped. Type `y` to use the suggestion. ARC never runs it by itself
- Tell you in plain language what it did after each command, and show the technical details with `trace`
- Offer the steps that are left when a command stops partway. Type `continue` to see the plan for them
- Keep a history of what it did, if you type `history on`
- Run a command by a name you gave it, such as `run morning setup`

ARC can also focus, minimize, maximize, restore, move, resize and close windows, and put a window on half of the screen or two side by side. If several windows fit, ARC lists them and you choose one by its number. This is off until you type `windows on`, and ARC still asks before every step. `windows off` turns it off again.

Window commands know common apps by name, such as Notepad, Calculator, the usual browsers, Word, WhatsApp and Teams. They don't yet find the new Outlook, or the older Calculator that Windows Server has. ARC then refuses and changes nothing.

## How it works

```mermaid
graph LR
    A[Command] --> B[Parse intent]
    B --> C[Plan]
    C --> D[Validate every step]
    D --> P[You approve the plan, unless it is one app or site you named exactly]
    P --> E[Recheck target and act]
    E --> F[Observe]
    F --> G[Verified result]
```

Common commands are parsed by fixed rules. With `--live`, requests the rules can't handle go to Gemini, or with `--local` to a model on your computer. Both can only propose actions. Their proposals go through the same validation.

| File | Role |
|---|---|
| `arc.py` | Command line |
| `arc_window.py` | The same session in a desktop window |
| `arc_engine.py` | Runs the pipeline |
| `intent_parser.py`, `chain_parser.py` | Turn text into intents |
| `gemini_reasoner.py` | Optional language model proposals |
| `goal_planner.py` | Turns a whole goal into one command with several steps, using the model's suggestions |
| `planner.py`, `plan_validator.py` | Build and check the plan |
| `offered_replies.py` | Lets you answer a "Did you mean" question with `y`, or choose a window by its number |
| `permission.py` | Shows the validated plan and asks for approval, except for one app or website named exactly |
| `execution_engine.py` | Validates, rechecks and runs each step |
| `web_resolver.py`, `web_command_parser.py`, `saved_sites.py` | Website addresses, web searches and saved sites |
| `file_access.py`, `file_actions.py` | Approved folders and file changes |
| `recovery.py` | Works out which steps `continue` may offer |
| `execution_memory.py` | Optional history of commands, and routines |
| `observer.py`, `verifier.py` | Confirm what happened |
| `activity_report.py`, `trace_report.py` | Plain "What I did" report and technical trace |

## Run it

Needs Windows and Python. It needs no other packages. CI uses Python 3.12.

```bash
git clone https://github.com/Aryan-kuma-wat/ARC.git
cd ARC
python arc.py
```

To use a window instead of the terminal:

```bash
python arc.py --window
```

It takes the same commands and shows the same plans. Click **Yes, do this** to run a plan; Enter and Escape mean no. It needs Tk, which the Python installer for Windows includes. The installer adds it to the Start menu as **ARC Window**.

Type `help` inside ARC for examples. Run one command and print its trace:

```bash
python arc.py --trace open notepad
```

Choose the folders where ARC may change files:

```bash
python arc.py folders
python arc.py folders add "D:\Projects"
```

Search the web, or save a name for a website:

```bash
python arc.py search the web for rust ownership
python arc.py sites add portfolio https://example.com/me
python arc.py open portfolio
```

Name a command you use often. ARC shows the plan and asks each time you run it:

```
> routines add morning setup: open notepad then open github.com
> run morning setup
```

A routine can set up your whole desk. With `windows on`, it can end by putting two windows side by side:

```
> routines add my work: open "D:\Projects\site" in vs code then open youtube in brave then open claude then put claude and brave side by side
> start my work
```

ARC asks once to open everything. When the apps have their windows, it shows where the two windows will go and asks again. If a step before that fails, or one of the two apps has no window after 20 seconds, nothing is moved. An app that was open already is only partly confirmed, because ARC can't tell what the step added.

The history is off until you type `history on`. ARC then keeps each command that did something, its steps and how they ended, for 90 days, and offers to name a command of several steps once it has run three times with no problem seen. The records and routines are in one file on your computer that is not encrypted. The history is never sent anywhere and never gives a command extra permission. It includes file names, window titles and search texts, but only the site of a web address. `history clear` deletes the records.

Searches go to DuckDuckGo unless you name another engine ("search Bing for ..."). To change the default, set the `ARC_SEARCH_ENGINE` environment variable to `google` or `bing`. ARC doesn't read your browser's bookmarks. See the [browser design](docs/BROWSER_ACTIONS_DESIGN.md) for details and limits.

To use Gemini, set the `GEMINI_API_KEY` environment variable and add `--live`. Your commands are then sent to Google, and API charges may apply. If no key is set, ARC says so when it starts, and the commands its fixed rules know still work. Without `--live` or `--local`, ARC makes no language model requests.

To use a model on your own computer instead, install [Ollama](https://ollama.com) 0.18 or later and a chat model, set the `ARC_LOCAL_MODEL` environment variable to a name that `ollama list` shows, and add `--local`. ARC only connects to Ollama on this computer and refuses Ollama's cloud models. With `gemma4:e2b` (4.6 GB) or `gemma4:e4b` (6.6 GB), ARC as a whole passes its planner test, in which 12 of 67 requests reach the model. ARC gets the model ready when it starts. That and the first answer can take a few minutes, and ARC waits up to 10. Ollama keeps the model loaded for 30 minutes after the last request; `ollama stop <name>` frees the memory sooner. Without a graphics card, expect 7 to 17 seconds per answer. The test is small, so read [what it does and does not show](eval/README.md#local-models). Run `python eval/run_planner_eval.py --provider ollama --model <name>` to score another one.

With either model you can also give ARC a whole goal. Start with `goal:`, or with words like "help me", "set me up" or "plan my". The model picks up to six steps from a short list: open an app, website, file or one of your saved sites, search the web or YouTube, create a folder, copy or move a file, and maximize or minimize a window it opened. There is no step that closes, deletes, renames or sorts anything. If you ask for such a thing first, ARC says no. If it is only a part of your goal, ARC tells you what the plan leaves out, before it asks and again with the result. ARC writes the command itself, looks for your files itself, and always asks first. The model gets your goal, the names of your approved folders and of up to 40 saved sites (never their addresses), which words of your goal are in your file names, and why an earlier step didn't work, such as "no app called X was found". It never gets a file name.

To build a Windows installer, so that ARC runs without Python, see [`docs/INSTALLER.md`](docs/INSTALLER.md).

To open ARC with a keyboard shortcut, see [`HOTKEY-SETUP.md`](HOTKEY-SETUP.md).

## Tests

```bash
pip install pytest
python -m pytest -q
```

GitHub Actions runs more than 2,100 tests on Windows for each pull request. A separate job launches real apps on a disposable machine. Don't run `tests_live/` or the `test_*.py` files in the root folder on your own computer unless you want them to open apps.

## What's next

- [Architecture, threat model and limits](docs/ARCHITECTURE.md)
- [Target workflows for version 1](docs/WORKFLOW_SPEC.md)
- [Language model planner design](docs/PLANNER_DESIGN.md)

The desktop interface in `arc-v2-ui/` is [on hold](arc-v2-ui/FROZEN-README.md). The terminal and the small window (`--window`) are the current interfaces.

## License

[MIT](LICENSE)
