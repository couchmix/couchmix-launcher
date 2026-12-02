#Requires -Version 5.1
# Release template rendered with dev/render-installers.py.
& {
    $ErrorActionPreference = 'Stop'
    $tag = '@COUCHMIX_TAG@'
    $digest = '@COUCHMIX_SHA256@'
    if ($tag.StartsWith('@')) { throw 'Download install.ps1 from a versioned Couchmix release.' }
    # Environment variables and GetNativeSystemInfo can report x64 inside an
    # emulated PowerShell. Ask Windows for the native machine before downloading.
    if (!('Couchmix.NativeHost' -as [type])) {
        Add-Type -Namespace Couchmix -Name NativeHost -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("kernel32.dll")]
public static extern bool IsWow64Process2(System.IntPtr process, out ushort processMachine, out ushort nativeMachine);
'@
    }
    [uint16]$processMachine = 0
    [uint16]$nativeMachine = 0
    try {
        $identified = [Couchmix.NativeHost]::IsWow64Process2([IntPtr](-1), [ref]$processMachine, [ref]$nativeMachine)
    } catch { $identified = $false }
    if (!$identified) { throw 'Could not verify the native Windows architecture. Couchmix requires Windows x64.' }
    if ($nativeMachine -ne 0x8664) {
        $machine = if ($nativeMachine -eq 0xaa64) { 'ARM64' } else { '0x{0:X4}' -f $nativeMachine }
        throw "Couchmix on Windows requires an x64 (AMD64) host. Detected $machine."
    }
    $dest = Join-Path $env:LOCALAPPDATA 'couchmix'
    $stage = Join-Path $dest ([guid]::NewGuid().ToString('N'))
    function Download-Checked($url, $file, $sha) {
        $local = if ($env:COUCHMIX_ARTIFACT_DIR) { Join-Path $env:COUCHMIX_ARTIFACT_DIR ([IO.Path]::GetFileName($url)) }
        if ($local -and (Test-Path -LiteralPath $local -PathType Leaf)) {
            Copy-Item -LiteralPath $local -Destination $file
        } else {
            Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $file
        }
        if ((Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash -ne $sha) {
            throw "SHA-256 verification failed for $url"
        }
    }
    function Install-File($file) {
        $source = Join-Path $stage $file
        $target = Join-Path $dest $file
        (Get-Item -LiteralPath $source -Force).IsReadOnly = $false
        if ([IO.File]::Exists($target)) {
            # An earlier offline install may have copied the CD's read-only attribute.
            $old = Get-Item -LiteralPath $target -Force
            $readOnly = $old.IsReadOnly
            if ($readOnly) { $old.IsReadOnly = $false }
            try { [IO.File]::Replace($source, $target, [NullString]::Value) }
            catch { if ($readOnly) { $old.IsReadOnly = $true }; throw }
        }
        else { [IO.File]::Move($source, $target) }
    }
    $null = New-Item -ItemType Directory -Force -Path $stage
    try {
        Download-Checked "https://github.com/@COUCHMIX_REPOSITORY@/releases/download/$tag/couchmix.pyz" (Join-Path $stage 'couchmix.pyz') $digest
        $launcher = $null
        foreach ($bin in 'py.exe', 'python.exe', 'python3.exe') {
            $cmd = Get-Command $bin -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
            if (!$cmd -or ($bin -ne 'py.exe' -and $cmd.Source -like '*\Microsoft\WindowsApps\*')) { continue }
            $opt = @()
            if ($bin -eq 'py.exe') { $opt = @('-3') }
            try { & $cmd.Source @opt -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>$null }
            catch { continue }
            if ($LASTEXITCODE -eq 0) { $launcher = (@($bin) + $opt) -join ' '; break }
        }
        if (!$launcher) {
            $hash = '9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38'
            $runtime = 'python-3.13.17-amd64'
            $runtimeDir = Join-Path $dest $runtime
            if (!(Test-Path -LiteralPath (Join-Path $runtimeDir 'python.exe'))) {
                $archive = Join-Path $stage 'python.zip'
                Download-Checked 'https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip' $archive $hash
                $extracted = Join-Path $stage 'embedded'
                Expand-Archive -LiteralPath $archive -DestinationPath $extracted
                [IO.Directory]::Move($extracted, $runtimeDir)
            }
            $launcher = '"%~dp0' + $runtime + '\python.exe"'
        }
        $shim = "@echo off`r`nsetlocal DisableDelayedExpansion`r`nset NoDefaultCurrentDirectoryInExePath=1`r`n$launcher `"%~dp0couchmix.pyz`" %*`r`nexit /b %errorlevel%`r`n"
        [IO.File]::WriteAllText((Join-Path $stage 'couchmix.cmd'), $shim, [Text.Encoding]::ASCII)
        Install-File 'couchmix.pyz'
        Install-File 'couchmix.cmd'
        $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
        if (($userPath -split ';') -notcontains $dest) {
            [Environment]::SetEnvironmentVariable('Path', "${dest};$userPath", 'User')
        }
        if (($env:Path -split ';') -notcontains $dest) { $env:Path = "${dest};$env:Path" }
        Write-Output "Installed Couchmix $tag at $dest"
    } finally {
        Remove-Item -LiteralPath $stage -Recurse -Force
    }
}
