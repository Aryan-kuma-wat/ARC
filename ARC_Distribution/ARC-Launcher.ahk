; ARC Global Hotkey Launcher
; SIMPLIFIED VERSION FOR END USER
; Automatically loads with Windows and launches ARC with Ctrl+K

#NoEnv
#SingleInstance Force
SetWorkingDir %A_ScriptDir%

; Ctrl+K launches ARC
^k::
    Run, ARC\ARC.exe, %A_ScriptDir%
Return

; Exit script with Ctrl+Alt+Q (optional, for troubleshooting)
^!q::
ExitApp
