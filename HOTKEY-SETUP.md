# Open ARC with a keyboard shortcut

Run this once in the ARC folder:

```powershell
powershell -ExecutionPolicy Bypass -File ARC-Hotkey.ps1
```

It adds ARC to the Start menu with the shortcut **Ctrl+Alt+K**. Windows handles the keys, so nothing keeps running in the background. If the keys don't work right away, sign out and in again.

The shortcut uses the Python in ARC's `venv` or `.venv` folder if there is one, otherwise the first Python on your PATH. The last line the script prints says which one it chose.

| To | Do this |
|---|---|
| Use other keys | Add `-Hotkey "CTRL+ALT+J"` |
| Start with Gemini on | Add `-Live` (your commands are then sent to Google) |
| Open ARC's window instead of the terminal | Add `-Window` |
| Choose the Python to use | Add `-Python "C:\full\path\python.exe"` |
| Move the ARC folder | Run the command again from the new place |
| Remove it | Delete "ARC" from the Start menu |

If another app already uses the keys, choose different ones.

## AutoHotkey

`ARC-Hotkey.ahk` is the older option, for AutoHotkey v1.1. It takes over Ctrl+K in every app, and you need to edit `ARC_PATH` at the top to match your ARC folder.
