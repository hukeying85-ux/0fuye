' ===========================================================================
' CgmdWatchdog.vbs - zero-window entry point of the hub watchdog.
'
' Same trick as CgmdPoll.vbs: wscript.exe is a GUI-subsystem host, so the
' 5-minute repair task can never draw a console window, not even a flicker.
' It prefers the compiled CGMDHub.exe (/target:winexe) and falls back to a
' hidden powershell.exe when the wrapper has not been built yet.
'
' Registered by Register-CgmdWatchdogTask.ps1 as:
'     wscript.exe "<...>\CgmdWatchdog.vbs"
' ===========================================================================
Option Explicit

Dim fso, shell, here, wrapper, ps1, cmd, logDir, logFile
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

here = fso.GetParentFolderName(WScript.ScriptFullName)
wrapper = here & "\CGMDHub.exe"
ps1 = here & "\Invoke-CgmdWatchdog.ps1"

If Not fso.FileExists(ps1) Then
    WScript.Quit 2
End If

If fso.FileExists(wrapper) Then
    cmd = """" & wrapper & """ --script """ & ps1 & """"
Else
    cmd = "powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass" & _
          " -WindowStyle Hidden -File """ & ps1 & """"
End If

' 0 = hidden window, False = do not wait (wscript exits immediately)
shell.Run cmd, 0, False
WScript.Quit 0