"""Offline cache/audit checks. Set COUCHMIX_TEST_SDK=1 for real C and C++ cross-builds."""
import hashlib
import io
import json
import lzma
import os
import runpy
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock
import zipfile

DEV = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV))
sys.path.insert(0, str(DEV.parent / "console"))
from runner import manifest, pack
from sdk import artifacts, host, pkg_config, toolchain
from test_tool import elf, make_tree


class SDK(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_release_hosts(self):
        pins = toolchain._pin("zig.json")
        expected = {"x86_64-windows", "x86_64-linux", "aarch64-linux", "x86_64-macos", "aarch64-macos"}
        self.assertEqual(set(pins["hosts"]), expected)
        seen = set()
        for system in ("Windows", "Linux", "Darwin"):
            for cpu in ("AMD64", "ARM64"):
                if system == "Windows" and cpu == "ARM64":
                    with self.assertRaisesRegex(RuntimeError, "Windows requires an x64"):
                        toolchain._host(system, cpu)
                    continue
                pin = pins["hosts"][toolchain._host(system, cpu)]
                self.assertRegex(pin["sha256"], "^[a-f0-9]{64}$")
                self.assertIn("/" + pins["version"] + "/", pin["url"])
                seen.add(pin["sha256"])
        self.assertEqual(len(seen), len(expected))

    def test_macos_helpers_select_zigs_bundled_darwin_sdk(self):
        with mock.patch.object(sys, "platform", "darwin"):
            for machine, zig_arch in (("arm64", "aarch64"), ("x86_64", "x86_64")):
                with mock.patch.object(host.platform, "machine", return_value=machine):
                    self.assertEqual(host.macos_helper_target(), ["-target", zig_arch + "-macos.11.0"])
        with mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(host.macos_helper_target(), [])

    def test_emulated_windows_x64_rejected_before_sdk_download(self):
        with mock.patch.object(toolchain.platform, "system", return_value="Windows"), \
                mock.patch.object(toolchain.platform, "machine", return_value="AMD64"), \
                mock.patch.object(toolchain, "windows_arch", return_value="aarch64"), \
                mock.patch.object(artifacts, "install") as install:
            with self.assertRaisesRegex(RuntimeError, "Windows requires an x64"):
                toolchain.build_environment()
        install.assert_not_called()

    def test_verified_archive_cache(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            info = tarfile.TarInfo("usr/lib/libSDL3.so")
            data = b"INPUT ( libSDL3.so.0 )"
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        archive = self.root / "root.tar.xz"
        archive.write_bytes(lzma.compress(buf.getvalue()))
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        pin = {"url": "https://example.invalid/" + archive.name, "sha256": digest}
        cache = self.root / "cache"
        progress = mock.Mock()
        size = archive.stat().st_size
        with mock.patch.dict(os.environ, COUCHMIX_ARTIFACT_DIR=str(self.root)):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                artifacts.install(cache, dict(pin, sha256="0" * 64))
            self.assertFalse(any(cache.iterdir()))
            target = artifacts.install(cache, pin, label="sysroot", progress=progress)
            progress.assert_has_calls([mock.call("Downloading sysroot", 0, None),
                                       mock.call("Downloading sysroot", 0, size),
                                       mock.call("Downloading sysroot", size, size),
                                       mock.call("Extracting sysroot", None, None)])
            library = target / "usr/lib/libSDL3.so"
            self.assertEqual(library.read_bytes(), data)
            self.assertFalse(library.is_symlink())
            archive.unlink()
            progress.reset_mock()
            self.assertEqual(artifacts.install(cache, pin, label="sysroot", progress=progress), target)
            progress.assert_called_once_with("Using cached sysroot", None, None)

    def test_installed_zstd_precedes_zig_helper(self):
        archive = self.root / "root.tar.zst"
        archive.write_bytes(b"compressed")
        with mock.patch.dict(sys.modules, compression=None), \
                mock.patch.object(artifacts.shutil, "which", return_value="/bin/zstd") as which, \
                mock.patch.object(subprocess, "run") as compile_helper, \
                mock.patch.object(subprocess, "Popen") as popen:
            child = popen.return_value.__enter__.return_value
            child.stdout = io.BytesIO(b"decompressed")
            child.wait.return_value = 0
            with artifacts._tar_stream(archive, archive.name, self.root / "zig") as stream:
                self.assertEqual(stream.read(), b"decompressed")
            which.assert_called_once_with("zstd")
            self.assertEqual(popen.call_args.args[0], ["/bin/zstd", "-qd", "-c"])
            compile_helper.assert_not_called()

    def test_broken_zstd_retries_verified_archive_in_a_fresh_tree(self):
        def tar(files):
            data = io.BytesIO()
            with tarfile.open(fileobj=data, mode="w") as archive:
                for name, content in files.items():
                    info = tarfile.TarInfo(name)
                    info.size = len(content)
                    archive.addfile(info, io.BytesIO(content))
            return data.getvalue()

        def decoder(command, **kwargs):
            self.assertNotIn(kwargs["stderr"], (None, subprocess.PIPE))
            manager = mock.MagicMock()
            child = manager.__enter__.return_value
            if command[0] == "system-zstd":
                child.stdout = io.BytesIO(tar({"stale": b"", "lib/game": b"partial"}))
                child.wait.return_value = 1
            else:
                self.assertTrue(Path(command[0]).name.startswith("unzstd"))
                child.stdout = io.BytesIO(tar({"lib/game": b"complete"}))
                child.wait.return_value = 0
            return manager

        archive = self.root / "sysroot.tar.zst"
        archive.write_bytes(b"verified input")
        pin = {"url": "https://example.invalid/sysroot.tar.zst",
               "sha256": hashlib.sha256(archive.read_bytes()).hexdigest()}
        staging = self.root / "private"
        staging.mkdir()
        with mock.patch.dict(sys.modules, compression=None), \
                mock.patch.dict(os.environ, COUCHMIX_ARTIFACT_DIR=str(self.root)), \
                mock.patch.object(artifacts.shutil, "which", return_value="system-zstd"), \
                mock.patch.object(artifacts, "build_host_helper") as compile_helper, \
                mock.patch.object(subprocess, "Popen", side_effect=decoder):
            result = artifacts.install(self.root / "cache", pin, zig=Path("zig"), staging=staging)
            compile_helper.assert_called_once()
            self.assertEqual(result.parent, self.root / "cache")
            self.assertEqual((result / "lib/game").read_bytes(), b"complete")
            self.assertFalse((result / "stale").exists())
            self.assertEqual(list(staging.iterdir()), [])

    def test_helper_diagnostics_and_stream_cancellation(self):
        with self.assertRaisesRegex(RuntimeError, "compiler diagnostic"):
            host.build_host_helper("u-config", [sys.executable, "-c",
                "import sys; assert not sys.stderr.isatty(); print('compiler diagnostic', file=sys.stderr); sys.exit(1)"],
                self.root)

        command = [sys.executable, "-c", "import sys; print('missing dylib', file=sys.stderr); sys.exit(1)"]
        with self.assertRaisesRegex(OSError, "missing dylib"), \
                artifacts._command_stream(command, subprocess.DEVNULL, "decoder failed") as stream:
            with tarfile.open(fileobj=stream, mode="r|") as archive:
                list(archive)

        command = [sys.executable, "-c",
                   "import sys, time; sys.stderr.write('x' * 100000); print('ready', flush=True); time.sleep(3)"]
        spawn = subprocess.Popen
        children = []

        def observe(*args, **kwargs):
            children.append(spawn(*args, **kwargs))
            return children[-1]

        with mock.patch.object(subprocess, "Popen", side_effect=observe), self.assertRaises(KeyboardInterrupt):
            with artifacts._command_stream(command, subprocess.DEVNULL, "test download") as stream:
                self.assertEqual(stream.readline().strip(), b"ready")
                raise KeyboardInterrupt
        self.assertNotIn(children[0].returncode, (None, 0))

    def test_http_transfer_announces_total_and_first_64_kib(self):
        data = os.urandom(160_000)
        source = io.BytesIO(data)
        source.headers = {"Content-Length": str(len(data))}
        pin = {"url": "https://example.invalid/zig.zip", "sha256": "0" * 64}
        progress = mock.Mock()
        with mock.patch.dict(os.environ, COUCHMIX_ARTIFACT_DIR=""), \
                mock.patch.object(artifacts.urllib.request, "urlopen", return_value=source), \
                self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            artifacts.install(self.root, pin, progress=progress, label="Zig")
        progress.assert_has_calls([mock.call("Downloading Zig", 0, None),
                                   mock.call("Downloading Zig", 0, len(data)),
                                   mock.call("Downloading Zig", 65536, len(data))])

    def test_windows_native_https_on_certificate_error(self):
        url = "https://example.invalid/asset"
        failure = artifacts.urllib.error.URLError(artifacts.ssl.SSLCertVerificationError("issuer unavailable"))
        with mock.patch.object(artifacts.urllib.request, "urlopen", side_effect=failure), \
                mock.patch.object(sys, "platform", "win32"), mock.patch.dict(os.environ, SystemRoot="W"), \
                mock.patch.object(subprocess, "Popen") as spawn:
            child = spawn.return_value.__enter__.return_value
            child.stdout = io.BytesIO(b"pinned bytes")
            child.wait.return_value = 0
            with artifacts._release_stream(url) as source:
                self.assertEqual(source.read(), b"pinned bytes")
            cmd = spawn.call_args.args[0]
            self.assertEqual(Path(cmd[0]), Path("W") / "System32" / "curl.exe")
            self.assertEqual(cmd[cmd.index("--proto-redir") + 1], "=https")
            self.assertNotIn("--insecure", cmd)
            self.assertEqual(cmd[-1], url)
            child.stdout = io.BytesIO()
            child.wait.return_value = child.returncode = 60
            with self.assertRaisesRegex(OSError, "exit code 60"), artifacts._release_stream(url) as source:
                source.read()

    def test_unix_curl_fallback_on_certificate_error(self):
        url = "https://example.invalid/asset"
        cert_failure = artifacts.urllib.error.URLError(artifacts.ssl.SSLCertVerificationError("missing root"))
        for plat, which_val, expected_curl in (
            ("darwin", "/usr/local/bin/curl", "/usr/bin/curl" if Path("/usr/bin/curl").is_file() else "/usr/local/bin/curl"),
            ("linux", "/usr/bin/curl", "/usr/bin/curl"),
        ):
            with self.subTest(platform=plat), \
                    mock.patch.object(artifacts.urllib.request, "urlopen", side_effect=cert_failure), \
                    mock.patch.object(sys, "platform", plat), \
                    mock.patch.object(artifacts.shutil, "which", return_value=which_val), \
                    mock.patch.object(subprocess, "Popen") as spawn:
                child = spawn.return_value.__enter__.return_value
                child.stdout = io.BytesIO(b"unix bytes")
                child.wait.return_value = 0
                with artifacts._release_stream(url) as source:
                    self.assertEqual(source.read(), b"unix bytes")
                cmd = spawn.call_args.args[0]
                self.assertEqual(cmd[0], expected_curl)
                self.assertEqual(cmd[cmd.index("--proto-redir") + 1], "=https")
                self.assertNotIn("--insecure", cmd)
                self.assertEqual(cmd[-1], url)

        # Missing curl or non-certificate errors must re-raise the original URLError.
        with mock.patch.object(artifacts.urllib.request, "urlopen", side_effect=cert_failure), \
                mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(artifacts.shutil, "which", return_value=None):
            with self.assertRaises(artifacts.urllib.error.URLError):
                with artifacts._release_stream(url):
                    pass

        dns_failure = artifacts.urllib.error.URLError(OSError("name resolution failed"))
        with mock.patch.object(artifacts.urllib.request, "urlopen", side_effect=dns_failure), \
                mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.object(subprocess, "Popen") as spawn:
            with self.assertRaises(artifacts.urllib.error.URLError):
                with artifacts._release_stream(url):
                    pass
            spawn.assert_not_called()

    def test_archive_paths_and_link_types(self):
        for member in ("sdk/../escape", "/sdk/escape", "sdk/A:ads", "sdk/..\\escape"):
            with self.subTest(member=member), self.assertRaises(ValueError):
                artifacts._destination(self.root, member, "sdk")
        src = self.root / "bad.zip"
        with zipfile.ZipFile(src, "w") as archive:
            member = zipfile.ZipInfo("sdk/link")
            member.external_attr = 0o120777 << 16
            archive.writestr(member, "../escape")
        with self.assertRaisesRegex(ValueError, "unsupported"):
            artifacts._extract(src, self.root, src.name, "sdk")

    def test_windows_archive_names(self):
        expected = self.root / "usr/lib/auxiliary.lib"
        with mock.patch.object(artifacts.os, "name", "nt"):
            self.assertEqual(artifacts._destination(self.root, "sdk/usr/lib/auxiliary.lib", "sdk"), expected)
            for member in ("sdk/con.txt", "sdk/AuX/foo", "sdk/COM1", "sdk/name.", "sdk/dir /lib"):
                with self.subTest(member=member), self.assertRaisesRegex(ValueError, "unsafe Windows"):
                    artifacts._destination(self.root, member, "sdk")

    def test_pkg_config_subprocess_consumes_one_relocation(self):
        root = self.root / "SDK cache"
        pc = root / "usr/lib/aarch64-linux-gnu/pkgconfig/SDL2_image.pc"
        pc.parent.mkdir(parents=True)
        pc.touch()
        env = {"COUCHMIX_HOST_PKG_CONFIG": "native-pc", "COUCHMIX_SYSROOT": str(root),
               "PKG_CONFIG_SYSROOT_DIR": str(root), "PKG_CONFIG_LIBDIR": str(pc.parent)}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(pkg_config.subprocess, "call") as call:
            call.return_value = 7
            self.assertEqual(pkg_config.main(["--cflags", "SDL2_image"]), 7)
            self.assertEqual(call.call_args.args[0], ["native-pc", "--dont-define-prefix", "--cflags", "SDL2_image"])
            child = call.call_args.kwargs["env"]
            self.assertNotIn("PKG_CONFIG_SYSROOT_DIR", child)
            self.assertEqual(child["PKG_CONFIG_LIBDIR"], str(pc.parent))
            self.assertEqual(child["PKG_CONFIG_SDL2_IMAGE_PREFIX"], (root / "usr").as_posix().replace(" ", "\\ "))
            self.assertEqual(os.environ["PKG_CONFIG_SYSROOT_DIR"], str(root))
            pkg_config.main(["--variable=libdir", "SDL2_image"])
            self.assertEqual(call.call_args.kwargs["env"]["PKG_CONFIG_SDL2_IMAGE_PREFIX"], (root / "usr").as_posix())
            os.environ["PKG_CONFIG_SYSROOT_DIR"] = str(self.root / "other")
            pkg_config.main(["--modversion", "SDL2_image"])
            self.assertEqual(call.call_args.args[0], ["native-pc", "--modversion", "SDL2_image"])
            self.assertEqual(call.call_args.kwargs["env"]["PKG_CONFIG_SYSROOT_DIR"], os.environ["PKG_CONFIG_SYSROOT_DIR"])

    def test_transitive_dt_needed_and_lib_alignment(self):
        tree = self.root / "tree"
        make_tree(tree, program=elf(needed=("libengine.so.1",)))
        libs = self.root / "libs"
        libs.mkdir()
        (libs / "libengine.so.1").write_bytes(elf(interp=False, needed=("libmathx.so.1",)))
        libmath = libs / "libmathx.so.1"
        libmath.write_bytes(elf(interp=False, needed=("libc.so.6",), align=4096))
        with self.assertRaisesRegex(manifest.Refused, "16 KiB"):
            toolchain.audit_tree(tree, bundle_from=[libs])
        self.assertFalse((tree / "lib").exists())
        libmath.write_bytes(elf(interp=False, needed=("libc.so.6",)))
        audit = toolchain.audit_tree(tree, bundle_from=[libs])
        self.assertEqual(audit["needed"], ["libc.so.6", "libengine.so.1", "libmathx.so.1"])
        self.assertEqual(audit["bundled"], ["libengine.so.1", "libmathx.so.1"])
        cart = self.root / "game.cmx"
        pack.pack(str(tree), str(cart))
        self.assertEqual(toolchain.audit_archive(cart), audit)
        (tree / "lib/libmathx.so.1").unlink()
        pack.pack(str(tree), str(cart))
        with self.assertRaisesRegex(ValueError, "libmathx.so.1"):
            toolchain.audit_archive(cart)
        sidecar = cart.with_name(cart.name + ".json")
        changed = json.loads(sidecar.read_text())
        changed["cart"]["sha256"] = "f" * 64
        sidecar.write_text(json.dumps(changed))
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            toolchain.audit_archive(cart)

    def test_bundle_from_copies_versioned_soname_as_a_regular_file(self):
        tree, libs = self.root / "tree", self.root / "libs"
        soname = "libengine.so.1"
        make_tree(tree, program=elf(needed=(soname,)))
        libs.mkdir()
        real = libs / (soname + ".2.3")
        real.write_bytes(elf(interp=False, needed=("libc.so.6",)))
        link = libs / soname
        try:
            link.symlink_to(real.name)
        except OSError as error:
            self.skipTest(f"cannot create a build-directory SONAME symlink: {error}")

        outside = self.root / real.name
        real.rename(outside)
        real.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "outside its bundle directory"):
            toolchain.audit_tree(tree, bundle_from=[libs])
        self.assertFalse((tree / "lib").exists())

        real.unlink()
        outside.rename(real)
        result = toolchain.audit_tree(tree, bundle_from=[libs])
        self.assertEqual(result["bundled"], [soname])
        copy = tree / "lib" / soname
        self.assertFalse(copy.is_symlink())
        self.assertEqual(copy.read_bytes(), real.read_bytes())

    def test_rebuild_refreshes_dependencies_after_validating_the_complete_set(self):
        tree, libs = self.root / "tree", self.root / "link output"
        engine = "libengine.so.1"
        codec = "libcodec.so.2"
        make_tree(tree, program=elf(needed=(engine,)))
        libs.mkdir()
        original = elf(interp=False, needed=("libm.so.6",))
        (libs / engine).write_bytes(original)
        toolchain.audit_tree(tree, bundle_from=[libs])
        installed = tree / "lib" / engine
        stamp = installed.stat().st_mtime_ns
        toolchain.audit_tree(tree, bundle_from=[libs])
        self.assertEqual(installed.stat().st_mtime_ns, stamp)

        # A manually shipped dlopen plugin stays under the project's control.
        plugin = tree / "lib/libplugin.so"
        plugin.write_bytes(original)
        (libs / plugin.name).write_bytes(b"unrelated file")
        changed = elf(interp=False, needed=(codec,))
        (libs / engine).write_bytes(changed)
        (libs / codec).write_bytes(elf(interp=False, align=4096))
        with self.assertRaisesRegex(manifest.Refused, "16 KiB"):
            toolchain.audit_tree(tree, bundle_from=[libs])
        self.assertEqual(installed.read_bytes(), original)
        self.assertFalse((installed.parent / codec).exists())
        (libs / codec).write_bytes(elf(interp=False, needed=("libc.so.6",)))
        report = toolchain.audit_tree(tree, bundle_from=[libs])
        self.assertEqual(installed.read_bytes(), changed)
        self.assertEqual(plugin.read_bytes(), original)
        self.assertEqual((installed.parent / codec).read_bytes(), (libs / codec).read_bytes())
        self.assertEqual(report, toolchain.audit_tree(tree))

    @unittest.skipUnless(os.getenv("COUCHMIX_TEST_SDK") == "1", "requires pinned release SDK artifacts")
    def test_make_with_managed_pkg_config(self):
        if not shutil.which("make"):
            self.skipTest("requires Make")
        project = self.root / "Make project"
        project.mkdir()
        (project / "main.c").write_text(
            "#include <SDL.h>\n#include <pipewire/pipewire.h>\n"
            "int main(int argc, char **argv) { SDL_version v; SDL_GetVersion(&v); "
            "pw_init(&argc, &argv); return v.major != 2; }\n")
        (project / "Makefile").write_text(
            "packages = sdl2 libpipewire-0.3\n"
            "all:\n\t$(CC) $(shell pkg-config --cflags $(packages)) main.c "
            "$(shell $(PKG_CONFIG) --libs $(packages)) $(LDFLAGS) -o game\n")
        with mock.patch.object(toolchain.shutil, "which", return_value=None), \
                mock.patch.dict(os.environ, COUCHMIX_HOST_PKG_CONFIG=""):
            env = toolchain.build_environment()
        self.assertTrue(Path(env["COUCHMIX_HOST_PKG_CONFIG"]).name.startswith("u-config"))
        subprocess.run(["make"], cwd=project, env=env, check=True)
        info = toolchain._elf(project / "game", program=True)
        self.assertTrue({"libSDL2-2.0.so.0", "libpipewire-0.3.so.0"} <= set(info["needed"]))

    @unittest.skipUnless(os.getenv("COUCHMIX_TEST_SDK") == "1", "requires pinned release SDK artifacts")
    def test_real_sdl3_c_and_cpp(self):
        env = toolchain.build_environment()
        tree = Path(make_tree(self.root / "tree"))
        for ext, compiler, call in (("c", "CC", "return SDL_GetVersion();"),
                                    ("cpp", "CXX", "std::cout << SDL_GetVersion(); return 0;")):
            with self.subTest(ext=ext):
                source = self.root / ("main." + ext)
                includes = "#include <iostream>\n" if ext == "cpp" else ""
                source.write_text(includes + "#include <SDL3/SDL.h>\nint main(void) {" + call + "}\n")
                subprocess.run([*json.loads(env["COUCHMIX_" + compiler + "_ARGV"]),
                                str(source), "-lSDL3", *json.loads(env["COUCHMIX_LDFLAGS_ARGV"]),
                                "-o", str(tree / "bin/game")], env=env, check=True)
                audited = toolchain.audit_tree(tree)
                self.assertIn("libSDL3.so.0", audited["needed"])
                self.assertIn("libc.so.6", audited["needed"])
                self.assertFalse(set(audited["needed"]) &
                                 {"libstdc++.so.6", "libc++.so.1", "libc++abi.so.1", "libunwind.so.1"})

    @unittest.skipUnless(os.getenv("COUCHMIX_TEST_SDK") == "1", "requires pinned release SDK artifacts")
    def test_cmake_can_find_and_link_sdl2_family(self):
        generator = "Ninja" if shutil.which("ninja") else "Unix Makefiles"
        if not shutil.which("cmake") or (generator != "Ninja" and (os.name == "nt" or not shutil.which("make"))):
            self.skipTest("requires CMake with Ninja or Unix Makefiles")
        cache = toolchain._cache()
        if " " not in str(cache):
            cache = cache / "SDL2 CMake test"
        env = dict(os.environ, COUCHMIX_CACHE_DIR=str(cache))

        def cli(*args, capture=False):
            return subprocess.run([sys.executable, DEV / "couchmix-dev", *args], env=env,
                                  cwd=self.root, check=True, stdout=subprocess.PIPE if capture else None)

        verify = runpy.run_path(str(DEV / "tests/release-native.py"))["verify_sdl2_cmake"]
        verify(cli, self.root)

    @unittest.skipUnless(os.getenv("COUCHMIX_TEST_SDK") == "1", "requires pinned release SDK artifacts")
    def test_cmake_can_find_and_link_sdl3(self):
        generator = "Ninja" if shutil.which("ninja") else "Unix Makefiles"
        if not shutil.which("cmake") or (generator != "Ninja" and (os.name == "nt" or not shutil.which("make"))):
            self.skipTest("requires CMake with Ninja or Unix Makefiles")
        source = self.root / "project with spaces"
        source.mkdir()
        (source / "main.c").write_text("#include <SDL3/SDL.h>\nint f(void) { return SDL_GetVersion(); }\n")
        (source / "main.cpp").write_text('extern "C" int f();\nint main() { return f(); }\n')
        (source / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.21)\nproject(probe C CXX)\nfind_package(SDL3 CONFIG REQUIRED)\n"
            "find_package(VulkanLoader CONFIG REQUIRED)\nfind_package(libdeflate CONFIG REQUIRED)\n"
            "find_package(PulseAudio CONFIG REQUIRED)\n"
            'get_target_property(vulkan Vulkan::Loader IMPORTED_LOCATION_RELEASE)\n'
            'get_target_property(includes libdeflate::libdeflate_shared INTERFACE_INCLUDE_DIRECTORIES)\n'
            'foreach(p IN ITEMS "${vulkan}" "${includes}" "${PULSEAUDIO_INCLUDE_DIR}")\n'
            '  file(RELATIVE_PATH relative "$ENV{COUCHMIX_SYSROOT}" "${p}")\n'
            '  if(NOT relative MATCHES "^usr/" OR NOT EXISTS "${p}")\n'
            '    message(FATAL_ERROR "SDK package pointed outside its sysroot: ${p}")\n'
            '  endif()\nendforeach()\n'
            "add_library(core STATIC main.c)\ntarget_link_libraries(core PUBLIC SDL3::SDL3)\n"
            "add_executable(game main.cpp)\ntarget_link_libraries(game PRIVATE core)\n")
        build = self.root / "output"
        env = toolchain.build_environment()
        subprocess.run(["cmake", "-S", str(source), "-B", str(build), "-G", generator], env=env, check=True)
        subprocess.run(["cmake", "--build", str(build)], env=env, check=True)
        self.assertIn("libSDL3.so.0", toolchain._elf(build / "game", program=True)["needed"])

    @unittest.skipUnless(os.getenv("COUCHMIX_TEST_SDK") == "1" and shutil.which("cargo") and shutil.which("rustc"),
                         "requires pinned release SDK artifacts and Cargo")
    def test_cargo_can_link_native_sdl3_code(self):
        target = toolchain.RUST_TARGET
        libdir = subprocess.check_output(["rustc", "--print", "target-libdir", "--target", target], text=True).strip()
        if not list(Path(libdir).glob("libstd-*.rlib")):
            self.skipTest("requires the Rust standard library for " + target)
        source = self.root / "Cargo game"
        (source / "src").mkdir(parents=True)
        (source / "Cargo.toml").write_text('[package]\nname="demo"\nversion="0.1.0"\nedition="2021"\n')
        (source / "game.c").write_text('#include <SDL3/SDL.h>\nint version(void) { return SDL_GetVersion(); }\n')
        (source / "src/main.rs").write_text('extern "C" { fn version() -> i32; }\n'
                                             'fn main() { println!("{}", unsafe { version() }); }\n')
        (source / "build.rs").write_text("""
use std::{env, path::PathBuf, process::Command};
fn main() {
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let obj = out.join("game.o");
    let cc = env::var_os("CC_aarch64_unknown_linux_gnu").unwrap();
    let ar = env::var_os("AR_aarch64_unknown_linux_gnu").unwrap();
    assert!(Command::new(cc).args(["-c", "game.c", "-o"]).arg(&obj).status().unwrap().success());
    assert!(Command::new(ar).arg("rcs").arg(out.join("libgame.a")).arg(obj).status().unwrap().success());
    println!("cargo:rustc-link-search=native={}", out.display());
    println!("cargo:rustc-link-lib=static=game");
    println!("cargo:rustc-link-lib=SDL3");
}
""")
        env = toolchain.build_environment()
        env["CARGO_TARGET_DIR"] = str(self.root / "out")
        subprocess.run(["cargo", "build", "--offline"], check=True, env=env, cwd=source)
        elf = toolchain._elf(self.root / "out" / target / "debug/demo", program=True)
        self.assertIn("libSDL3.so.0", elf["needed"])
        self.assertEqual(elf["interp"], "/lib/ld-linux-aarch64.so.1")
