; مكتبة الباحث — ملف التثبيت
[Setup]
AppId={{5E2C7A1B-3F4D-4B8E-9C2A-7D6E1F0A9B31}
AppName=مكتبة الباحث
AppVersion=1.3.0
AppPublisher=Maktaba
DefaultDirName={autopf}\Maktaba
DefaultGroupName=مكتبة الباحث
OutputDir=Output
OutputBaseFilename=Maktaba_Setup
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\Maktaba.exe
Compression=lzma2
SolidCompression=yes
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
CloseApplications=force

[Languages]
Name: "arabic"; MessagesFile: "compiler:Languages\Arabic.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "dist\Maktaba\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

Source: "fonts\NotoNaskhArabic-Regular.ttf"; DestDir: "{autofonts}"; FontInstall: "Noto Naskh Arabic"; Flags: onlyifdoesntexist uninsneveruninstall
Source: "fonts\NotoNaskhArabic-Bold.ttf"; DestDir: "{autofonts}"; FontInstall: "Noto Naskh Arabic Bold"; Flags: onlyifdoesntexist uninsneveruninstall

[Icons]
Name: "{group}\مكتبة الباحث"; Filename: "{app}\Maktaba.exe"
Name: "{autodesktop}\مكتبة الباحث"; Filename: "{app}\Maktaba.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Maktaba.exe"; Description: "{cm:LaunchProgram,مكتبة الباحث}"; Flags: nowait postinstall skipifsilent
