# Create Start Menu shortcut for ARC
# This makes ARC discoverable in Windows Search

$WshShell = New-Object -ComObject WScript.Shell

# Start Menu location (per-user)
$startMenuPath = [Environment]::GetFolderPath('StartMenu')
$shortcutPath = Join-Path $startMenuPath "Programs\ARC.lnk"

# Create shortcut
$shortcut = $WshShell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = "pythonw.exe"
$shortcut.Arguments = "`"$PSScriptRoot\arc_launcher.pyw`""
$shortcut.WorkingDirectory = $PSScriptRoot
$shortcut.Description = "ARC - Action & Reasoning Core"
$shortcut.WindowStyle = 1  # Normal window
$shortcut.Save()

Write-Host "ARC has been added to Start Menu"
Write-Host "You can now launch ARC by:"
Write-Host "  1. Pressing Windows key"
Write-Host "  2. Typing 'ARC'"
Write-Host "  3. Pressing Enter"
Write-Host ""
Write-Host "Shortcut created at: $shortcutPath"
