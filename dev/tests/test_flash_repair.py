import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cli_common import Fail
from kit import flash_host, repair
from updater import artifacts, slots


class SlotDeltaTests(unittest.TestCase):
    def test_round_trip_and_invalid_extents(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            old = bytes(slots.CHUNK + 8192)
            new = b"A" * 4096 + old[4096:-4096] + b"B" * 4096
            base, candidate = work / "a", work / "b"
            base.write_bytes(old)
            candidate.write_bytes(new)
            delta = work / "delta"
            slots.encode_delta(base, candidate, delta)
            self.assertLess(delta.stat().st_size, 10000)
            slots.apply_delta(base, delta, work / "result")
            self.assertEqual((work / "result").read_bytes(), new)
            valid = delta.read_bytes()
            for invalid in (valid[:-1], valid + b"x", bytes(16),
                            slots.HEADER.pack(slots.MAGIC, len(old)) + slots.RECORD.pack(len(old), 512) + bytes(512)):
                with self.assertRaises(ValueError):
                    slots.patch_stream(io.BytesIO(old), io.BytesIO(invalid), len(old))


@unittest.skipUnless(shutil.which("ssh-keygen") and shutil.which("zstd"), "needs OpenSSH and zstd")
class SignedRepairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        key = self.root / "release"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
        (self.root / "update-signers").write_text(f"{artifacts.SIGNER} {key.with_suffix('.pub').read_text()}")
        patch = mock.patch.object(repair.importlib.resources, "files", return_value=self.root)
        patch.start()
        self.addCleanup(patch.stop)

    def release(self, board, tag):
        prefix = f"couchmix-ota-{board}-{tag}"
        tar = self.root / "slots.tar"
        with tarfile.open(tar, "w") as archive:
            for group in ["rootfs"] + (["boot"] if board == "pi5" else []):
                new, base, delta = (self.root / (group + ext) for ext in ("-b.img", ".img", "-b.delta"))
                base.write_bytes(f"{group} points at ROOT_A".encode().ljust(4096, b"0"))
                new.write_bytes(f"{group} points at ROOT_B".encode().ljust(4096, b"0"))
                slots.encode_delta(base, new, delta)
                archive.add(base, base.name)
                archive.add(delta, delta.name)
        bundle = subprocess.check_output(["zstd", "-qc", tar])
        manifest = {"schema": 1, "board": board, "tag": tag, "version": tag[1:], "channel": "stable",
                    "asset": prefix + ".tar.zst", "revision": "a" * 40,
                    "size": len(bundle), "sha256": hashlib.sha256(bundle).hexdigest()}
        raw = self.root / (prefix + "-manifest.json")
        raw.write_text(json.dumps(manifest))
        subprocess.run(["ssh-keygen", "-Y", "sign", "-q", "-f", self.root / "release", "-n", artifacts.NAMESPACE, raw], check=True)
        return {raw.name: raw.read_bytes(), raw.name + ".sig": (self.root / (raw.name + ".sig")).read_bytes(),
                manifest["asset"]: bundle}

    def resolve(self, files, board, tag, *, latest=False):
        def fetch(url):
            if "/releases?" in url:
                assets = [{"name": n} for n in files]
                return io.BytesIO(json.dumps([{"tag_name": "images-snapshot", "prerelease": True, "assets": assets},
                                              {"tag_name": tag, "prerelease": False, "assets": assets}]).encode())
            return io.BytesIO(files[url.rsplit("/", 1)[-1]])
        with tempfile.TemporaryDirectory(dir=self.root) as work, mock.patch.object(repair, "_release_stream", fetch):
            resolved, images = repair.repair_assets(board, None if latest else tag, Path(work))
            self.assertEqual(resolved, tag)
            self.assertEqual(set(images), set(repair.labels(board)))
            for label, path in images.items():
                slot = label[-1]
                self.assertIn(f"points at ROOT_{slot}".encode(), path.read_bytes())

    def test_named_and_latest_stable(self):
        tag = "v1.2.3"
        files = self.release("pi5", tag)
        for latest in (True, False):
            self.resolve(files, "pi5", tag, latest=latest)

    def test_local_candidate_uses_explicit_signers_without_network(self):
        tag = "v1.2.3"
        files = self.release("rock5c", tag)
        assets = self.root / "candidate"
        assets.mkdir()
        for name, contents in files.items():
            (assets / name).write_bytes(contents)
        bundle = assets / f"couchmix-ota-rock5c-{tag}.tar.zst"
        trusted = self.root / "update-signers"
        with mock.patch.object(repair, "_release_stream", side_effect=AssertionError("unexpected network access")), \
                tempfile.TemporaryDirectory(dir=self.root) as tmp:
            work = Path(tmp)
            resolved, images = repair.repair_assets("rock5c", None, work, local=bundle, signers=trusted)
            self.assertEqual(resolved, tag)
            self.assertIn(b"points at ROOT_B", images["ROOT_B"].read_bytes())
            with self.assertRaisesRegex(Fail, "requested board and release"):
                repair.repair_assets("rock5c", "v2.0.0", work, local=bundle, signers=trusted)
            with self.assertRaisesRegex(Fail, "requires a local"):
                repair.repair_assets("rock5c", tag, work, signers=trusted)

    def test_rejects_wrong_board_signature_and_bundle_tampering(self):
        tag = "v1.2.3"
        files = self.release("rock5c", tag)
        with self.assertRaisesRegex(Fail, "board and release"):
            self.resolve({k.replace("rock5c", "pi5"): v for k, v in files.items()}, "pi5", tag)
        manifest = artifacts.manifest_name("rock5c", tag)
        sig = manifest + ".sig"
        with self.assertRaisesRegex(ValueError, "signature"):
            self.resolve({**files, sig: b"invalid signature"}, "rock5c", tag)
        bundle = f"couchmix-ota-rock5c-{tag}.tar.zst"
        damaged = bytes([files[bundle][0] ^ 1]) + files[bundle][1:]
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.resolve({**files, bundle: damaged}, "rock5c", tag)


class HostRepairProtocol(unittest.TestCase):
    def test_checked_elevated_worker_streams_only_verified_images_in_label_order(self):
        disk = flash_host.Disk("/drive", 65536, "test", "identity", sector=512)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(flash_host, "_same_disk"), \
                mock.patch.object(flash_host, "_stream_worker") as worker:
            paths = {}
            for label in ("ROOT_A", "ROOT_B"):
                paths[label] = Path(tmp) / label
                paths[label].write_bytes(label.encode().ljust(512, b" "))
            flash_host.repair_disk(disk, "rock5c", "1.2.3", paths)
            argv, chunks, total = worker.call_args.args
            self.assertEqual(argv[-1], "repair:rock5c:1.2.3:512:512")
            self.assertEqual(total, 1024)
            self.assertEqual(b"".join(chunks), paths["ROOT_B"].read_bytes() + paths["ROOT_A"].read_bytes())
        with mock.patch.object(flash_host, "get_disk", return_value=disk), self.assertRaisesRegex(Fail, "changed"):
            flash_host._repair_worker("/drive", "old identity", argv[-1], io.BytesIO())


if __name__ == "__main__":
    unittest.main()
