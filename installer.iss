; ===========================================================================
; PDF to DWG 변환기 - Inno Setup 설치 스크립트
;
;   하나의 setup.exe 로 다음을 수행합니다.
;     1) PDF_to_DWG.exe 를 Program Files 에 설치
;     2) 시작메뉴 / (선택) 바탕화면 바로가기 생성
;     3) ODA File Converter 가 없으면 번들된 MSI 를 조용히 자동 설치
;     4) 제거 프로그램 등록
;
;   빌드:
;     "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" installer.iss
; ===========================================================================

#define MyAppName "PDF to DWG Converter"
#define MyAppVersion "1.0"
#define MyAppExeName "PDF_to_DWG.exe"
#define MyAppIcon "icon\favicon.ico"
#define OdaMsi "ODAFileConverter_QT6_vc16_amd64dll_27.1.msi"

[Setup]
AppId={{8F2A6B14-7C3D-4E59-9A21-PDF2DWG0001}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=PDF to DWG
DefaultDirName={autopf}\PDF_to_DWG
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=installer
OutputBaseFilename=PDF_to_DWG_Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; setup.exe icon + Add/Remove Programs icon
SetupIconFile={#MyAppIcon}
UninstallDisplayIcon={app}\{#MyAppExeName}
; ODA(amd64) 는 64비트 전용이므로 64비트 모드로 설치
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Program Files 쓰기 + MSI 설치를 위해 관리자 권한 필요
PrivilegesRequired=admin

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
; ODA MSI 는 임시폴더에 풀었다가 설치 후 삭제
Source: "{#OdaMsi}"; DestDir: "{tmp}"; Flags: deleteafterinstall

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
; ODA 가 아직 없을 때만 조용히 설치
Filename: "msiexec.exe"; \
    Parameters: "/i ""{tmp}\{#OdaMsi}"" /quiet /norestart"; \
    StatusMsg: "ODA File Converter 설치 중... (잠시 기다려 주세요)"; \
    Flags: waituntilterminated; \
    Check: OdaNotInstalled
; 설치 완료 후 앱 실행 옵션
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; \
    Flags: nowait postinstall skipifsilent

[Code]
{ Program Files\ODA\<버전>\ODAFileConverter.exe 존재 여부 확인 }
function OdaInstalled(): Boolean;
var
  FindRec: TFindRec;
  BasePath: String;
begin
  Result := False;
  BasePath := ExpandConstant('{commonpf}\ODA');
  if not DirExists(BasePath) then
    Exit;
  if FindFirst(BasePath + '\*', FindRec) then
  begin
    try
      repeat
        if (FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0) and
           (FindRec.Name <> '.') and (FindRec.Name <> '..') then
        begin
          if FileExists(BasePath + '\' + FindRec.Name + '\ODAFileConverter.exe') then
          begin
            Result := True;
            Break;
          end;
        end;
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
end;

function OdaNotInstalled(): Boolean;
begin
  Result := not OdaInstalled();
end;
