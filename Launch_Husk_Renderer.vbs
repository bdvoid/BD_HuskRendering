Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
launcherPath = Chr(34) & scriptDir & "\Launch_Husk_Renderer.cmd" & Chr(34)
shell.Run launcherPath, 0, False
