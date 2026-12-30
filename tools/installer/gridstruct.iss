[Setup]
AppId={{98DAB725-0C40-4465-BCD6-16E7E7FBBFCD}
AppName=GridStruct V2
AppVersion=$version
AppPublisher=Clayprocess
AppPublisherURL=https://gridstruct.clayclay.cc/
AppSupportURL=https://gridstruct.clayclay.cc/guide
VersionInfoVersion=$file_version
PrivilegesRequired=lowest
DefaultDirName={localappdata}\GridStruct-V2
DisableDirPage=yes
DisableProgramGroupPage=yes
SetupIconFile=$icon
UninstallDisplayIcon={app}\_internal\assets\app\gridstruct.ico
CloseApplications=yes
RestartApplications=no
OutputDir=$output
OutputBaseFilename=$basename
Compression=lzma2/fast
SolidCompression=yes

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "$source\*"; DestDir: "{app}"; Excludes: "user-data,user-data\*"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\GridStruct V2"; Filename: "{app}\GridStruct-V2.exe"
Name: "{userprograms}\GridStruct 文档识别"; Filename: "{app}\GridStruct-Doc.exe"
Name: "{userdesktop}\GridStruct V2"; Filename: "{app}\GridStruct-V2.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\GridStruct-V2.exe"; Description: "{cm:LaunchProgram,GridStruct V2}"; Flags: nowait postinstall skipifsilent

[Code]
const
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';

function AutostartTarget: String;
var
  Command: String;
  Args: TArrayOfString;
begin
  Result := '';
  if not RegQueryStringValue(HKCU, RunKey, 'PixShot', Command) then
    Exit;
  // 只看启动程序，不能把 pythonw 等命令的参数当作旧版入口。
  Args := StringSplitEx(Command, [' ', #9], '"', stExcludeEmpty);
  if GetArrayLength(Args) > 0 then
    Result := RemoveQuotes(Args[0]);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and SameText(ExtractFileName(AutostartTarget), 'GridStruct-V2.exe') then
    RegWriteStringValue(HKCU, RunKey, 'PixShot', ExpandConstant('"{app}\GridStruct-V2.exe"'));
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and SameText(AutostartTarget, ExpandConstant('{app}\GridStruct-V2.exe')) then
    RegDeleteValue(HKCU, RunKey, 'PixShot');
end;
