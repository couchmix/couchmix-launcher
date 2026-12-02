"""Offline packaging checks for the couchmix-1 cross SDK."""
import importlib.util
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

DEV = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("build_sysroot", DEV / "sdk/build-sysroot.py")
sdk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sdk)


class SysrootTests(unittest.TestCase):
    def test_deterministic_relocatable_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            tree = base / "moved sysroot"
            lib = tree / sdk.LIBDIR
            pc = lib / "pkgconfig/game.pc"
            pc.parent.mkdir(parents=True)
            pc.write_text("prefix=/usr\nlibdir=/usr/lib/aarch64-linux-gnu\n"
                          "includedir=${prefix}/include\nName: game\nDescription: example\n"
                          "Version: 1\nLibs: -L${libdir} -lgame\nCflags: -I${includedir}/game\n")
            binary = lib / "libgame.so.1.2"
            binary.write_bytes(b"abc" * 90_000)
            (tree / "usr/bin").mkdir()
            links = {sdk.LIBDIR + "/libgame.so": sdk.LIBDIR + "/libgame.so.1",
                     sdk.LIBDIR + "/libgame.so.1": sdk.LIBDIR + "/libgame.so.1.2"}
            sdk.materialize_links(tree, links)
            self.assertEqual(binary.read_bytes(), (lib / "libgame.so.1").read_bytes())
            self.assertEqual((lib / "libgame.so").read_text(), "INPUT ( libgame.so.1.2 )\n")
            sdk.relocate_pc(pc, tree)
            self.assertIn("prefix=${pcfiledir}/../../..\n", pc.read_text())
            self.assertIn("libdir=${prefix}/lib/aarch64-linux-gnu", pc.read_text())
            host_tool = shutil.which("pkg-config") or shutil.which("pkgconf")
            if host_tool:
                args = subprocess.check_output([sys.executable, DEV / "sdk/pkg_config.py", "--cflags", "--libs", "game"], env={
                    **os.environ, "PKG_CONFIG_PATH": "", "PKG_CONFIG_LIBDIR": str(pc.parent),
                    "COUCHMIX_HOST_PKG_CONFIG": host_tool, "COUCHMIX_SYSROOT": str(tree),
                    "PKG_CONFIG_SYSROOT_DIR": str(tree)}, text=True)
                flags = shlex.split(args)
                self.assertIn("-lgame", flags)
                self.assertEqual([Path(f[2:]).resolve() for f in flags if f.startswith("-I")],
                                 [(tree / "usr/include/game").resolve()])
                self.assertEqual([Path(f[2:]).resolve() for f in flags if f.startswith("-L")], [lib.resolve()])
            outputs = []
            for build in range(2):
                os.utime(binary, (100 + build, 100 + build))
                tar = base / f"{build}.tar"
                archive = base / f"{build}.tar.zst"
                sdk.pack_tar(tree, tar)
                with tarfile.open(tar) as stream:
                    self.assertTrue(stream.getmember("usr/bin").isdir())
                    self.assertTrue(all((m.isfile() or m.isdir()) and m.mtime == 0 for m in stream))
                if shutil.which("zstd"):
                    sdk.write_zstd(tar, archive)
                    self.assertLess(archive.stat().st_size, tar.stat().st_size // 8)
                    decoded = subprocess.check_output(["zstd", "-qd", "-c", archive])
                    self.assertEqual(decoded, tar.read_bytes())
                outputs.append(sdk.sha256(archive if archive.exists() else tar))
            self.assertEqual(outputs[0], outputs[1])

    def test_debian_libc_is_excluded(self):
        self.assertIn("libc6-dev", sdk.SKIP)
        self.assertIn("libsdl3-dev", sdk.DEV_PACKAGES)

    def test_windows_case_collisions_fail_the_release_build(self):
        if os.path.normcase("a") == os.path.normcase("A"):
            self.skipTest("requires a case sensitive filesystem")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "tree"
            root.mkdir()
            (root / "foo.h").touch()
            (root / "Foo.h").touch()
            if len(list(root.iterdir())) < 2:
                self.skipTest("requires a case sensitive filesystem")
            with self.assertRaisesRegex(ValueError, "case-insensitive"):
                sdk.pack_tar(root, Path(tmp) / "out.tar")
