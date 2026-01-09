; ARC Global Hotkey - Ctrl+K
; Launches ARC instantly when hotkey is pressed
; Prevents duplicate instances

#NoEnv
#SingleInstance Force
SetWorkingDir %A_ScriptDir%

; Configuration
ARC_PATH := "C:\GIT\ARK"
ARC_SCRIPT := "arc.py"
PYTHON_CMD := "python"

; Ctrl+K hotkey
^k::
    ; Check if ARC is already running
    Process, Exist, python.exe
    if (ErrorLevel != 0) {
        ; Python is running - check if it's ARC
        WinGet, ActivePID, PID, A
        WinGetTitle, ActiveTitle, A
        
        ; If current window is a terminal, assume it's ARC and activate it
        if InStr(ActiveTitle, "Command Prompt") or InStr(ActiveTitle, "PowerShell") or InStr(ActiveTitle, "Windows Terminal") {
            WinActivate
            Return
        }
    }
    
    ; Launch new ARC instance
    Run, %PYTHON_CMD% %ARC_SCRIPT%, %ARC_PATH%
Return

; Optional: Ctrl+Shift+K to force new instance
^+k::
    Run, %PYTHON_CMD% %ARC_SCRIPT%, %ARC_PATH%
Return

; Exit hotkey script with Ctrl+Alt+Q
^!q::
ExitApp
