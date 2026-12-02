#Requires -Version 5.1
# M0 Windows transport probe. Run in PowerShell with msb v0.8.4 installed.
# The guest returns a unique token read from a bind mount over loopback HTTP.
# Only its SIGTERM handler can write the matching save receipt.
[CmdletBinding()]
param(
    [ValidateSet('InitHandoff', 'Both', 'Direct', 'Managed', 'All')]
    [string]$Mode = 'Both',
    [switch]$Diagnostics,
    [switch]$Attached
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'Run this WHP probe on native Windows.' }

$image = 'docker.io/library/python@sha256:9ef1a599f863231c3d91e941389bfdc4a2d6070557243d54df1a4e57015b960e'
$guest = @'
import http.server
import os
from pathlib import Path
import signal
import sys
import time

state = Path("/probe")
token = (state / "request").read_bytes()

def record(filename):
    with (state / filename).open("wb") as receipt:
        receipt.write(token)
        receipt.flush()
        os.fsync(receipt.fileno())

def save(signum, frame):
    record("received-term")
    time.sleep(3)
    record("save-complete")
    sys.exit(0)

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(token)))
        self.end_headers()
        self.wfile.write(token)

signal.signal(signal.SIGTERM, save)
http.server.HTTPServer(("0.0.0.0", 5901), Handler).serve_forever()
'@
$guestInit = @'
import ctypes
import os
import signal
import subprocess
import sys
import time

RB_POWER_OFF = 0x4321fedc
libc = ctypes.CDLL(None, use_errno=True)
stopping = False

def on_term(signum, frame):
    global stopping
    stopping = True

signal.signal(signal.SIGTERM, on_term)
child = subprocess.Popen([sys.executable, "/probe/probe.py"])
child_exited = False

def reap():
    global child_exited
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
            if pid <= 0:
                break
            if pid == child.pid:
                child_exited = True
        except ChildProcessError:
            break

while not stopping and not child_exited:
    reap()
    time.sleep(0.05)

if not child_exited:
    try:
        os.kill(child.pid, signal.SIGTERM)
    except ProcessLookupError:
        child_exited = True

# The host timeout reports a stalled stop. Keep the guest alive while the
# application finishes its final save, including a delayed filesystem flush.
while not child_exited:
    reap()
    time.sleep(0.05)

libc.sync()
libc.reboot(RB_POWER_OFF)
time.sleep(60)
'@

function Test-Receipt($directory, $filename, $token) {
    $file = Join-Path $directory $filename
    return [IO.File]::Exists($file) -and [IO.File]::ReadAllText($file) -ceq $token
}

function Invoke-Probe([string]$case, $version, $osVersion, $arch) {
    $name = 'cmx-m0-' + [Guid]::NewGuid().ToString('N')
    $stateDir = Join-Path ([IO.Path]::GetTempPath()) $name
    $result = [ordered]@{
        mode = $case; attached = $Attached.IsPresent; osVersion = $osVersion; architecture = $arch
        powershell = "$($PSVersionTable.PSVersion)"; msb = $version
        bindAndLoopback = $false; savedBeforeStop = $null; stopSeconds = $null
        receivedTerm = $null; saveComplete = $null; passed = $false; error = $null; cleanupError = $null
    }
    $attempted = $false
    $created = $false
    $inStateDir = $false
    $owner = $null
    try {
        [void](New-Item -ItemType Directory -Path $stateDir)
        $created = $true
        Push-Location $stateDir
        $inStateDir = $true
        [IO.File]::WriteAllText((Join-Path $stateDir 'request'), $name)
        [IO.File]::WriteAllText((Join-Path $stateDir 'probe.py'), $guest)
        [IO.File]::WriteAllText((Join-Path $stateDir 'init.py'), $guestInit)
        $attempted = $true
        $logging = @()
        if ($Diagnostics) { $logging += '--info' }
        $settings = @('--name', $name, '--mount-dir', "${stateDir}:/probe", '-p', '127.0.0.1:5901:5901')
        if ($Attached) {
            # Keep msb and the WHP VM inside the CI job's normal process tree.
            # A separate call to msb stop below still owns the shutdown test.
            $start = [Diagnostics.ProcessStartInfo]::new((Get-Command msb).Source)
            if ($null -eq $start.PSObject.Properties['ArgumentList']) { throw 'Attached mode requires PowerShell 7.' }
            $start.UseShellExecute = $false
            $start.RedirectStandardInput = $true
            $arguments = @($logging) + @('run') + $settings
            if ($case -eq 'InitHandoff') {
                $arguments += @('--init', '/usr/local/bin/python3', '--init-arg', '/probe/init.py')
            }
            $guestCommand = if ($case -eq 'Direct') { 'exec python3 /probe/probe.py' } else { 'exec sleep 300' }
            $arguments += @('--entrypoint', '/bin/sh', $image, '--', '-c', "echo ready > /probe/owner-ready; $guestCommand")
            foreach ($argument in $arguments) { $start.ArgumentList.Add($argument) }
            $owner = [Diagnostics.Process]::Start($start)
            $owner.StandardInput.Close()
            $deadline = [DateTime]::UtcNow.AddSeconds(90)
            while (-not (Test-Path -LiteralPath (Join-Path $stateDir 'owner-ready'))) {
                if ($owner.HasExited) { throw "Attached msb run exited with code $($owner.ExitCode) before guest readiness." }
                if ([DateTime]::UtcNow -ge $deadline) { throw 'Attached guest did not become ready in 90 seconds.' }
                Start-Sleep -Milliseconds 200
            }
        } elseif ($case -eq 'InitHandoff') {
            & msb @logging create @settings --init /usr/local/bin/python3 --init-arg /probe/init.py $image | Out-Host
            if ($LASTEXITCODE -ne 0) { throw 'Failed to launch the WHP guest with PID 1 handoff.' }
        } elseif ($case -eq 'Direct') {
            & msb @logging run -d @settings --entrypoint python3 $image -- /probe/probe.py | Out-Host
            if ($LASTEXITCODE -ne 0) { throw 'Failed to launch the WHP guest.' }
        } else {
            & msb @logging create @settings $image | Out-Host
            if ($LASTEXITCODE -ne 0) { throw 'Failed to create the idle WHP guest.' }
        }
        if ($case -eq 'Managed') {
            $job = & msb exec -d $name -- python3 /probe/probe.py
            if ($LASTEXITCODE -ne 0 -or @($job).Count -ne 1 -or [string]::IsNullOrWhiteSpace($job)) {
                throw 'Detached msb exec did not return one job ID.'
            }
            $job = $job.Trim()
        }

        $deadline = [DateTime]::UtcNow.AddSeconds(30)
        $body = ''
        do {
            try {
                $body = (Invoke-WebRequest 'http://127.0.0.1:5901/' -UseBasicParsing -TimeoutSec 2).Content
            } catch {
                Start-Sleep -Milliseconds 250
            }
        } until ($body -ceq $name -or [DateTime]::UtcNow -ge $deadline)
        if ($body -cne $name) { throw 'HTTP did not return the token from the Windows bind mount.' }
        $listeners = @(Get-NetTCPConnection -State Listen -LocalPort 5901)
        if (!$listeners.Count -or @($listeners | Where-Object { $_.LocalAddress -ne '127.0.0.1' }).Count) {
            throw 'Port 5901 must be listening only on 127.0.0.1.'
        }
        $result.bindAndLoopback = $true
        if ([IO.File]::Exists((Join-Path $stateDir 'received-term')) -or
            [IO.File]::Exists((Join-Path $stateDir 'save-complete'))) {
            throw 'The guest started its save before the probe requested shutdown.'
        }

        if ($case -eq 'Managed') {
            & msb signal --job $job --signal TERM $name | Out-Host
            if ($LASTEXITCODE -ne 0) { throw 'Sending SIGTERM to the managed job failed.' }
            & msb wait --job $job -t 10s $name | Out-Host
            if ($LASTEXITCODE -ne 0) { throw 'Waiting for the managed job to exit failed.' }
            $result.savedBeforeStop = Test-Receipt $stateDir 'save-complete' $name
        }
        $timer = [Diagnostics.Stopwatch]::StartNew()
        & msb stop -t 30 $name | Out-Host
        $result.stopSeconds = [Math]::Round($timer.Elapsed.TotalSeconds, 3)
        if ($LASTEXITCODE -ne 0) { throw 'Graceful msb stop failed.' }
        $result.receivedTerm = Test-Receipt $stateDir 'received-term' $name
        $result.saveComplete = Test-Receipt $stateDir 'save-complete' $name
        if (!$result.receivedTerm -or !$result.saveComplete -or ($case -eq 'Managed' -and !$result.savedBeforeStop)) {
            throw 'A required SIGTERM or delayed save receipt is missing or incomplete.'
        }
        $result.passed = $true
    } catch {
        $result.error = $_.Exception.Message
        if ($Diagnostics -and $env:MSB_HOME) {
            $runtimeLog = Join-Path $env:MSB_HOME "sandboxes/$name/logs/runtime.log"
            if (Test-Path -LiteralPath $runtimeLog) { Get-Content -LiteralPath $runtimeLog -Tail 80 | Out-Host }
        }
    } finally {
        if ($inStateDir) { Pop-Location }
        try {
            if ($attempted) {
                & msb rm --force $name | Out-Host
                if ($LASTEXITCODE -ne 0) { throw "Verify that sandbox $name was removed. Probe files: $stateDir" }
            }
            if ($owner -and !$owner.WaitForExit(10000)) { throw 'The foreground msb owner did not exit after removal.' }
            if ($created) { Remove-Item -LiteralPath $stateDir -Recurse -Force }
        } catch {
            $result.cleanupError = $_.Exception.Message
            $result.passed = $false
        }
        if ($owner) { $owner.Dispose() }
    }
    return [pscustomobject]$result
}

$previousBackend = $env:MSB_BACKEND
try {
    $env:MSB_BACKEND = 'local'
    $version = & msb --version
    if ($LASTEXITCODE -ne 0 -or "$version" -notmatch '\b0\.8\.4\b') { throw "Expected msb 0.8.4, found $version" }
    & msb doctor
    if ($LASTEXITCODE -ne 0) { throw 'msb doctor failed. Check the WHP diagnostic before running the probe.' }
    try {
        $arch = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
    } catch {
        $arch = $env:PROCESSOR_ARCHITEW6432
        if (!$arch) { $arch = $env:PROCESSOR_ARCHITECTURE }
    }
    $osVersion = [Environment]::OSVersion.VersionString
    $cases = switch ($Mode) {
        'Both' { @('InitHandoff', 'Managed') }
        'All'  { @('InitHandoff', 'Managed', 'Direct') }
        default { @($Mode) }
    }
    $failed = @()
    foreach ($case in $cases) {
        $result = Invoke-Probe $case $version $osVersion $arch
        Write-Output ("M0-WHP-RESULT " + ($result | ConvertTo-Json -Compress))
        if (!$result.passed) { $failed += $case }
    }
    if ($failed.Count) { throw ("WHP probe failed for " + ($failed -join ', ') + ". See M0-WHP-RESULT above.") }
} finally {
    $env:MSB_BACKEND = $previousBackend
}
