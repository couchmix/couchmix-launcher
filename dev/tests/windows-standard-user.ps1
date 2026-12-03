# Exercise the installed Windows CLI as a disposable, non-administrator user on a hosted runner.
[CmdletBinding()]
param([string]$Kit, [string]$Output, [string]$Baseline, [switch]$Worker)
$ErrorActionPreference = 'Stop'

if ($Worker) {
    trap { Write-Output $_.Exception.Message; Write-Output $_.ScriptStackTrace; exit 1 }
    $stage = $PSScriptRoot
    $env:PSModulePath = "$env:WINDIR\System32\WindowsPowerShell\v1.0\Modules;$env:ProgramFiles\WindowsPowerShell\Modules"
    $cfg = Get-Content -LiteralPath "$stage/settings.json" -Raw | ConvertFrom-Json
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if ($identity.User.Value -ne $cfg.sid -or $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'The CLI smoke test requires the disposable standard account.'
    }
    $env:USERPROFILE = [Environment]::GetFolderPath('UserProfile', 'DoNotVerify')
    if (!$env:USERPROFILE) { throw 'The standard user profile was not loaded.' }
    # On a newly created profile the first GUI login may not have created
    # AppData yet. GetFolderPath's default verification returns an empty path.
    $env:LOCALAPPDATA = Join-Path $env:USERPROFILE 'AppData\Local'
    $env:APPDATA = Join-Path $env:USERPROFILE 'AppData\Roaming'
    [void][IO.Directory]::CreateDirectory($env:LOCALAPPDATA)
    [void][IO.Directory]::CreateDirectory($env:APPDATA)
    $env:TEMP = "$stage/temp"
    $env:TMP = $env:TEMP
    if (!(Test-Path -LiteralPath $cfg.python)) { throw "The standard user cannot read the test Python: $($cfg.python)" }
    $env:PATH = "$(Split-Path -Parent $cfg.python);$env:WINDIR/System32/OpenSSH;$env:PATH"
    if (Test-Path "$stage/baseline") {
        $env:COUCHMIX_ARTIFACT_DIR = "$stage/baseline"
        & "$stage/baseline/install.ps1"
        $env:XDG_CONFIG_HOME = "$stage/control-config"
        $reply = & couchmix.cmd pair --json --console 127.0.0.1 --port 1
        $status = $LASTEXITCODE
        $detail = ($reply | ConvertFrom-Json).error
        if ($status -ne 1 -or $detail -notmatch 'icacls.exe' -or $detail -notmatch '/restore' -or $detail -notmatch '1300') {
            throw "The previous CLI did not reproduce the expected ACL failure. Exit $status. $reply"
        }
        $sha = (Get-FileHash -Algorithm SHA256 "$stage/baseline/couchmix.pyz").Hash.ToLowerInvariant()
        @{cli_sha256=$sha; account='standard user'; pair='icacls /restore returned exit code 1300'} |
            ConvertTo-Json | Out-File "$stage/results/original-pair.json" -Encoding utf8
        Remove-Item Env:XDG_CONFIG_HOME
    }
    $env:COUCHMIX_ARTIFACT_DIR = "$stage/kit"
    & "$stage/kit/install.ps1"
    & $cfg.python "$stage/install-smoke.py" --kit "$stage/kit" --arch x64 --receipt "$stage/results/install-smoke.json" --cart "$stage/hello_sdl3.cmx"
    exit $LASTEXITCODE
}

$stage = Join-Path $env:ProgramData ("couchmix-kit-" + [guid]::NewGuid().ToString('N'))
$login = 'cmx' + [guid]::NewGuid().ToString('N').Substring(0, 12)
$password = ConvertTo-SecureString ([guid]::NewGuid().ToString('N') + 'kD7!') -AsPlainText -Force
$account = New-LocalUser -Name $login -Password $password -Description 'Disposable Couchmix kit verification'
try {
    $null = New-Item $stage -ItemType Directory
    foreach ($dir in 'kit','temp','results') { $null = New-Item "$stage/$dir" -ItemType Directory }
    Copy-Item "$Kit/*" -Destination "$stage/kit"
    if ($Baseline) {
        $null = New-Item "$stage/baseline" -ItemType Directory
        Copy-Item "$Baseline/install.ps1","$Baseline/couchmix.pyz" -Destination "$stage/baseline"
    }
    Copy-Item $PSCommandPath,"$PSScriptRoot/install-smoke.py","$PSScriptRoot/../kit_source.py","$PSScriptRoot/../../console/carts/out/hello_sdl3.cmx","$PSScriptRoot/../../console/carts/out/hello_sdl3.cmx.json" -Destination $stage
    $python = (& python.exe -c 'import sys; print(sys.executable)').Trim()
    if (!$python -or !(Test-Path -LiteralPath $python)) { throw 'Could not locate the configured native Python.' }
    @{sid=$account.SID.Value; python=$python} |
        ConvertTo-Json | Set-Content "$stage/settings.json"
    & icacls.exe $stage /grant ("*" + $account.SID.Value + ':(OI)(CI)M') /q
    if ($LASTEXITCODE -ne 0) { throw 'Could not grant access to the isolated test directory.' }
    $credential = New-Object Management.Automation.PSCredential("$env:COMPUTERNAME\$login", $password)
    $shell = "$env:WINDIR/System32/WindowsPowerShell/v1.0/powershell.exe"
    $process = Start-Process -FilePath $shell -Credential $credential -LoadUserProfile -WorkingDirectory $stage -Wait -PassThru `
        -ArgumentList '-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',"$stage/windows-standard-user.ps1",'-Worker' `
        -RedirectStandardOutput "$stage/stdout" -RedirectStandardError "$stage/stderr"
    Get-Content "$stage/stdout","$stage/stderr"
    if ($process.ExitCode -ne 0) { throw "Standard-user smoke test exited $($process.ExitCode)." }
    $null = New-Item $Output -ItemType Directory -Force
    Copy-Item "$stage/results/*" -Destination $Output -Recurse -Force
} finally {
    Remove-LocalUser -SID $account.SID
    Get-CimInstance Win32_UserProfile -Filter "SID = '$($account.SID.Value)'" | Remove-CimInstance
    if (Test-Path $stage) { Remove-Item $stage -Force -Recurse }
}
