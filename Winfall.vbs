' Winfall — double-click launcher. No console window: the orb appears,
' hold Ctrl+Space and talk. First run opens Settings for your API key.
' Logs go to %APPDATA%\Winfall\winfall.log (use Winfall.bat to debug).
Option Explicit
Dim shell, fso, here, pythonw, cmd
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = here
shell.Environment("Process")("PYTHONPATH") = here & "\src"
If Not fso.FolderExists(shell.ExpandEnvironmentStrings("%APPDATA%\Winfall")) Then
    fso.CreateFolder shell.ExpandEnvironmentStrings("%APPDATA%\Winfall")
End If
If fso.FileExists(here & "\.venv\Scripts\pythonw.exe") Then
    pythonw = here & "\.venv\Scripts\pythonw.exe"
Else
    pythonw = "pythonw"
End If
cmd = """" & pythonw & """ -m winfall app"
shell.Run cmd, 0, False
