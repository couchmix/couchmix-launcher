"""Launcher deployment arguments and installer syntax."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest

LAUNCHER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class DeployTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="shell-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_deploy_sh_quotes_nowait_protects_host_and_escapes_ssh_args(self):
        repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(repo, "launcher"))
        os.makedirs(os.path.join(repo, "console", "pi"))
        shutil.copy2(os.path.join(LAUNCHER_DIR, "deploy.sh"), os.path.join(repo, "launcher", "deploy.sh"))

        calls = os.path.join(self.tmp, "calls.jsonl")

        bindir = os.path.join(self.tmp, "bin")
        os.mkdir(bindir)
        git_stub = os.path.join(bindir, "git")
        with open(git_stub, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\necho deadbeef1234\n")
        os.chmod(git_stub, 0o755)
        for tool in ("rsync", "ssh"):
            p = os.path.join(bindir, tool)
            with open(p, "w", encoding="utf-8") as f:
                f.write(f"#!/usr/bin/env bash\npython3 -c 'import json,sys; open(sys.argv[1],\"a\").write(json.dumps([\"{tool}\",sys.argv[2:]])+\"\\n\")' \"$FAKE_LOG\" \"$@\"\n")
            os.chmod(p, 0o755)

        env = {**os.environ, "PATH": bindir + os.pathsep + os.environ.get("PATH", ""), "FAKE_LOG": calls}
        bad = subprocess.run(
            ["bash", os.path.join(repo, "launcher", "deploy.sh"), "-oProxyCommand=bad"],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(bad.returncode, 2)

        marker = os.path.join(self.tmp, "never-created")
        tricky_arg = f"space 'quote' $(touch {marker})"
        res = subprocess.run(
            ["bash", os.path.join(repo, "launcher", "deploy.sh"), "user@example", "--units-only", tricky_arg],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(res.returncode, 0, f"stdout={res.stdout!r} stderr={res.stderr!r}")
        with open(calls, encoding="utf-8") as f:
            recorded = [json.loads(line) for line in f]
        self.assertIn("--", recorded[0][1])
        self.assertEqual(recorded[1][1][:2], ["--", "user@example"])
        ssh_argv = recorded[2][1]
        self.assertEqual(ssh_argv[:3], ["-t", "--", "user@example"])
        # Evaluate the remote command string under bash -c with a stub install-console.sh to prove $(touch ...) never executes!
        stub_install = os.path.join(self.tmp, "install-console.sh")
        with open(stub_install, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
        os.chmod(stub_install, 0o755)
        remote_cmd = ssh_argv[3].replace("bash couchmix-launcher/install-console.sh", f"sh {stub_install}")
        eval_res = subprocess.run(["bash", "-c", remote_cmd], capture_output=True, text=True, check=True)
        self.assertFalse(os.path.exists(marker))
        self.assertEqual(eval_res.stdout.splitlines(), ["--units-only", tricky_arg])

    def test_install_console_sh_parses(self):
        syntax = subprocess.run(["bash", "-n", os.path.join(LAUNCHER_DIR, "install-console.sh")], capture_output=True, text=True)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)


if __name__ == "__main__":
    unittest.main()
