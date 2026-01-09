# Global Hotkey Setup for ARC

## Overview

Two hotkey solutions are provided to launch ARC instantly with a keyboard shortcut:

1. **AutoHotkey Script** (Recommended) - `ARC-Hotkey.ahk`
2. **PowerShell Script** (Alternative) - `ARC-Hotkey.ps1`

Both enable **Ctrl+K** to launch ARC from anywhere in Windows.

---

## Option 1: AutoHotkey (Recommended)

### Prerequisites

Install AutoHotkey v1.1: https://www.autohotkey.com/

### Setup

1. Double-click `ARC-Hotkey.ahk` to run
2. The script runs in the background (system tray icon)
3. Press **Ctrl+K** anywhere to launch ARC

### Features

- ✅ **Ctrl+K**: Launch ARC
- ✅ **Ctrl+Shift+K**: Force new instance
- ✅ **Ctrl+Alt+Q**: Exit hotkey script
- ✅ Prevents duplicate instances
- ✅ Auto-activates existing terminal if ARC is running

### Auto-Start on Login

1. Press `Win+R`, type `shell:startup`, press Enter
2. Create a shortcut to `ARC-Hotkey.ahk` in the Startup folder
3. ARC hotkey will activate automatically when Windows starts

---

## Option 2: PowerShell Script

### Prerequisites

- Windows 10/11 (built-in PowerShell)
- No additional software needed

### Setup

1. Open PowerShell as Administrator
2. Allow script execution (one-time):
   ```powershell
   Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
   ```

3. Run the script:
   ```powershell
   .\ARC-Hotkey.ps1
   ```

4. Press **Ctrl+K** to launch ARC
5. Press **Ctrl+C** in PowerShell window to stop

### Auto-Start via Task Scheduler

Create a scheduled task to run at login:

```powershell
$action = New-ScheduledTaskAction -Execute "PowerShell.exe" -Argument "-WindowStyle Hidden -File C:\GIT\ARK\ARC-Hotkey.ps1"
$trigger = New-ScheduledTaskTrigger -AtLogon
Register-ScheduledTask -Action $action -Trigger $trigger -TaskName "ARC Hotkey" -Description "Global Ctrl+K for ARC"
```

---

## Usage

After setup with either method:

1. Press **Ctrl+K** from anywhere in Windows
2. A terminal window opens with ARC running
3. Type your command (e.g., `"open chrome"`)
4. Type `exit` to close ARC

---

## Troubleshooting

### "Ctrl+K doesn't work"

- **AutoHotkey**: Check if script is running (system tray)
- **PowerShell**: Ensure PowerShell window is still open
- Check if another app is using Ctrl+K

### "Multiple ARC instances open"

- Use **Ctrl+Shift+K** (AutoHotkey only) for intentional new instance
- Or manually close extra terminals

### "Script won't run"

- **AutoHotkey**: Reinstall AutoHotkey v1.1
- **PowerShell**: Check execution policy with `Get-ExecutionPolicy`

---

## Customization

### Change Hotkey

**AutoHotkey (`ARC-Hotkey.ahk`)**:
```autohotkey
^k::  ; Change to desired key combination
; Examples:
; !k   = Alt+K
; #k   = Win+K
; ^!k  = Ctrl+Alt+K
```

**PowerShell (`ARC-Hotkey.ps1`)**:
```powershell
public const uint VK_K = 0x4B;  ; Change virtual key code
# See: https://docs.microsoft.com/en-us/windows/win32/inputdev/virtual-key-codes
```

### Change ARC Location

Edit the path at the top of either script:
```
ARC_PATH := "C:\Your\Custom\Path"  ; AutoHotkey
$ARC_PATH = "C:\Your\Custom\Path"  ; PowerShell
```

---

## Recommendation

**Use AutoHotkey** for:
- Best reliability
- Simplest setup
- Auto-activation of existing windows

**Use PowerShell** if:
- Can't install AutoHotkey
- Prefer built-in Windows tools
- Need to audit/modify script behavior

---

**ARC is now accessible instantly with Ctrl+K!**
