@echo off
cls
echo =========================================
echo    ARC Voice Assistant - Setup
echo =========================================
echo.
echo Installing ARC hotkey...
echo.

REM Copy launcher to Windows Startup folder
copy /Y "%~dp0ARC-Launcher.ahk" "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\" >nul

REM Start the launcher now
start "" "%~dp0ARC-Launcher.ahk"

echo.
echo =========================================
echo    Setup Complete!
echo =========================================
echo.
echo ARC is ready to use.
echo.
echo Press Ctrl+K anywhere to launch ARC.
echo The hotkey will start automatically when Windows boots.
echo.
pause
