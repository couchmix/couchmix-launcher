# Run on a fresh Windows x64 or ARM64 runner with the rendered release candidate.
param(
    [Parameter(Mandatory)][string]$Kit,
    [Parameter(Mandatory)][ValidateSet('x64', 'arm64')][string]$Arch,
    [Parameter(Mandatory)][string]$Receipt
)
$ErrorActionPreference = 'Stop'
$runtimeArch = @{x64 = 'amd64'; arm64 = 'arm64'}[$Arch]
$peMachine = @{x64 = 0x8664; arm64 = 0xaa64}[$Arch]
$kitDir = (Resolve-Path $Kit).Path
$report = [IO.Path]::GetFullPath($Receipt)
$harness = Join-Path $PSScriptRoot 'install-smoke.py'
$dest = Join-Path $env:LOCALAPPDATA 'couchmix'
if (Test-Path $dest) { throw "Expected a fresh installer destination at $dest" }
if (Get-ChildItem $kitDir -Filter 'python-*-embed-*.zip') { throw 'Expected Python to be downloaded from python.org' }

Set-Location ([IO.Path]::GetTempPath())
# All Windows system utilities needed for pairing remain available, including OpenSSH.
$env:Path = "$env:SystemRoot\System32;$env:SystemRoot\System32\OpenSSH;$env:SystemRoot\System32\WindowsPowerShell\v1.0"
function Assert-NoSystemPython {
    foreach ($name in 'py.exe', 'python.exe', 'python3.exe') {
        if (Get-Command $name -CommandType Application -ErrorAction SilentlyContinue) { throw "Found $name on PATH" }
    }
}
Assert-NoSystemPython
# Verify interrupted extraction recovery and preservation of unexpanded
# registry entries on this disposable native runner.
$partial = Join-Path $dest "python-3.13.17-$runtimeArch"
[void][IO.Directory]::CreateDirectory($partial)
[IO.File]::WriteAllText((Join-Path $partial 'python.exe'), 'incomplete')
$key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
try {
    $raw = $key.GetValue('Path', '', 'DoNotExpandEnvironmentNames')
    $key.SetValue('Path', "%LOCALAPPDATA%\fixture;$raw", 'ExpandString')
} finally { $key.Dispose() }
$env:COUCHMIX_ARTIFACT_DIR = $kitDir
. (Join-Path $kitDir 'install.ps1')
$key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment')
try {
    if ($key.GetValueKind('Path') -ne 'ExpandString' -or
        $key.GetValue('Path', '', 'DoNotExpandEnvironmentNames') -cne "${dest};%LOCALAPPDATA%\fixture;$raw") {
        throw 'Installer changed the type or expanded the user Path.'
    }
} finally { $key.Dispose() }
Assert-NoSystemPython

$shim = (Get-Command couchmix.cmd -CommandType Application).Source
if ($shim -ne (Join-Path $dest 'couchmix.cmd')) { throw "Unexpected shim $shim" }
$interpreter = [regex]::Match((Get-Content -Raw $shim), '(?m)^"%~dp0(python-[\d.]+-' + $runtimeArch + '\\python\.exe)" -I "%~dp0couchmix\.pyz" %\*\r?$')
if (!$interpreter.Success) { throw "The installed shim did not select its private $Arch Python" }
$python = Join-Path $dest $interpreter.Groups[1].Value
$info = @'
import json, pathlib, struct, sys
exe = pathlib.Path(sys.executable).read_bytes()
offset, = struct.unpack_from("<I", exe, 0x3c)
machine, = struct.unpack_from("<H", exe, offset + 4)
assert exe[offset:offset+4] == b"PE\0\0" and machine == int(sys.argv[1])
assert pathlib.Path(sys.executable).with_name(f"python{sys.version_info.major}{sys.version_info.minor}._pth").is_file()
print(json.dumps(dict(version=sys.version.split()[0], executable=sys.executable, pe_machine=hex(machine))))
'@ | & $python -I - $peMachine
if ($LASTEXITCODE -ne 0) { throw "Expected a Windows $Arch embeddable runtime" }
$runtime = $info | ConvertFrom-Json
& $python $harness --kit $kitDir --arch $Arch --receipt $report
if ($LASTEXITCODE -ne 0) { throw 'Installed CLI verification failed' }
$result = Get-Content -Raw $report | ConvertFrom-Json
$result | Add-Member -NotePropertyName embedded_python -NotePropertyValue $runtime
$result | ConvertTo-Json -Depth 8 | Tee-Object -FilePath $report
