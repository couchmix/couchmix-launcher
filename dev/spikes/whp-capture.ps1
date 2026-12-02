# Run from the CMXPROBE CD in the Windows test guest.
$ErrorActionPreference = 'Stop'
$token = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'REQUEST.TXT'))
$dest = @(foreach ($volume in Get-Volume -FileSystemLabel CMXRESULT) {
    if ($volume.DriveLetter) {
        $root = '{0}:\' -f $volume.DriveLetter
        $request = Join-Path $root 'REQUEST.TXT'
        if ([IO.File]::Exists($request) -and [IO.File]::ReadAllText($request) -ceq $token) { $root }
    }
})
if ($dest.Count -ne 1) { throw 'Could not identify the receipt disk for this probe CD.' }
$file = Join-Path $dest[0] 'RESULT.TXT'
$utf8 = New-Object Text.UTF8Encoding($false)
[IO.File]::WriteAllText($file, '', $utf8)
& (Join-Path $PSScriptRoot 'm0-windows.ps1') -Mode Both | ForEach-Object {
    Write-Host $_
    if ($_ -is [string] -and $_.StartsWith('M0-WHP-RESULT ')) {
        [IO.File]::AppendAllText($file, $_.Substring('M0-WHP-RESULT '.Length) + "`r`n", $utf8)
    }
}
