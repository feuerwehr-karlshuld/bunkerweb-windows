; BunkerWeb for Windows - Inno Setup 6 script
;
; Build (see .github/workflows/bunkerweb-windows.yml):
;   ISCC.exe /DAppVersion=1.6.18-rc5 /DAppNumericVersion=1.6.18 /DPortRevision=1 /DStageDir=<stage> /DLicenseFile=<bunkerweb\LICENSE.md> /DOutputDir=<dist> bunkerweb.iss
;   (AppVersion uses "-" where bunkerweb/src/VERSION has "~"; AppNumericVersion is its numeric part, for VersionInfoVersion)
;
; The installation layout is fixed and entirely below C:\bunkerweb. BunkerWeb uses absolute POSIX paths (/etc/bunkerweb,
; /var/lib/bunkerweb, ...); the build rewrites them to /bunkerweb/etc/bunkerweb ..., which Windows resolves on the C: drive.
;   C:\bunkerweb\usr\share\bunkerweb   program files (replaced on every upgrade)
;   C:\bunkerweb\usr\sbin, C:\bunkerweb\usr\bin  nginx.exe + DLLs, tools (busybox, openssl, sqlite3, bwctl, bwcli)
;   C:\bunkerweb\etc\bunkerweb         configuration (variables.env, ui.env, scheduler.env, api.env, configs\, plugins\) - kept
;   C:\bunkerweb\var\lib\bunkerweb     database, certificates, job cache - kept
;   C:\bunkerweb\var\log\bunkerweb     logs - kept

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef AppNumericVersion
  #define AppNumericVersion AppVersion
#endif
#ifndef PortRevision
  #define PortRevision "0"
#endif
#ifndef StageDir
  #define StageDir "..\..\build\stage"
#endif
#ifndef LicenseFile
  #define LicenseFile "..\..\bunkerweb\LICENSE.md"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist"
#endif

#define BW "C:\bunkerweb\usr\share\bunkerweb"
#define Svc "C:\bunkerweb\usr\share\bunkerweb\service"
#define PS "{sys}\WindowsPowerShell\v1.0\powershell.exe"
; Microsoft Defender exclusions of the "defender" task (a PowerShell list): the folders of the binaries this port builds or
; bundles unsigned (nginx.exe + DLLs, tools, WinSW service wrappers, Lua C modules), the ModSecurity rule data and the BunkerNet
; report cache (both contain attack signatures/payloads). Python and the logs stay scanned. Only safe because SecureInstallRoot makes
; the tree writable by Administrators and SYSTEM alone. bwctl.py (DEFENDER_EXCLUSIONS) checks the same list; test-port.py keeps
; both equal.
#define DefenderExclusions "'C:\bunkerweb\usr\sbin','C:\bunkerweb\usr\bin','C:\bunkerweb\usr\share\bunkerweb\service','C:\bunkerweb\usr\share\bunkerweb\deps\lib','C:\bunkerweb\usr\share\bunkerweb\core\modsecurity','C:\bunkerweb\var\cache\bunkerweb\modsecurity','C:\bunkerweb\var\cache\bunkerweb\bunkernet'"

[Setup]
AppId={{6B0E1C8D-3E52-4F0B-9A55-2F1C9E7B4D21}
AppName=BunkerWeb for Windows
AppVersion={#AppVersion}-win{#PortRevision}
AppVerName=BunkerWeb {#AppVersion} for Windows (port revision {#PortRevision})
AppPublisher=Unofficial Windows port of BunkerWeb (Bunkerity)
AppPublisherURL=https://github.com/feuerwehr-karlshuld/bunkerweb-windows
AppSupportURL=https://github.com/feuerwehr-karlshuld/bunkerweb-windows
AppComments=BunkerWeb is developed by Bunkerity (https://github.com/bunkerity/bunkerweb) and licensed under the AGPLv3.
VersionInfoVersion={#AppNumericVersion}.{#PortRevision}
DefaultDirName={#BW}
DisableDirPage=yes
UsePreviousAppDir=no
DisableProgramGroupPage=yes
UninstallFilesDir={commonappdata}\BunkerWeb\uninstall
UninstallDisplayName=BunkerWeb {#AppVersion} for Windows
UninstallDisplayIcon={#BW}\python\python.exe
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Windows Server 2019 / Windows 10 1809 or later
MinVersion=10.0.17763
LicenseFile={#LicenseFile}
OutputDir={#OutputDir}
OutputBaseFilename=bunkerweb-{#AppVersion}-win{#PortRevision}-x64-setup
Compression=lzma2/max
SolidCompression=yes
LZMANumBlockThreads=4
WizardStyle=modern
SetupLogging=yes
ChangesEnvironment=yes
CloseApplications=no
RestartIfNeededByRun=no

[Messages]
WelcomeLabel2=This will install BunkerWeb [ver] on your server as native Windows services (nginx, scheduler, web UI, API).%n%nThis is an UNOFFICIAL port, it is not supported by Bunkerity.%n%nConfiguration lives in C:\bunkerweb\etc\bunkerweb, data in C:\bunkerweb\var\lib\bunkerweb. Both are kept on upgrade and uninstall.

[Tasks]
Name: "startservices"; Description: "Start the BunkerWeb services after installation"
Name: "webui"; Description: "Enable the web UI service (listens on 127.0.0.1, port 7000 unless UI_HOST in variables.env says otherwise)"
Name: "firewall"; Description: "Allow inbound HTTP/HTTPS (HTTP_PORT/HTTPS_PORT from variables.env, default TCP 80, 443) in Windows Firewall"
Name: "defender"; Description: "Exclude the BunkerWeb program folders (usr\sbin, usr\bin, service, Lua modules), the ModSecurity rule files and the BunkerNet report cache from Microsoft Defender scans, which otherwise quarantines them (false positives)"

[Dirs]
Name: "C:\bunkerweb\etc\bunkerweb"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\etc\bunkerweb\plugins"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\etc\bunkerweb\pro\plugins"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\etc\bunkerweb\configs\http"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\etc\bunkerweb\configs\stream"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\etc\bunkerweb\configs\server-http"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\etc\bunkerweb\configs\server-stream"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\etc\bunkerweb\configs\default-server-http"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\etc\bunkerweb\configs\modsec"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\etc\bunkerweb\configs\modsec-crs"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\etc\bunkerweb\configs\crs-plugins-before"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\etc\bunkerweb\configs\crs-plugins-after"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\etc\nginx"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\var\lib\bunkerweb"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\var\cache\bunkerweb"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\var\log\bunkerweb\service"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\var\run\bunkerweb"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\var\tmp\bunkerweb"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\var\www\html"; Flags: uninsneveruninstall
Name: "C:\bunkerweb\tmp\bunkerweb"; Flags: uninsneveruninstall

[InstallDelete]
; program files are replaced completely on upgrade (configuration and data live elsewhere)
Type: filesandordirs; Name: "{#BW}"

[Files]
Source: "{#StageDir}\usr\*"; DestDir: "C:\bunkerweb\usr"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\etc\nginx\mime.types"; DestDir: "C:\bunkerweb\etc\nginx"; Flags: ignoreversion
Source: "{#StageDir}\var\tmp\bunkerweb\*.mmdb"; DestDir: "C:\bunkerweb\var\tmp\bunkerweb"; Flags: onlyifdoesntexist uninsneveruninstall

[Registry]
Root: HKLM; Subkey: "SYSTEM\CurrentControlSet\Control\Session Manager\Environment"; ValueType: expandsz; ValueName: "Path"; ValueData: "{olddata};C:\bunkerweb\usr\bin"; Check: NeedsAddPath('C:\bunkerweb\usr\bin')

[UninstallRun]
Filename: "{#PS}"; Parameters: "-NoProfile -NonInteractive -ExecutionPolicy Bypass -Command ""foreach ($s in 'bunkerweb-ui','bunkerweb-api','bunkerweb-scheduler','bunkerweb-nginx') {{ if (Get-Service $s -ErrorAction SilentlyContinue) {{ Stop-Service $s -Force -ErrorAction SilentlyContinue; & ('{#Svc}\' + $s + '.exe') uninstall } }; Get-Process nginx,python,python3 -ErrorAction SilentlyContinue | Where-Object {{ $_.Path -like 'C:\bunkerweb\usr\*' } | Stop-Process -Force; Remove-NetFirewallRule -Group 'BunkerWeb' -ErrorAction SilentlyContinue; Remove-MpPreference -ExclusionPath {#DefenderExclusions} -ErrorAction SilentlyContinue"""; Flags: runhidden waituntilterminated; RunOnceId: "RemoveServices"

[UninstallDelete]
Type: filesandordirs; Name: "{#BW}"
Type: filesandordirs; Name: "C:\bunkerweb\tmp\bunkerweb"
Type: filesandordirs; Name: "C:\bunkerweb\var\run\bunkerweb"

[Code]
function RunPS(const Command: String): Integer;
var
  Code: Integer;
begin
  if not Exec(ExpandConstant('{#PS}'), '-NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "' + Command + '"',
              '', SW_HIDE, ewWaitUntilTerminated, Code) then
    Code := -1;
  Log('powershell [' + IntToStr(Code) + ']: ' + Command);
  Result := Code;
end;

function NeedsAddPath(Dir: String): Boolean;
var
  Current: String;
begin
  if not RegQueryStringValue(HKEY_LOCAL_MACHINE, 'SYSTEM\CurrentControlSet\Control\Session Manager\Environment', 'Path', Current) then
  begin
    Result := True;
    exit;
  end;
  Result := Pos(';' + Uppercase(Dir) + ';', ';' + Uppercase(Current) + ';') = 0;
end;

procedure StopBunkerWeb();
begin
  RunPS('foreach ($s in ''bunkerweb-ui'',''bunkerweb-api'',''bunkerweb-scheduler'',''bunkerweb-nginx'') { ' +
        'if (Get-Service $s -ErrorAction SilentlyContinue) { Stop-Service $s -Force -ErrorAction SilentlyContinue } }; ' +
        'Start-Sleep -Seconds 2; ' +
        'Get-Process nginx,python,python3 -ErrorAction SilentlyContinue | Where-Object { $_.Path -like ''C:\bunkerweb\usr\*'' } | Stop-Process -Force');
end;

function InitializeSetup(): Boolean;
begin
  Result := True;
  if not DirExists('C:\') then
  begin
    MsgBox('BunkerWeb for Windows must be installed on drive C:, which does not exist on this system.', mbCriticalError, MB_OK);
    Result := False;
  end;
end;

// C:\bunkerweb sits directly below C:\, whose default ACL lets every user create files and folders in subfolders (on some systems even
// modify them). The services run as LocalSystem and execute what lies in usr\ (nginx.exe, its DLLs, Python's site-packages, where a
// planted .pth file runs on every start), so a user who can write there becomes SYSTEM. Before anything is extracted, the whole tree is
// therefore reduced to Administrators and SYSTEM (owner: Administrators; Users may only list the root and read/execute usr\). On upgrades
// this also drops whatever a user may have planted earlier (explicit ACEs are reset, owners replaced). The Defender exclusions rely on
// it: an excluded folder that non-administrators can write to would hide whatever they put there. etc\bunkerweb and var\lib\bunkerweb
// are protected again after the installation (CurStepChanged), as before.
// Returns 0, or the number of the icacls step that failed (11-15).
function SecureInstallRoot(): Integer;
begin
  Result := RunPS('$ErrorActionPreference = ''Stop''; $r = ''C:\bunkerweb''; ' +
    'New-Item -ItemType Directory -Force -Path $r, ($r + ''\usr'') | Out-Null; ' +
    '& icacls.exe $r /reset /Q | Out-Null; if ($LASTEXITCODE) { exit 11 }; ' +
    '& icacls.exe $r /inheritance:r /grant:r ''*S-1-5-32-544:(OI)(CI)F'' ''*S-1-5-18:(OI)(CI)F'' ''*S-1-5-32-545:(RX)'' /Q | Out-Null; if ($LASTEXITCODE) { exit 12 }; ' +
    '& icacls.exe ($r + ''\*'') /reset /T /C /Q | Out-Null; if ($LASTEXITCODE) { exit 13 }; ' +
    '& icacls.exe $r /setowner ''*S-1-5-32-544'' /T /C /Q | Out-Null; if ($LASTEXITCODE) { exit 14 }; ' +
    '& icacls.exe ($r + ''\usr'') /grant ''*S-1-5-32-545:(OI)(CI)RX'' /Q | Out-Null; if ($LASTEXITCODE) { exit 15 }');
end;

// Microsoft Defender has removed files of this port more than once, always false positives: the OWASP CRS data files that list web
// shell signatures (web-shells-php.data, Backdoor:PHP/Dirtelti.MTJ) while they were written, so nginx refused its configuration;
// nginx.exe itself, weeks after the installation (machine-learning verdict Trojan:Win32/Bearfoos.A!ml), so the nginx service could
// not start; and the BunkerNet report cache reports.json (attack payloads, Exploit:Python/CVE-...) every hour. Any other unsigned
// binary we ship can be next, so the program folders are excluded as a whole (DefenderExclusions), not file by file. The exclusions
// have to exist before the files are extracted, so they are set up here and not after the installation.
// Other antivirus products cannot be configured from here, they need the same exclusions by hand.
procedure ExcludeFromDefender();
var
  Code: Integer;
begin
  Code := RunPS('if (-not (Get-Command Add-MpPreference -ErrorAction SilentlyContinue)) { exit 3 }; ' +
                '$p = {#StringChange(DefenderExclusions, "'", "''")}; ' +
                'try { Add-MpPreference -ExclusionPath $p -ErrorAction Stop } catch { Write-Output $_.Exception.Message; exit 1 }; ' +
                'if (@($p | Where-Object { (Get-MpPreference).ExclusionPath -notcontains $_ }).Count) { exit 2 }');
  case Code of
    0: Log('Defender exclusions for the BunkerWeb program folders, the ModSecurity rule files and the BunkerNet cache are in place');
    3: Log('Microsoft Defender cmdlets are not available, no exclusion added');
  else
    Log('WARNING: could not add the Defender exclusions (code ' + IntToStr(Code) + '), a policy or tamper protection may forbid it');
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  StopBunkerWeb();
  Code := SecureInstallRoot();
  if Code <> 0 then
  begin
    Log('ERROR: could not restrict the permissions of C:\bunkerweb (step ' + IntToStr(Code) + ')');
    Result := 'The permissions of C:\bunkerweb could not be restricted to Administrators and SYSTEM (icacls step ' + IntToStr(Code) + '). ' +
      'The BunkerWeb services run as LocalSystem, so the installation does not continue. The setup log names the command that failed.';
    exit;
  end;
  Log('C:\bunkerweb is restricted to Administrators and SYSTEM (Users: read and execute in usr)');
  if WizardIsTaskSelected('defender') then
    ExcludeFromDefender();
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
begin
  if CurStep <> ssPostInstall then
    exit;

  // an antivirus (Defender without the exclusion, or a third party product) may have removed rule data while extracting
  if not FileExists('C:\bunkerweb\usr\share\bunkerweb\core\modsecurity\files\coreruleset-v4\rules\web-shells-php.data') then
  begin
    Log('ERROR: web-shells-php.data is missing after the installation, an antivirus product most likely removed it');
    SuppressibleMsgBox('The ModSecurity rule file web-shells-php.data is missing: an antivirus product removed it during the installation. ' +
      'nginx will refuse its configuration until it is restored.' + #13#10#13#10 +
      'Exclude C:\bunkerweb\usr\share\bunkerweb\core\modsecurity and C:\bunkerweb\var\cache\bunkerweb\modsecurity from the scanner ' +
      '(Microsoft Defender: select the task "Exclude the BunkerWeb program folders ...") and run the installer again.', mbError, MB_OK, IDOK);
  end;

  // the same for nginx.exe: Defender's machine-learning detection has quarantined it (Trojan:Win32/Bearfoos.A!ml)
  if not FileExists('C:\bunkerweb\usr\sbin\nginx.exe') then
  begin
    Log('ERROR: nginx.exe is missing after the installation, an antivirus product most likely removed it');
    SuppressibleMsgBox('nginx.exe is missing: an antivirus product removed it (a false positive on our own build). ' +
      'The nginx service cannot start until it is restored.' + #13#10#13#10 +
      'Exclude C:\bunkerweb\usr\sbin and C:\bunkerweb\usr\bin from the scanner (Microsoft Defender: select the task ' +
      '"Exclude the BunkerWeb program folders ...") and run the installer again.', mbError, MB_OK, IDOK);
  end;

  // configuration and data contain secrets (API tokens, admin password, private keys)
  Exec(ExpandConstant('{sys}\icacls.exe'), '"C:\bunkerweb\etc\bunkerweb" /inheritance:r /grant:r *S-1-5-32-544:(OI)(CI)F *S-1-5-18:(OI)(CI)F', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Exec(ExpandConstant('{sys}\icacls.exe'), '"C:\bunkerweb\var\lib\bunkerweb" /inheritance:r /grant:r *S-1-5-32-544:(OI)(CI)F *S-1-5-18:(OI)(CI)F', '', SW_HIDE, ewWaitUntilTerminated, Code);

  // register the services (kept as they are on upgrade: WinSW reads its XML on every start)
  RunPS('foreach ($s in ''bunkerweb-nginx'',''bunkerweb-scheduler'',''bunkerweb-ui'',''bunkerweb-api'') { ' +
        'if (-not (Get-Service $s -ErrorAction SilentlyContinue)) { & (''{#Svc}\'' + $s + ''.exe'') install; if ($LASTEXITCODE) { exit 1 } } }');

  if WizardIsTaskSelected('webui') then
    RunPS('if ((Get-Service bunkerweb-ui).StartType -eq ''Disabled'') { Set-Service bunkerweb-ui -StartupType Automatic }')
  else
    RunPS('Set-Service bunkerweb-ui -StartupType Disabled');

  if WizardIsTaskSelected('firewall') then
  begin
    // ports come from variables.env (kept on upgrade, or pre-seeded); defaults 80/443 without one
    if not Exec(ExpandConstant('{sys}\cmd.exe'), '/c C:\bunkerweb\usr\bin\bwctl.cmd firewall', 'C:\bunkerweb', SW_HIDE, ewWaitUntilTerminated, Code) or (Code <> 0) then
      RunPS('Remove-NetFirewallRule -Group ''BunkerWeb'' -ErrorAction SilentlyContinue; ' +
            'New-NetFirewallRule -Group ''BunkerWeb'' -DisplayName ''BunkerWeb HTTP/HTTPS'' -Direction Inbound -Protocol TCP -LocalPort 80,443 -Action Allow -Profile Any | Out-Null');
  end;

  if WizardIsTaskSelected('startservices') then
  begin
    RunPS('Start-Service bunkerweb-nginx');
    RunPS('Start-Service bunkerweb-scheduler');
    if WizardIsTaskSelected('webui') then
      RunPS('Start-Service bunkerweb-ui');
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Current: String;
  P: Integer;
begin
  if CurUninstallStep <> usPostUninstall then
    exit;
  if RegQueryStringValue(HKEY_LOCAL_MACHINE, 'SYSTEM\CurrentControlSet\Control\Session Manager\Environment', 'Path', Current) then
  begin
    P := Pos(';C:\bunkerweb\usr\bin', Current);
    if P > 0 then
    begin
      Delete(Current, P, Length(';C:\bunkerweb\usr\bin'));
      RegWriteExpandStringValue(HKEY_LOCAL_MACHINE, 'SYSTEM\CurrentControlSet\Control\Session Manager\Environment', 'Path', Current);
    end;
  end;
end;
