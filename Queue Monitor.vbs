' Starts Queue Monitor with no console window. Double-click this file.
Set fso = CreateObject("Scripting.FileSystemObject")
folder = fso.GetParentFolderName(WScript.ScriptFullName)
CreateObject("WScript.Shell").Run "pyw """ & folder & "\queue_monitor.py""", 0, False
