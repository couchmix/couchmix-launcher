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
        # Substitute only the fixture archive's hash. Production pins also
        # identify which archive the fallback may accept on each architecture.
        for arch, pin in {
            "AMD64": "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38",
            "ARM64": "7b58787a047b400edbfcb539aa3cdb4e2ed77bf0f22cae42b7c01cedd7dd6614",
        }.items():
            with self.subTest(arch=arch):
                script = self.root / "pinned.ps1"
                contents = installer.read_text()
                self.assertIn(pin, contents)
                script.write_text(contents.replace(pin, hashlib.sha256(archive.read_bytes()).hexdigest()))
                env = dict(os.environ, LOCALAPPDATA=str(self.root / arch), FIXTURE=str(self.app), COUCHMIX_ARTIFACT_DIR="",
                           PYTHON_FIXTURE=sys.executable, ZIP_FIXTURE=str(archive),
                           PROCESSOR_ARCHITECTURE=arch, PROCESSOR_ARCHITEW6432="",
                           SCRIPT_FIXTURE=str(script))
                harness = r"""
$ErrorActionPreference = 'Stop'
$userPathBefore = [Environment]::GetEnvironmentVariable('Path', 'User')
function Invoke-WebRequest($Uri, $OutFile, [switch]$UseBasicParsing) {
    if ($Uri -eq 'https://github.com/couchmix/couchmix-launcher/releases/download/v1.2.3/couchmix.pyz') {
        Copy-Item $env:FIXTURE $OutFile
    } elseif ($Uri -eq "https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-$($env:PROCESSOR_ARCHITECTURE.ToLowerInvariant()).zip") {
        if ($env:CORRUPT) { [IO.File]::WriteAllText($OutFile, 'invalid archive') }
        else { Copy-Item $env:ZIP_FIXTURE $OutFile }
    } else { throw "unexpected URL $Uri" }
}
function Get-Command($Name, $CommandType, $ErrorAction) {
    if ($Name -eq 'python.exe' -and !$env:NO_PYTHON) {
        [pscustomobject]@{ Source = $env:PYTHON_FIXTURE }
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
                self.assertIn('python.exe "%~dp0couchmix.pyz"', (dst / "couchmix.cmd").read_text())
                env["NO_PYTHON"] = env["CORRUPT"] = "1"
                result = subprocess.run(cmd, env=env, text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("SHA-256 verification failed", result.stderr)
                self.assertEqual((dst / "couchmix.pyz").read_bytes(), self.app.read_bytes())
                del env["CORRUPT"]
                result = subprocess.run(cmd, env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                runtime = "python-3.13.17-" + arch.lower()
                self.assertIn(runtime, (dst / "couchmix.cmd").read_text())
                self.assertEqual((dst / runtime / "python.exe").read_text(), "fixture embedded runtime")
