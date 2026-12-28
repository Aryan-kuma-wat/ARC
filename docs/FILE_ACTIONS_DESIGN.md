# File and folder actions (W7 / M11)

Status: design for M11, 2026-12-24. Baseline `main` at `f4168e5` (M10 permission prompt).
Labels: **[F]** checked in the repo, **[E]** estimate or assumption, **[D]** owner decision.

This is ARC's first ability to change the owner's files. The rule for every choice below: if ARC cannot show that a
change is the one the user approved, inside a folder the user approved, it does nothing.

## 1. What it does

| Command | Action | Operating system call |
|---|---|---|
| "create a folder called Reports in Documents" | `FolderCreate(path)` | `mkdir`, one level, fails if the name exists |
| "move report.docx from Downloads to Documents/Reports" | `FileMove(source, destination_folder)` | one rename that cannot replace anything |
| "copy report.docx from Downloads to Documents" | `FileCopy(source, destination_folder)` | copy to a new temporary name, then a rename that cannot replace anything |
| "rename notes.txt to notes-2026.txt" | `FileRename(source, new_name)` | same as move, in the same folder |

Since M9.2.2 also "in Documents, create a folder called Reports" and "notes.txt should be called notes-2026.txt". The
comma after the place is dropped before the comma checks, which stay as strict as they were. A second place, a question
or trailing words ("... instead") are not understood, so nothing runs.

Files and folders can be moved and renamed. Only single files can be copied. Move and copy take an existing folder as
the destination and keep the name, so "move a to b" never has two readings.

**Not included:** delete, overwrite, merge, wildcards, folder copy, moving between drives, creating nested folders in
one step, undo.

Every action uses the existing pipeline: `Planner` -> `PlanValidator` -> `ExecutionEngine` Phase 1 -> M10 prompt ->
revalidation -> Phase 2 -> observer -> verifier. There is no second route.

## 2. Approved folders

- The list lives in `%LOCALAPPDATA%\ARC\approved_folders.json` (`~/.config/arc/` elsewhere). `arc.py` reads it at start.
- **Only the person at the terminal can change it.** `folders`, `folders add <path>` and `folders remove <path>` are
  handled in `arc.py` and never reach `ArcEngine`. Adding shows the real path and asks through the M10 console approver,
  so it needs an interactive terminal and an explicit yes.
- **The model can never add one.** There is no goal, action or entity for it, and the model's output only ever becomes
  `Intent`s. The model also cannot propose a file action in M11: the four goals are absent from `PLANNER_GOAL_SPECS`,
  and `ArcEngine` rejects any proposal that contains one. Only words the user typed, read by a fixed grammar, can plan one.
  **M45:** a plan for a whole goal is the one exception ([PLANNER_DESIGN.md](PLANNER_DESIGN.md#14-whole-goals-m45)).
  The M10.1 phrase rules never produce or change a file step.
- First start offers Documents, Downloads and Desktop together, once. **[D]** asked on 2026-12-24; this is the
  recommended option.
- ARC cannot approve: a drive root, a network or device path, a link, or any folder that is, contains or is inside a
  protected place (Windows, Program Files, ProgramData, AppData, ARC's own code, settings and Python). The home folder contains
  AppData, so it cannot be approved as a whole. This protects the list itself and ARC's code from ARC.
- A missing or damaged list means no approved folders. Each saved folder gets the same checks again at every start. One
  that is missing (an unplugged drive), or now leads somewhere else, is left out and reported.
- Two switches must both be on: `allow_files=True` on the engine (off by default, like every native capability) and a
  non-empty list. The engine refuses an action that carries any other list than its own.

## 3. Reading a path

File actions do not use `FileResolver`, which also looks in the current directory, expands variables and searches
**[F]**. They use their own strict reader.

1. Split the text on `/` and `\`. Refuse: empty parts, `.` and `..`, UNC and device prefixes, drive-relative paths
   (`C:x`), a colon anywhere else (alternate data streams), `< > " | ? *`, control characters, names ending in a dot or
   space, and reserved names (`CON`, `NUL`, `COM1`, `LPT1`, with any extension). The same rules apply on every platform.
2. `~` and `%VAR%` are not expanded.
3. A relative path is tried under each approved folder, and its first part may name an approved folder
   ("Documents/Reports"). Exactly one existing match is needed. None or several is a refusal that lists the matches.
4. Every part from the approved folder down is checked with `lstat`. A symlink, junction or other redirecting reparse
   point is a refusal, including the approved folder itself. OneDrive placeholders are allowed: they do not redirect.
5. The result is canonicalized (case, 8.3 short names) and must still be inside the approved folder and outside every
   protected place. Comparison is case-insensitive on Windows.

## 4. Threat model

In scope: a mistaken or ambiguous command, a manipulated model, hostile file names, links planted in an approved folder
(for example from an extracted archive), and files that change while the user reads the prompt.
Out of scope: code already running as the user, or in ARC's Python process. It can change files without ARC.

| Threat | Defence |
|---|---|
| Traversal, UNC, device path, data stream, reserved name | Section 3 step 1 |
| Junction or symlink that leaves the approved folder | Every part is checked, then containment is checked again on the real path |
| Case tricks and short names | Compared after canonicalization |
| Model or file text adds a folder or a file action | No such capability exists for the model; proposals with file goals are rejected. In a whole goal (M45) it can only pick create, copy or move into an approved folder, and the user must approve |
| ARC changes its own code, settings or folder list | Protected places cannot be approved or touched |
| Overwrite, including a file that appears at the last moment | The operating system refuses atomically (`MoveFileExW` without replace, `mkdir`, exclusive create). ARC's own check only gives a better message |
| Item swapped between the prompt and the action | Device, file id, size and time of the source, and device and id of the destination folder, are bound in Phase 1 and compared after the answer and again just before the call |
| Approved plan mutated | Paths and identities are sealed and part of the M10 snapshot |
| A file becomes runnable by renaming ("x.txt" to "x.exe") | The extension may change only to one ARC treats as a document (`SUPPORTED_FILE_EXTENSIONS`), and the prompt warns. The extension is read as Windows reads it, so ".exe" alone counts |
| A copy loses the "downloaded from the internet" mark | `CopyFileExW` keeps it; a plain Python copy would not |
| Moving an approved folder itself, or into itself | Refused |
| The prompt misleads | It shows full real paths for both ends, escaped by `show_text`, built from the sealed fields |

**Remaining gap:** the last check and the operating system call are two steps. A process that swaps a folder for a
junction in between could redirect the change. That needs code running as the user (out of scope). It still cannot
cause an overwrite, and the check afterwards would usually report it.

## 5. Moves between drives

A move to another drive is really a copy plus a delete. ARC has no delete, and a failure halfway could leave two
half-trusted versions. So it is refused in Phase 1 (different device), and again by Windows, because the call does not
allow a copy. The message suggests copying instead.

## 6. Partial failure

| Action | What can be left behind |
|---|---|
| Create, move, rename | Nothing. Each is a single call that happens or does not. |
| Copy | The final name appears only when the copy is complete. If it fails, a file named `<name>.arc-partial-<random>` can remain. ARC names it in the result and does not delete it, because ARC deletes nothing. |
| Chain | Steps run in order and stop at the first failure. Finished steps stay done and are listed. There is no rollback. |

The modules contain no call that deletes or replaces a file, except the one that saves ARC's own folder list. A test
checks that.

A step that needs a folder an earlier step creates ("create a folder called X in Documents and move a.txt to
Documents/X") is refused, because every step must be valid before the first one runs. Type them as two commands.

## 7. Verification

SUCCESS needs evidence read back from disk:

- **Create:** the path is now a real folder. It did not exist before, because `mkdir` would have failed.
- **Move, rename:** the destination is the same file (device and id) and the source name is gone.
- **Copy:** the destination is a different file with identical content, and the source is unchanged.

Anything else is `FAILED`, or `NOT_VERIFIED` when the evidence is missing.

## 8. The prompt

```
Command: "move report.docx from Downloads to Documents/Reports"
ARC will do this:
  1. Move file
       From: "C:\Users\me\Downloads\report.docx"
       To: "C:\Users\me\Documents\Reports\report.docx"
Run this plan? [y/N]
```

## 9. Known limits

- Reading is not limited: "open <file>" still opens files outside the approved folders, as before M11.
- Free phrasing ("tidy my downloads") does not reach these actions. Letting the model propose them needs its own grounding rule.
- A name containing " and " or " then " is split by the chain parser and refused.
- Renaming only the upper or lower case of a name is refused as "already exists".
- Only Windows is a target. Linux runs use the same checks with `renameat2`.
