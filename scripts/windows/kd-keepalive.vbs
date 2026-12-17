' Pin the WSL2 VM at logon so containers inside it are not killed by idle
' reclamation. Put a shortcut to this file in shell:startup (Win+R, type
' shell:startup). No administrator rights needed.
'
' Resolves the helper next to this file, so the folder can be moved anywhere.
Dim fso, sh, base
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("Wscript.Shell")
base = fso.GetParentFolderName(WScript.ScriptFullName)
sh.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & base & "\kd-keepalive.ps1""", 0, False