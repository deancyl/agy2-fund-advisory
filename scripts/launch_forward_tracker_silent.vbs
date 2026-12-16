' AGY2 Daily Forward OOS Tracker - Zero-Console Silent Launcher
' Strictly follows Windows zero-console silent execution rules:
'   - No visible cmd/powershell/python console window (WshShell.Run ..., 0, False)
'   - 8.3 ShortPath defense against spaces in workspace paths
'   - Supports optional "--include-private-audit" CLI arg passed from Task Scheduler

Option Explicit

Dim fso, shell, scriptDir, repoDir, trackerScript, extraArgs, i
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
repoDir = fso.GetParentFolderName(scriptDir)
trackerScript = fso.BuildPath(scriptDir, "run_daily_forward_tracker.py")

If Not fso.FileExists(trackerScript) Then
    WScript.Quit 2
End If

Dim repoShort, scriptShort
repoShort = fso.GetFolder(repoDir).ShortPath
scriptShort = fso.GetFile(trackerScript).ShortPath

extraArgs = ""
For i = 0 To WScript.Arguments.Count - 1
    extraArgs = extraArgs & " " & WScript.Arguments(i)
Next

shell.CurrentDirectory = repoShort

Dim pyCmd
pyCmd = "py.exe -3 """ & scriptShort & """ --mode local-verify" & extraArgs

' WindowStyle = 0 (SW_HIDE), WaitOnReturn = False (non-blocking zero-console)
shell.Run pyCmd, 0, False
WScript.Quit 0
