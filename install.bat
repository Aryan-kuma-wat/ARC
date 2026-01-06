@echo off
REM Install ARC to Windows Start Menu
REM Makes ARC discoverable in Windows Search

echo Installing ARC to Start Menu...
echo.

powershell.exe -ExecutionPolicy Bypass -File "%~dp0install_to_start_menu.ps1"

echo.
echo Installation complete!
echo.
echo Try it now:
echo   1. Press Windows key
echo   2. Type "ARC"
echo   3. Press Enter
echo.
pause
