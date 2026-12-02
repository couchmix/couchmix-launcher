# Run on a fresh Windows ARM64 runner with the rendered release candidate.
param(
    [Parameter(Mandatory)][string]$Kit,
    [Parameter(Mandatory)][string]$X64Receipt,
    [Parameter(Mandatory)][string]$Receipt
)
$ErrorActionPreference = 'Stop'
$kitDir = (Resolve-Path $Kit).Path
$x64 = Get-Content -Raw $X64Receipt | ConvertFrom-Json
$report = [IO.Path]::GetFullPath($Receipt)
$harness = Join-Path $PSScriptRoot 'release-native.py'
$dest = Join-Path $env:LOCALAPPDATA 'couchmix'
if (Test-Path $dest) { throw "Expected a fresh installer destination at $dest" }
if (Get-ChildItem $kitDir -Filter 'python-*-embed-*.zip') { throw 'Expected Python to be downloaded from python.org' }
if ($x64.sdk_host -ne 'x86_64-windows') { throw 'Expected the x64 Windows candidate receipt' }

Set-Location ([IO.Path]::GetTempPath())
# All Windows system utilities needed for pairing remain available, including OpenSSH.
$env:Path = "$env:SystemRoot\System32;$env:SystemRoot\System32\OpenSSH;$env:SystemRoot\System32\WindowsPowerShell\v1.0"
function Assert-NoSystemPython {
    foreach ($name in 'py.exe', 'python.exe', 'python3.exe') {
        if (Get-Command $name -CommandType Application -ErrorAction SilentlyContinue) { throw "Found $name on PATH" }
    }
}
Assert-NoSystemPython
$env:COUCHMIX_ARTIFACT_DIR = $kitDir
. (Join-Path $kitDir 'install.ps1')
Assert-NoSystemPython

$shim = (Get-Command couchmix.cmd -CommandType Application).Source
if ($shim -ne (Join-Path $dest 'couchmix.cmd')) { throw "Unexpected shim $shim" }
$interpreter = [regex]::Match((Get-Content -Raw $shim), '(?m)^"%~dp0(python-[\d.]+-arm64\\python\.exe)" "%~dp0couchmix\.pyz" %\*\r?$')
if (!$interpreter.Success) { throw 'The installed shim did not select its private ARM64 Python' }
$python = Join-Path $dest $interpreter.Groups[1].Value
$info = @'
import json, pathlib, struct, sys
exe = pathlib.Path(sys.executable).read_bytes()
offset, = struct.unpack_from("<I", exe, 0x3c)
machine, = struct.unpack_from("<H", exe, offset + 4)
assert exe[offset:offset+4] == b"PE\0\0" and machine == 0xaa64
assert pathlib.Path(sys.executable).with_name(f"python{sys.version_info.major}{sys.version_info.minor}._pth").is_file()
print(json.dumps(dict(version=sys.version.split()[0], executable=sys.executable, pe_machine=hex(machine))))
'@ | & $python -I -
if ($LASTEXITCODE -ne 0) { throw 'The installed executable is not an ARM64 embeddable runtime' }
$runtime = $info | ConvertFrom-Json
& $python $harness --kit $kitDir --arch arm64 --receipt $report
if ($LASTEXITCODE -ne 0) { throw 'Installed CLI verification failed' }
$result = Get-Content -Raw $report | ConvertFrom-Json
if ($result.cli_sha256 -ne $x64.cli_sha256) { throw 'The Windows x64 and ARM64 CLIs have different bytes' }
$result | Add-Member -NotePropertyName embedded_python -NotePropertyValue $runtime
$result | Add-Member -NotePropertyName windows_x64_cli_sha256 -NotePropertyValue $x64.cli_sha256
$result | ConvertTo-Json -Depth 8 | Tee-Object -FilePath $report
