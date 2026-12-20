' Jarvis Auto-Start Script
' Launches Jarvis.exe with no console window.
' The recommended auto-start is a shortcut to Jarvis.exe in the Startup folder
' (Win+R -> shell:startup). This script is kept for anyone who prefers a .vbs.

Option Explicit

Dim fso, shell, here, exePath
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

here = fso.GetParentFolderName(WScript.ScriptFullName)
exePath = fso.BuildPath(here, "Jarvis.exe")
If Not fso.FileExists(exePath) Then
    ' If this script was copied to the Startup folder, use the project copy.
    exePath = "D:\Projects\Jarvis\Jarvis.exe"
End If

If fso.FileExists(exePath) Then
    shell.Run """" & exePath & """", 0, False
Else
    MsgBox "Jarvis.exe was not found. Run 'py -3 tools\build_launcher.py' in the Jarvis project folder first.", vbExclamation, "Jarvis"
End If
