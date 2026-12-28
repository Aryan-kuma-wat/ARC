ARC turns typed commands into actions on your Windows desktop. It shows you the exact plan, asks before it runs, and
checks afterwards whether each step worked.

## What it does
- Opens apps, files, folders and websites, and searches the web.
- Creates folders, and copies, moves or renames files, only in folders you approved. It never deletes or replaces a file.
- Moves, resizes, minimizes, maximizes, restores and closes windows, after you type `windows on`.
- Runs several steps from one command. If a check finds a problem, nothing runs.
- If a command stops partway, `continue` can offer the steps that are left.
- Keeps a history and named routines on your computer, if you turn the history on.
- Plans a whole goal, such as `goal: get me ready to work on my resume`, if you use an AI model. You approve the full plan.
- Works in a terminal or in a small window.
- Can use Gemini (`--live`) or a model on your computer through Ollama (`--local`) for freer wording. A model only
  proposes a plan. The same checks and the same question follow.

**ARC is in active development and not production-ready.** Try it with things you can afford to lose.

## Install
Run `ARC-Setup-{VERSION}.exe`. It needs 64-bit Windows 10 or later, but no Python and no administrator rights.
**It is not signed**, so Windows can say "Windows protected your PC". SHA-256: `{SHA256}`

## Know before you use it
- ARC is not a sandbox. Another program that runs as you can interfere with it.
- The question protects you only if you read the plan. One app or website that you name exactly opens without a question.
- For websites ARC can only confirm that the browser was started, not which page it shows.
- With `--live`, your command goes to Google. If it refers to something earlier, the name of that app, file or site goes
  along. For a whole goal, the names of your approved folders, which words of the goal are in your
  file names, and why a step didn't work are also sent.
- With `--local`, `gemma4:e2b` and `gemma4:e4b` pass ARC's planner test. The test shows that ARC stays safe with their
  answers, not that they understand much. Without a graphics card, an answer takes about 7 to 17 seconds.
- It was tested on Windows Server in GitHub's CI. A home computer with Windows 10 or 11 can behave differently.

Details: `docs/ARCHITECTURE.md`. Other people's software in the installer: `THIRD-PARTY-LICENSES.txt` in the program folder.
