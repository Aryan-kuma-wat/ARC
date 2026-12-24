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
    [switch]$Window,
    [string]$Python,
    [string]$ShortcutPath = (Join-Path ([Environment]::GetFolderPath("Programs")) "ARC.lnk")
)

$ErrorActionPreference = "Stop"

$script = Join-Path $PSScriptRoot "arc.py"
if (-not (Test-Path -LiteralPath $script)) { throw "arc.py was not found next to this script." }
if (-not $Python) {
    # ARC's own virtual environment has its packages. The first Python on PATH may not.
    $Python = "venv", ".venv" | ForEach-Object { Join-Path $PSScriptRoot "$_\Scripts\python.exe" } |
        Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
}
if (-not $Python) {
    # The WindowsApps entry can be a placeholder that only opens the Microsoft Store.
    $Python = Get-Command python.exe -All -CommandType Application -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notlike "*\WindowsApps\*" } | Select-Object -First 1 -ExpandProperty Source
}
if (-not $Python -or -not (Test-Path -LiteralPath $Python)) {
    throw 'Python was not found. Add -Python "C:\full\path\python.exe".'
}

if ($Window) {
    # Next to python.exe, and the same Python without a console window.
    $quiet = Join-Path (Split-Path -Parent $Python) "pythonw.exe"
    if (Test-Path -LiteralPath $quiet) { $Python = $quiet }
}

$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($ShortcutPath)
$shortcut.TargetPath = $Python
$shortcut.Arguments = '"' + $script + '"' + $(if ($Live) { " --live" } else { "" }) + $(if ($Window) { " --window" } else { "" })
$shortcut.WorkingDirectory = $PSScriptRoot
$shortcut.Hotkey = $Hotkey
$shortcut.Description = "ARC - Action & Reasoning Core"
$shortcut.Save()

Write-Host "Created $ShortcutPath. Press $Hotkey to open ARC with $Python."
