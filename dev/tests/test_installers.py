"""Offline release and installer checks. PowerShell tests also run with pwsh on Unix."""
import hashlib
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipapp
import zipfile


DEV = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV))
render = runpy.run_path(str(DEV / "render-installers.py"))["render"]
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")

# Stand in for the Windows API when running the installer offline, including on Unix.
WINDOWS_API = r"""
Add-Type -Namespace Couchmix -Name NativeHost -MemberDefinition @'
public static bool IsWow64Process2(System.IntPtr handle, out ushort process, out ushort native) {
    process = ushort.Parse(System.Environment.GetEnvironmentVariable("FIXTURE_PROCESS"));
    native = ushort.Parse(System.Environment.GetEnvironmentVariable("FIXTURE_MACHINE"));
    return true;
}
'@
"""


class Installers(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "game developer"
        self.root.mkdir()
        self.dist = self.root / "dist"
        self.dist.mkdir()
        src = self.root / "src"
        src.mkdir()
        (src / "__main__.py").write_text("print('Couchmix fixture')\n")
        self.app = self.dist / "couchmix.pyz"
        zipapp.create_archive(src, self.app, interpreter="/usr/bin/env python3")
        render("v1.2.3", self.dist)

    def test_pins(self):
        digest = hashlib.sha256(self.app.read_bytes()).hexdigest()
        for name in ("install.sh", "install.ps1"):
            installer = (self.dist / name).read_text()
            self.assertIn(digest, installer)
            self.assertIn("v1.2.3", installer)
            self.assertNotIn("@COUCHMIX_", installer)
        with self.assertRaises(ValueError):
            render("latest", self.dist)
        with self.assertRaisesRegex(ValueError, "OWNER/REPO"):
            render("v1.2.3", self.dist, "company/../private")

    @unittest.skipUnless(os.name == "posix", "requires sh")
    def test_unix_install_update_and_checksums(self):
        curl = self.root / "curl"
        curl.write_text(
            '#!/bin/sh\nset -eu\n'
            'test "$4" = "https://github.com/couchmix/couchmix-launcher/releases/download/v1.2.3/couchmix.pyz"\n'
            'test "$5" = "-o"\ncp "$FIXTURE" "$6"\n'
        )
        curl.chmod(0o755)
        env = dict(os.environ, HOME=str(self.root), SHELL="/bin/bash", FIXTURE=str(self.app), COUCHMIX_ARTIFACT_DIR="",
                   PATH=os.pathsep.join([str(self.root), str(Path(sys.executable).parent), os.defpath]))
        installer = ["sh", str(self.dist / "install.sh")]
        for _ in range(2):
            subprocess.run(installer, env=env, check=True, capture_output=True)
        cli = self.root / ".local/bin/couchmix"
        self.assertEqual(subprocess.check_output([cli], env=env), b"Couchmix fixture\n")
        profile = (self.root / ".bashrc").read_text()
        self.assertEqual(profile.count("export PATH="), 1)
        self.assertEqual((self.root / ".profile").read_text(), profile)
        self.app.write_bytes(b"broken download")
        result = subprocess.run(installer, env=env, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"SHA-256", result.stderr)
        self.assertEqual(subprocess.check_output([cli], env=env), b"Couchmix fixture\n")

    @unittest.skipUnless(POWERSHELL, "requires Windows PowerShell or pwsh")
    def test_powershell_install_and_fallback(self):
        archive = self.root / "fixture.zip"
        with zipfile.ZipFile(archive, "w") as f:
            f.writestr("python.exe", "fixture embedded runtime")
        installer = self.dist / "install.ps1"
        pin = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
        script = self.root / "pinned.ps1"
        contents = installer.read_text()
        self.assertIn(pin, contents)
        script.write_text(contents.replace(pin, hashlib.sha256(archive.read_bytes()).hexdigest()))
        env = dict(os.environ, LOCALAPPDATA=str(self.root / "amd64"), FIXTURE=str(self.app), COUCHMIX_ARTIFACT_DIR="",
                   PYTHON_FIXTURE=sys.executable, ZIP_FIXTURE=str(archive),
                   FIXTURE_MACHINE=str(0x8664), FIXTURE_PROCESS="0",
                   SCRIPT_FIXTURE=str(script))
        harness = WINDOWS_API + r"""
$ErrorActionPreference = 'Stop'
$userPathBefore = [Environment]::GetEnvironmentVariable('Path', 'User')
function Invoke-WebRequest($Uri, $OutFile, [switch]$UseBasicParsing) {
    if ($Uri -eq 'https://github.com/couchmix/couchmix-launcher/releases/download/v1.2.3/couchmix.pyz') {
        Copy-Item $env:FIXTURE $OutFile
    } elseif ($Uri -eq 'https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip') {
        if ($env:CORRUPT) { [IO.File]::WriteAllText($OutFile, 'invalid archive') }
        else { Copy-Item $env:ZIP_FIXTURE $OutFile }
    } else { throw "unexpected URL $Uri" }
}
function Get-Command($Name, $CommandType, $ErrorAction, [switch]$All) {
    if ($Name -eq 'py.exe' -and $env:STORE_LAUNCHER) {
        [pscustomobject]@{ Source = $env:STORE_LAUNCHER }
    } elseif ($Name -eq 'python.exe' -and !$env:NO_PYTHON) {
        [pscustomobject]@{ Source = 'C:\Users\fixture\Microsoft\WindowsApps\python.exe' }
        if ($All) { [pscustomobject]@{ Source = $env:PYTHON_FIXTURE } }
    }
}
try {
    (Get-Item -LiteralPath $env:FIXTURE).IsReadOnly = $true
    $previous = Join-Path $env:LOCALAPPDATA 'couchmix/couchmix.pyz'
    if (Test-Path -LiteralPath $previous) { (Get-Item -LiteralPath $previous).IsReadOnly = $true }
    & $env:SCRIPT_FIXTURE
    if ((Get-Item -LiteralPath $previous).IsReadOnly) { throw 'Installed CLI inherited the fixture read-only attribute' }
}
finally {
    (Get-Item -LiteralPath $env:FIXTURE).IsReadOnly = $false
    [Environment]::SetEnvironmentVariable('Path', $userPathBefore, 'User')
}
"""
        cmd = [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", harness]
        result = subprocess.run(cmd, env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        dst = Path(env["LOCALAPPDATA"]) / "couchmix"
        self.assertIn(f'"{sys._base_executable}" "%~dp0couchmix.pyz"', (dst / "couchmix.cmd").read_text())
        env["NO_PYTHON"] = env["CORRUPT"] = "1"
        result = subprocess.run(cmd, env=env, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SHA-256 verification failed", result.stderr)
        self.assertEqual((dst / "couchmix.pyz").read_bytes(), self.app.read_bytes())
        del env["CORRUPT"]
        incomplete = dst / "python-3.13.17-amd64"
        incomplete.mkdir()
        (incomplete / "python.exe").write_bytes(b"partial")
        # A system py.exe can delegate to a Store interpreter. The base path
        # exists and passes the probe, but is unsuitable for a persistent shim.
        store = self.root / "WindowsApps" / "PythonSoftwareFoundation.Python" / "python.exe"
        store.parent.mkdir(parents=True)
        store.touch()
        launcher = self.root / "py-fixture.ps1"
        launcher.write_text("[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($env:STORE_BASE))\n"
                            "$global:LASTEXITCODE = 0\n")
        env.update(STORE_BASE=str(store), STORE_LAUNCHER=str(launcher))
        result = subprocess.run(cmd, env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        runtime = "python-3.13.17-amd64"
        self.assertIn(runtime, (dst / "couchmix.cmd").read_text())
        self.assertEqual((dst / runtime / "python.exe").read_text(), "fixture embedded runtime")

    @unittest.skipUnless(POWERSHELL, "requires Windows PowerShell or pwsh")
    def test_arm64_rejected_before_install_in_native_and_emulated_powershell(self):
        script = self.dist / "install.ps1"
        harness = WINDOWS_API + r"""
function Get-Command { throw 'Unexpected Python lookup' }
function Invoke-WebRequest { throw 'Unexpected download' }
& $env:SCRIPT_FIXTURE
"""
        for shell, machine in (("ARM64", 0), ("AMD64", 0x8664)):
            with self.subTest(shell=shell):
                env = dict(os.environ, LOCALAPPDATA=str(self.root), SCRIPT_FIXTURE=str(script),
                           FIXTURE_MACHINE=str(0xaa64), FIXTURE_PROCESS=str(machine),
                           PROCESSOR_ARCHITECTURE=shell, PROCESSOR_ARCHITEW6432="")
                result = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", harness],
                                        env=env, text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Windows requires an x64 (AMD64) host", result.stderr)
                self.assertIn("ARM64", result.stderr)
                self.assertFalse((self.root / "couchmix").exists())
