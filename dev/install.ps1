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
        # Select the base interpreter, so installing from a temporary venv or
        # changing PATH later cannot redirect the shim. ASCII output preserves
        # Unicode paths across Windows PowerShell's native output encoding.
        $probe = 'import base64,sys,ssl,zipfile; assert sys.version_info >= (3,11) and sys.maxsize>2**32; print(base64.b64encode(sys._base_executable.encode()).decode())'
        :findPython foreach ($bin in 'py.exe', 'python.exe', 'python3.exe') {
            foreach ($cmd in (Get-Command $bin -All -CommandType Application -ErrorAction SilentlyContinue)) {
                if ($cmd.Source -match '[/\\]WindowsApps[/\\]') { continue }
                $options = @()
                if ($bin -eq 'py.exe') { $options = @('-3') }
                try {
                    $encoded = & $cmd.Source @options -I -c $probe 2>$null
                    if ($LASTEXITCODE -ne 0 -or !$encoded) { continue }
                    $base = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encoded))
                    if ($base -match '[/\\]WindowsApps[/\\]' -or
                        ![IO.Path]::IsPathRooted($base) -or ![IO.File]::Exists($base)) { continue }
                    $launcher = '"' + $base.Replace('%', '%%') + '"'
                    break findPython
                } catch { continue }
            }
        }
        if (!$launcher) {
            # Environment variables and GetNativeSystemInfo can report x64 inside an
            # emulated PowerShell. Ask Windows for the native machine to pick the runtime.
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
            if (!$identified) { throw 'Could not identify the native Windows architecture. Install 64-bit Python 3.11 or newer and re-run install.ps1.' }
            if ($nativeMachine -eq 0x8664) {
                $arch = 'amd64'
                $hash = '9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38'
            } elseif ($nativeMachine -eq 0xaa64) {
                $arch = 'arm64'
                $hash = '7b58787a047b400edbfcb539aa3cdb4e2ed77bf0f22cae42b7c01cedd7dd6614'
            } else {
                throw ("Couchmix needs 64-bit Python 3.11 or newer (no embedded runtime for machine 0x{0:X4})." -f $nativeMachine)
            }
            $runtime = "python-3.13.17-$arch"
            $runtimeDir = Join-Path $dest $runtime
            $complete = Join-Path $runtimeDir '.couchmix-archive-sha256'
            if (!(Test-Path -LiteralPath (Join-Path $runtimeDir 'python.exe') -PathType Leaf) -or
                !(Test-Path -LiteralPath $complete -PathType Leaf) -or
                [IO.File]::ReadAllText($complete) -ne $hash) {
                $archive = Join-Path $stage 'python.zip'
                Download-Checked "https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-$arch.zip" $archive $hash
                $extracted = Join-Path $stage 'embedded'
                Expand-Archive -LiteralPath $archive -DestinationPath $extracted
                [IO.File]::WriteAllText((Join-Path $extracted '.couchmix-archive-sha256'), $hash)
                if ([IO.Directory]::Exists($runtimeDir)) {
                    [IO.Directory]::Move($runtimeDir, (Join-Path $stage 'old-runtime'))
                }
                [IO.Directory]::Move($extracted, $runtimeDir)
            }
            $launcher = '"%~dp0' + $runtime + '\python.exe"'
        }
        # Wrap invocation + exit in a parenthesized block so cmd.exe parses
        # both lines into memory before running Python (safe when `couchmix
        # upgrade` replaces couchmix.cmd with a file of different length).
        $preamble = ''
        $invoke = $launcher
        if ($launcher -match '[^\x00-\x7f]') {
            # cmd parses each top-level line under the active code page. Read
            # the UTF-8 literal, then restore the caller's code page before exec.
            $preamble = (@(
                'for /f "tokens=2 delims=:. " %%p in (''chcp'') do set "_cmx_cp=%%p"'
                'chcp 65001 >nul'
                ('set "_cmx_python=' + $base.Replace('%', '%%') + '"')
                'if defined _cmx_cp chcp %_cmx_cp% >nul'
            ) -join "`r`n") + "`r`n"
            $invoke = '"%_cmx_python%"'
        }
        $shim = "@echo off`r`nsetlocal EnableDelayedExpansion`r`nset `"ERRORLEVEL=`"`r`nsetlocal DisableDelayedExpansion`r`nset NoDefaultCurrentDirectoryInExePath=1`r`n$preamble(`r`n$invoke -I `"%~dp0couchmix.pyz`" %*`r`nendlocal`r`nexit /b !errorlevel!`r`n)`r`n"
        [IO.File]::WriteAllText((Join-Path $stage 'couchmix.cmd'), $shim, [Text.UTF8Encoding]::new($false))
        Install-File 'couchmix.pyz'
        Install-File 'couchmix.cmd'
        $compShell = $null
        if ([Environment]::OSVersion.Platform -eq 'Win32NT') {
            # Preserve unexpanded %VAR% entries and REG_EXPAND_SZ.
            $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
            try {
                $raw = $key.GetValue('Path', $null, 'DoNotExpandEnvironmentNames')
                $kind = if ($null -eq $raw) { 'ExpandString' } else { $key.GetValueKind('Path') }
                if (([Environment]::ExpandEnvironmentVariables([string]$raw) -split ';') -notcontains $dest) {
                    $updated = if ([string]::IsNullOrEmpty($raw)) { $dest } else { "${dest};$raw" }
                    $key.SetValue('Path', $updated, $kind)
                    if (!('Couchmix.EnvironmentUpdate' -as [type])) {
                        Add-Type -Namespace Couchmix -Name EnvironmentUpdate -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("user32.dll", CharSet=System.Runtime.InteropServices.CharSet.Unicode)]
public static extern System.IntPtr SendMessageTimeout(System.IntPtr hwnd, uint msg, System.UIntPtr wp, string lp, uint flags, uint timeout, out System.UIntPtr result);
'@
                    }
                    $result = [UIntPtr]::Zero
                    [void][Couchmix.EnvironmentUpdate]::SendMessageTimeout(
                        [IntPtr]0xffff, 0x1a, [UIntPtr]::Zero, 'Environment', 2, 1000, [ref]$result)
                }
            } finally { $key.Dispose() }
            try {
                $compOut = & (Join-Path $dest 'couchmix.cmd') completion --install powershell 2>&1
                if ($LASTEXITCODE -ne 0) {
                    $detail = ($compOut | Out-String).Trim()
                    throw $(if ($detail) { $detail } else { "Exit code $LASTEXITCODE" })
                }
                if (($compOut | Out-String) -match 'Installed (\S+) completions in ') {
                    $compShell = $Matches[1]
                }
            } catch {
                $global:LASTEXITCODE = 0
                Write-Warning "PowerShell completion setup failed ($_). Run couchmix completion --install powershell to retry."
            }
        }
        if (($env:Path -split ';') -notcontains $dest) { $env:Path = "${dest};$env:Path" }
        $useAnsi = (![Console]::IsOutputRedirected -and !$env:NO_COLOR -and
            ($PSVersionTable.PSVersion.Major -ge 7 -or $env:WT_SESSION -or $env:TERM_PROGRAM))
        $esc = [char]27
        $cReset = if ($useAnsi) { "$esc[0m" } else { '' }
        $cBold = if ($useAnsi) { "$esc[1m" } else { '' }
        $cDim = if ($useAnsi) { "$esc[2m" } else { '' }
        $cCyan = if ($useAnsi) { "$esc[36m" } else { '' }
        $mark = if ($useAnsi -and [Console]::OutputEncoding.CodePage -eq 65001) { "$esc[1;32m$([char]0x2713)$cReset " } else { '' }
        Write-Output ''
        Write-Output "${mark}${cBold}Installed Couchmix ${tag}${cReset}"
        Write-Output "  ${cDim}Binary${cReset}       $dest"
        if ($compShell) {
            Write-Output "  ${cDim}Completions${cReset}  $compShell"
        }
        Write-Output ''
        Write-Output "${cBold}Next steps${cReset}"
        Write-Output "  ${cDim}Start a game from the starter project${cReset}"
        Write-Output "    ${cCyan}couchmix new my-game${cReset}"
        Write-Output "    ${cCyan}cd my-game${cReset}"
        Write-Output ''
        Write-Output "  ${cDim}Run it on your Couchmix TV${cReset}"
        Write-Output "    ${cCyan}couchmix dev${cReset}"
        Write-Output ''
        Write-Output "  ${cDim}First time? Set up the TV: flash an SD card, then couchmix prepare-card${cReset}"
        Write-Output "    ${cCyan}https://github.com/couchmix/couchmix-launcher/blob/main/dev/README.md#install-and-pair${cReset}"
        Write-Output ''
        Write-Output "  ${cDim}See project commands (new, init, dev, check, push)${cReset}"
        Write-Output "    ${cCyan}couchmix --help${cReset}"
        Write-Output ''
    } finally {
        Remove-Item -LiteralPath $stage -Recurse -Force
    }
}
