# ARC Global Hotkey (PowerShell Alternative)
# For users who don't have AutoHotkey installed

# Configuration
$ARC_PATH = "C:\GIT\ARK"
$ARC_SCRIPT = "arc.py"

# Register Ctrl+K globally using Windows API
Add-Type @"
using System;
using System.Runtime.InteropServices;
using System.Windows.Forms;

public class HotkeyManager {
    [DllImport("user32.dll")]
    public static extern bool RegisterHotKey(IntPtr hWnd, int id, uint fsModifiers, uint vk);
    
    [DllImport("user32.dll")]
    public static extern bool UnregisterHotKey(IntPtr hWnd, int id);
    
    public const int WM_HOTKEY = 0x0312;
    public const uint MOD_CONTROL = 0x0002;
    public const uint VK_K = 0x4B;
}
"@

# Create a hidden form to receive hotkey messages
$form = New-Object System.Windows.Forms.Form
$form.Text = "ARC Hotkey Listener"
$form.WindowState = 'Minimized'
$form.ShowInTaskbar = $false

# Hotkey ID
$HOTKEY_ID = 1

# Register Ctrl+K
$registered = [HotkeyManager]::RegisterHotKey(
    $form.Handle,
    $HOTKEY_ID,
    [HotkeyManager]::MOD_CONTROL,
    [HotkeyManager]::VK_K
)

if (-not $registered) {
    Write-Host "Failed to register Ctrl+K hotkey. It may be in use by another application."
    exit 1
}

Write-Host "ARC Global Hotkey Active!"
Write-Host "Press Ctrl+K to launch ARC"
Write-Host "Press Ctrl+C here to exit"

# Handle hotkey events
$form.Add_FormClosing({
    [HotkeyManager]::UnregisterHotKey($form.Handle, $HOTKEY_ID)
})

$wndProc = {
    param($m)
    if ($m.Msg -eq [HotkeyManager]::WM_HOTKEY) {
        # Launch ARC
        Start-Process -FilePath "python" -ArgumentList "$ARC_SCRIPT" -WorkingDirectory $ARC_PATH -WindowStyle Normal
    }
}

$form.Add_WndProc($wndProc)

# Keep script running
try {
    [System.Windows.Forms.Application]::Run($form)
} finally {
    [HotkeyManager]::UnregisterHotKey($form.Handle, $HOTKEY_ID)
}
