; LinkDrop Inno Setup 6 installer script
; Output: ..\dist\LinkDrop_v1.7.4_Setup.exe
; Runtime data files (peer_config.json, history.json, ReceivedFiles, uploads, etc.)
; are intentionally never packaged and are preserved on uninstall.

[Setup]
AppId={{8F3B9A2C-7D4E-4C1B-9A6F-2E5D8B1C7A3E}
AppName=LinkDrop
AppVersion=1.7.4
AppPublisher=LinkDrop
DefaultDirName={localappdata}\Programs\LinkDrop
DefaultGroupName=LinkDrop
AllowNoIcons=yes
PrivilegesRequired=admin
OutputDir=..\dist
OutputBaseFilename=LinkDrop_v1.7.4_Setup
SetupIconFile=..\app_icon.ico
UninstallDisplayIcon={app}\LinkDrop_v1.7.4_Windows.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
DisableProgramGroupPage=auto
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Dirs]
; Allow normal (non-admin) LinkDrop to write runtime data next to the exe
; even if the user installs into a protected folder such as Program Files.
Name: "{app}"; Permissions: users-modify

[Files]
Source: "..\dist\LinkDrop_v1.7.4_Windows.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\LinkDrop"; Filename: "{app}\LinkDrop_v1.7.4_Windows.exe"
Name: "{group}\Uninstall LinkDrop"; Filename: "{uninstallexe}"
Name: "{autodesktop}\LinkDrop"; Filename: "{app}\LinkDrop_v1.7.4_Windows.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Run]
; Firewall rules: delete any existing rule with the same name first, then add.
; Inno Setup escapes literal double quotes inside a string as "".
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""LinkDrop HTTP TCP 8000"""; Flags: runhidden waituntilterminated
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""LinkDrop HTTP TCP 8000"" dir=in action=allow protocol=TCP localport=8000 profile=private,public enable=yes"; Flags: runhidden waituntilterminated
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""LinkDrop Peer Discovery UDP 53318"""; Flags: runhidden waituntilterminated
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""LinkDrop Peer Discovery UDP 53318"" dir=in action=allow protocol=UDP localport=53318 profile=private,public enable=yes"; Flags: runhidden waituntilterminated
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""LinkDrop Discovery UDP 53317"""; Flags: runhidden waituntilterminated
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""LinkDrop Discovery UDP 53317"" dir=in action=allow protocol=UDP localport=53317 profile=private,public enable=yes"; Flags: runhidden waituntilterminated
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""LinkDrop App Inbound"""; Flags: runhidden waituntilterminated
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""LinkDrop App Inbound"" dir=in action=allow program=""{app}\LinkDrop_v1.7.4_Windows.exe"" profile=private,public enable=yes"; Flags: runhidden waituntilterminated

; Optional launch after install (as the original non-elevated user)
Filename: "{app}\LinkDrop_v1.7.4_Windows.exe"; Description: "{cm:LaunchProgram,LinkDrop}"; Flags: nowait postinstall skipifsilent runasoriginaluser

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""LinkDrop HTTP TCP 8000"""; Flags: runhidden waituntilterminated; RunOnceId: "LinkDropDelFwHttp8000"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""LinkDrop Peer Discovery UDP 53318"""; Flags: runhidden waituntilterminated; RunOnceId: "LinkDropDelFwPeer53318"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""LinkDrop Discovery UDP 53317"""; Flags: runhidden waituntilterminated; RunOnceId: "LinkDropDelFwDisc53317"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""LinkDrop App Inbound"""; Flags: runhidden waituntilterminated; RunOnceId: "LinkDropDelFwAppInbound"

[UninstallDelete]
; Intentionally empty: keep all user runtime data (peer_config.json, history.json,
; history.json.bak, node_state.json, node_files.json, tombstones.json,
; ReceivedFiles, uploads, chat_bg.jpg, launch log) intact on uninstall.
