# The ARC installer

`ARC-Setup-<version>.exe` installs ARC for the current Windows user. It needs 64-bit Windows 10 or later. It needs neither Python nor administrator rights.

The installed program is `arc.py` and its modules, packed with PyInstaller. It asks `Run this plan? [y/N]` in the same cases as `arc.py`.

| | |
|---|---|
| Program | `%LOCALAPPDATA%\Programs\ARC` |
| Settings (approved folders, saved sites, window controls), and the history and routines in `history.db` | `%LOCALAPPDATA%\ARC` |
| Shortcuts | "ARC" (the terminal) in the Start menu, with **Ctrl+Alt+K** unless you clear that box, and "ARC Window" |

The shortcut replaces the one that `ARC-Hotkey.ps1` makes. Run that script again to go back to it.

**Update:** run the new installer. Close ARC first, because the installer stops if ARC is open.

**Uninstall:** Windows Settings > Apps > ARC. Your settings, history and routines stay, so a later install starts with the same approved folders. Delete `%LOCALAPPDATA%\ARC` to remove all of them. To delete only the history, type `history clear` in ARC first.

## Not signed yet

The installer has no signing certificate, so Windows SmartScreen can say "Windows protected your PC". Run only an installer you built yourself or took from this repository's own CI run.

## Gemini

The installer contains no API key and doesn't ask for one. ARC reads `GEMINI_API_KEY` from your own Windows settings: search the Start menu for "Edit environment variables for your account" and add it there. Then open ARC with `--live`:

```powershell
& "$env:LOCALAPPDATA\Programs\ARC\ARC.exe" --live
```

Windows stores that variable as plain text in your account, so any program you run can read it.

## Other people's software in it

The installer packs Python, its standard library and the libraries that Python needs. Their licences are in `THIRD-PARTY-LICENSES.txt` in the program folder. `installer/third_party_notices.py` writes that file during the build, and stops the build if a packed library has no known licence.

## Build it

Needs 64-bit Windows, Python 3.12 and Inno Setup 6.7.1. In the ARC folder, in a new virtual environment:

```powershell
pip install --require-hashes -r installer\requirements.txt
python -m PyInstaller --noconfirm ARC.spec
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" installer\ARC.iss
```

The installer appears in `dist\`, which git ignores. The version number is in `arc.py` and at the top of `installer\ARC.iss`, and a test checks that they match. Type `version` in ARC to see it.

## The window

`ARC-Window.exe` is the same program without a console, and opens the window of `arc.py --window`.

PyInstaller normally sets `TCL_LIBRARY` and `TK_LIBRARY` for good in a program that uses Tk. Every program that ARC opens would inherit them, and other Tk programs would break. `ARC.spec` leaves that step out, and `arc_window.start_tk` sets them only while Tk starts. A test builds a small program with `ARC.spec` and checks what a program that it opens gets.

## Make a release

Start the `draft release` workflow on `main` (Actions > draft release > Run workflow). It takes the installer that the `tests` workflow built and tested for that commit, and makes a draft release with its SHA-256 and the text of [`RELEASE_NOTES.md`](RELEASE_NOTES.md). It stops if those tests have not passed or if the version was used before. A draft is visible only to people who can write to this repository. Read it, then publish it by hand.

## What CI checks

Every GitHub action is pinned to one commit, every Python build tool to a hash, and Inno Setup is compared with a known hash before it builds anything.

The `installer-windows` job builds the installer, installs it on a new GitHub Windows machine, runs `tests_live/test_installer.py`, then runs the target workflows of [`WORKFLOW_SPEC.md`](WORKFLOW_SPEC.md) in the installed program, and uses the installed window with the keyboard. The tested file is attached to the run for 14 days.

It can't show:

- how SmartScreen or another antivirus treats a downloaded copy
- the installer's own windows, because CI installs silently
- a Windows 10 or 11 home computer, an account without administrator rights, or Windows on ARM. The CI machine is Windows Server with an administrator account and many developer tools
- that the keyboard shortcut works right after installing. CI only checks that Windows stored it
