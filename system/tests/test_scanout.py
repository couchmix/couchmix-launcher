"""Atomic scanout snapshots, including the oversized plane seen on the Pi."""

import ctypes as C
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from couchmix_system import scanout as s  # noqa: E402


class Drm:
    """Allocate real ctypes ABI objects, with explicit libdrm-style frees."""

    def __init__(self):
        self.values = {
            (35, s.CONNECTOR): {"CRTC_ID": 94},
            (94, s.CRTC): {"ACTIVE": 1, "MODE_ID": 679},
            (83, s.PLANE): {"type": 1, "CRTC_ID": 94, "FB_ID": 685,
                            "CRTC_X": 0, "CRTC_Y": 0, "CRTC_W": 1920, "CRTC_H": 1080,
                            "SRC_X": 0, "SRC_Y": 0, "SRC_W": 1920 << 16, "SRC_H": 1080 << 16},
            (657, s.PLANE): {"type": 2, "CRTC_ID": 94, "FB_ID": 682},
        }
        self.names, self.allocations, self.keep = {}, {}, []
        self.capabilities, self.queries = [], []
        self.fail, self.cap_fail = None, False
        self.blob_length, self.blob_data = C.sizeof(s.Mode), True
        self.connectors = [(35, 11, 1), (42, 10, 1)]  # (id, type=HDMI-A/DP, type_id)
        self.connector_types = {11: b"HDMI-A", 10: b"DP"}
        self.mutate = lambda obj, kind, values: values

    def allocate(self, kind, value):
        pointer = C.pointer(value)
        self.allocations[C.addressof(value)] = kind
        self.keep.append(pointer)
        return pointer

    def release(self, kind, pointer):
        assert self.allocations.pop(C.addressof(pointer.contents)) == kind

    def drmSetClientCap(self, fd, capability, enabled):
        self.capabilities.append((capability, enabled))
        return -1 if self.cap_fail else 0

    def drmModeObjectGetProperties(self, fd, obj, kind):
        self.queries.append((obj, kind))
        if self.fail == (obj, kind):
            return None
        values = self.mutate(obj, kind, dict(self.values[obj, kind]))
        for name in values:
            self.names.setdefault(name, len(self.names) + 1)
        ids = (s.U32 * len(values))(*(self.names[name] for name in values))
        data = (s.U64 * len(values))(*values.values())
        return self.allocate("properties", s.Properties(len(values), ids, data))

    def drmModeGetProperty(self, fd, prop_id):
        if self.fail == "definition":
            return None
        name = next(name for name, identifier in self.names.items() if identifier == prop_id)
        return self.allocate("property", s.Property(prop_id=prop_id, name=name.encode()))

    def drmModeGetPlaneResources(self, fd):
        if self.fail == "planes":
            return None
        ids = (s.U32 * 2)(83, 657)
        return self.allocate("planes", s.Planes(2, ids))

    def drmModeGetPropertyBlob(self, fd, blob_id):
        if self.fail == "blob":
            return None
        mode = s.Mode(hdisplay=1920, vdisplay=1080)
        data = C.create_string_buffer(bytes(mode))
        self.keep.append(data)
        address = C.cast(data, C.c_void_p) if self.blob_data else None
        return self.allocate("blob", s.Blob(blob_id, self.blob_length, address))

    def drmModeFreeObjectProperties(self, pointer):
        self.release("properties", pointer)

    def drmModeFreeProperty(self, pointer):
        self.release("property", pointer)

    def drmModeFreePlaneResources(self, pointer):
        self.release("planes", pointer)

    def drmModeFreePropertyBlob(self, pointer):
        self.release("blob", pointer)

    def drmModeGetResources(self, fd):
        if self.fail == "resources":
            return None
        ids = (s.U32 * len(self.connectors))(*(cid for cid, _, _ in self.connectors))
        return self.allocate("resources", s.Resources(count_connectors=len(self.connectors), connectors=ids))

    def drmModeFreeResources(self, pointer):
        self.release("resources", pointer)

    def drmModeGetConnectorCurrent(self, fd, cid):
        if self.fail == "connector":
            return None
        for entry in self.connectors:
            if entry[0] == cid:
                return self.allocate("connector", s.Connector(cid, 0, entry[1], entry[2]))
        return None

    def drmModeFreeConnector(self, pointer):
        self.release("connector", pointer)

    def drmModeGetConnectorTypeName(self, ctype):
        return self.connector_types.get(ctype)


class Scanout(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        (root / "sys/card1-HDMI-A-1").mkdir(parents=True)
        (root / "sys/card1-HDMI-A-1/connector_id").write_text("35\n")
        (root / "dev").mkdir()
        (root / "dev/card1").touch()
        self.reader = s.Scanout(root=root / "sys", devices=root / "dev")
        self.drm = Drm()
        self.loader = patch.object(s, "_library", return_value=self.drm).start()
        self.addCleanup(patch.stopall)

    def read(self):
        with patch.object(s.os, "close", wraps=os.close) as close:
            result = self.reader.read("HDMI-A-1")
            close.assert_called_once()
        self.assertEqual(self.drm.allocations, {}, "all libdrm allocations must be freed")
        return result

    def test_lazy_load_and_a_native_plane(self):
        self.loader.assert_not_called()
        self.assertEqual(self.read(), {
            "connector": 35, "crtc": 94, "plane": 83, "fb": 685,
            "mode": [1920, 1080], "destination": [0, 0, 1920, 1080],
            "source": [0, 0, 1920, 1080],
        })
        self.assertIsNone(self.reader.error)
        self.read()
        self.loader.assert_called_once()
        self.assertEqual(self.drm.capabilities, [(2, 1), (3, 1)] * 2)

    def test_scaled_source_is_reported_without_calling_it_broken(self):
        self.drm.values[83, s.PLANE].update(SRC_W=3840 << 16, SRC_H=2160 << 16)
        self.assertEqual(self.read()["source"], [0, 0, 3840, 2160])
        self.assertEqual(self.read()["destination"], [0, 0, 1920, 1080])

    def test_the_captured_oversized_destination(self):
        self.drm.values[83, s.PLANE].update(CRTC_W=3840, CRTC_H=2160,
                                           SRC_W=3840 << 16, SRC_H=2160 << 16)
        result = self.read()
        self.assertEqual(result["mode"], [1920, 1080])
        self.assertEqual(result["destination"], [0, 0, 3840, 2160])
        self.assertEqual(result["source"], [0, 0, 3840, 2160])

    def test_signed_destination_and_fractional_source(self):
        self.drm.values[83, s.PLANE].update(CRTC_X=(-20) & ((1 << 64) - 1), SRC_X=32768)
        result = self.read()
        self.assertEqual(result["destination"][0], -20)
        self.assertEqual(result["source"][0], 0.5)

    def test_inactive_and_unassociated_planes(self):
        for obj, kind, field, value in ((35, s.CONNECTOR, "CRTC_ID", 0),
                                         (94, s.CRTC, "ACTIVE", 0),
                                         (94, s.CRTC, "MODE_ID", 0),
                                         (83, s.PLANE, "CRTC_ID", 106),
                                         (83, s.PLANE, "FB_ID", 0)):
            with self.subTest(field=field, object=obj):
                previous = self.drm.values[obj, kind][field]
                self.drm.values[obj, kind][field] = value
                self.assertIsNone(self.read())
                self.assertIsNone(self.reader.error)
                self.drm.values[obj, kind][field] = previous

    def test_changed_mode_or_connection_discards_the_sample(self):
        for changed, field in (((94, s.CRTC), "MODE_ID"), ((94, s.CRTC), "ACTIVE"),
                               ((35, s.CONNECTOR), "CRTC_ID")):
            with self.subTest(field=field):
                self.drm.queries.clear()
                def mutate(obj, kind, values):
                    if (obj, kind) == changed and self.drm.queries.count(changed) > 1:
                        values[field] = 0
                    return values
                self.drm.mutate = mutate
                self.assertIsNone(self.read())
                self.assertIsNone(self.reader.error)

    def test_query_failures_close_and_free_everything(self):
        for failure in ("definition", "blob", "planes", (35, s.CONNECTOR), (83, s.PLANE)):
            with self.subTest(failure=failure):
                self.drm.fail = failure
                self.assertIsNone(self.read())
                self.assertTrue(self.reader.error)
        self.drm.fail = None
        self.assertIsNotNone(self.read())
        self.assertIsNone(self.reader.error, "a later success clears the old error")

    def test_invalid_mode_blobs_and_plane_dimensions(self):
        self.drm.blob_length = 1
        self.assertIsNone(self.read())
        self.drm.blob_length = C.sizeof(s.Mode)
        self.drm.blob_data = False
        self.assertIsNone(self.read())
        self.drm.blob_data = True
        self.drm.values[83, s.PLANE]["CRTC_W"] = 0
        self.assertIsNone(self.read())

    def test_invalid_or_unavailable_outputs_do_not_load_libdrm(self):
        for name in ("../card1", "HDMI-*", "HEADLESS-1", None):
            with self.subTest(name=name):
                self.assertIsNone(self.reader.read(name))
                self.assertTrue(self.reader.error)
        self.loader.assert_not_called()

    def test_missing_library_device_and_atomic_support_are_safe(self):
        self.loader.side_effect = OSError("libdrm absent")
        self.assertIsNone(self.reader.read("HDMI-A-1"))
        self.assertIn("libdrm absent", self.reader.error)
        self.loader.side_effect = None
        self.drm.cap_fail = True
        self.assertIsNone(self.read())
        self.assertIn("unsupported", self.reader.error)
        Path(self.reader.devices, "card1").unlink()
        self.assertIsNone(self.reader.read("HDMI-A-1"))
        self.assertTrue(self.reader.error)

    def test_libdrm_fallback_when_sysfs_connector_id_is_absent(self):
        Path(self.reader.root, "card1-HDMI-A-1/connector_id").unlink()
        self.assertEqual(self.read(), {
            "connector": 35, "crtc": 94, "plane": 83, "fb": 685,
            "mode": [1920, 1080], "destination": [0, 0, 1920, 1080],
            "source": [0, 0, 1920, 1080],
        })
        self.assertIsNone(self.reader.error)

    def test_libdrm_fallback_errors_free_everything(self):
        Path(self.reader.root, "card1-HDMI-A-1/connector_id").unlink()
        for failure in ("resources", "connector"):
            with self.subTest(failure=failure):
                self.drm.fail = failure
                self.assertIsNone(self.read())
                self.assertTrue(self.reader.error)
        self.drm.fail = None
        self.drm.connectors = [(35, 11, 1), (36, 11, 1)]
        self.assertIsNone(self.read())
        self.assertIn("No unique DRM connector", self.reader.error)

    def test_mode_blob_matches_the_kernel_uapi_layout(self):
        self.assertEqual(C.sizeof(s.Mode), 68)
        self.assertEqual(s.Mode.hdisplay.offset, 4)
        self.assertEqual(s.Mode.vdisplay.offset, 14)
        self.assertEqual(s.Mode.name.offset, 36)


if __name__ == "__main__":
    unittest.main()
