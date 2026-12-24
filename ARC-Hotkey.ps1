# Creates a Start menu shortcut for ARC with a global keyboard shortcut (Ctrl+Alt+K by default).
#
# Run it once. Windows itself handles the keys from then on, so nothing keeps running in the background.
# To undo it, delete "ARC" from the Start menu.
#
#   powershell -ExecutionPolicy Bypass -File ARC-Hotkey.ps1
#   powershell -ExecutionPolicy Bypass -File ARC-Hotkey.ps1 -Hotkey "CTRL+ALT+J" -Live

param(
    [string]$Hotkey = "CTRL+ALT+K",
    [switch]$Live,
    [string]$ShortcutPath = (Join-Path ([Environment]::GetFolderPath("Programs")) "ARC.lnk")
)

$ErrorActionPreference = "Stop"

$script = Join-Path $PSScriptRoot "arc.py"
if (-not (Test-Path -LiteralPath $script)) { throw "arc.py was not found next to this script." }
$python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source

$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($ShortcutPath)
$shortcut.TargetPath = $python
$shortcut.Arguments = '"' + $script + '"' + $(if ($Live) { " --live" } else { "" })
$shortcut.WorkingDirectory = $PSScriptRoot
$shortcut.Hotkey = $Hotkey
$shortcut.Description = "ARC - Action & Reasoning Core"
$shortcut.Save()

Write-Host "Created $ShortcutPath. Press $Hotkey to open ARC."
