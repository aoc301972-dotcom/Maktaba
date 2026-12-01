; محرك التعرف الضوئي بكرت الشاشة لمكتبة الباحث
[Setup]
AppId={{9A4D2E6C-1B7F-4E3A-8D5C-2F9B6A0E4C72}
AppName=مكتبة الباحث - محرك OCR بكرت الشاشة
AppVersion=1.0.0
AppPublisher=Maktaba
DefaultDirName={autopf}\Maktaba\ocr_gpu
DisableDirPage=yes
DisableProgramGroupPage=yes
OutputDir=Output
OutputBaseFilename=MaktabaOCR_GPU_Setup
Compression=lzma2/fast
SolidCompression=no
DiskSpanning=yes
DiskSliceSize=max
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern

[Languages]
Name: "arabic"; MessagesFile: "compiler:Languages\Arabic.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "dist\MaktabaOCR\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
