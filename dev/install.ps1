#Requires -Version 5.1
# Release template rendered with dev/render-installers.py.
& {
    $ErrorActionPreference = 'Stop'
    $tag = '@COUCHMIX_TAG@'
    $digest = '@COUCHMIX_SHA256@'
    if ($tag.StartsWith('@')) { throw 'Download install.ps1 from a versioned Couchmix release.' }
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
            $arch = $env:PROCESSOR_ARCHITEW6432
            if (!$arch) { $arch = $env:PROCESSOR_ARCHITECTURE }
            $hash = @{
                AMD64 = '9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38'
                ARM64 = '7b58787a047b400edbfcb539aa3cdb4e2ed77bf0f22cae42b7c01cedd7dd6614'
            }[$arch]
            if (!$hash) { throw "No embedded Python for Windows $arch." }
            $runtime = "python-3.13.17-$($arch.ToLowerInvariant())"
            $runtimeDir = Join-Path $dest $runtime
            if (!(Test-Path -LiteralPath (Join-Path $runtimeDir 'python.exe'))) {
                $archive = Join-Path $stage 'python.zip'
                Download-Checked "https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-$($arch.ToLowerInvariant()).zip" $archive $hash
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
