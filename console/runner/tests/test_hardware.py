"""The hardware gate, CPU-renderer filtering and the profile exposed to games."""

import ctypes
from pathlib import Path
import struct
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from runner import graphics_probe as gpu, hardware


class GraphicsProbe(unittest.TestCase):
    def test_egl_renderer_identification(self):
        egl = mock.Mock()
        def choose(display, attrs, config, size, count):
            count._obj.value = 1
            return True
        egl.choose.side_effect = choose
        for name, software in (("llvmpipe", True), ("softpipe", True), ("swrast", True),
                               ("SwiftShader", True), ("zink (Mesa V3D)", False)):
            with self.subTest(name=name):
                get_string = {0x1F01: name.encode(), 0x1F02: b"OpenGL ES 3.2 Mesa"}.get
                with mock.patch.object(gpu, "_bind", side_effect=[get_string, mock.Mock()]):
                    d = gpu.EGL.context(egl, 1, 4, gpu.attrs(), None, "gles", False)
                self.assertEqual((d.version, d.software), ("3.2", software))

    def test_surfaceless_context_on_window_only_wayland_config(self):
        egl = mock.Mock()

        def choose(display, attrs, config, size, count):
            # Only window-capable configs exist on this display.
            count._obj.value = int(attrs[1] == 0)
            return True

        egl.choose.side_effect = choose
        renderer = gpu.Device("gles", "3.1", "Mali", False)
        with mock.patch.object(gpu, "gl_device", return_value=renderer):
            self.assertEqual(gpu.EGL.context(egl, 1, 4, gpu.attrs(), None, "gles", False), renderer)
        egl.pbuffer.assert_not_called()
        egl.destroy.assert_called_once()

    def test_selects_pbuffer_config_when_surfaceless_binding_fails(self):
        egl = mock.Mock()
        chosen = []

        def choose(display, attrs, config, size, count):
            chosen.append(attrs[1])
            config._obj.value = 11 if attrs[1] == 0 else 22
            count._obj.value = 1
            return True

        egl.choose.side_effect = choose
        egl.create.side_effect = lambda display, config, *unused: config.value
        egl.pbuffer.side_effect = lambda display, config, attrs: 88 if config.value == 22 else None
        egl.current.side_effect = lambda display, draw, read, ctx: ctx is None or (draw, read, ctx) == (88, 88, 22)
        renderer = gpu.Device("gles", "3.1", "Mali", False)
        with mock.patch.object(gpu, "gl_device", return_value=renderer):
            self.assertEqual(gpu.EGL.context(egl, 1, 4, gpu.attrs(), None, "gles", False), renderer)
        self.assertEqual(chosen, [0, 1])
        self.assertEqual(egl.destroy.call_args_list, [mock.call(1, 11), mock.call(1, 22)])
        egl.destroy_surface.assert_called_once_with(1, 88)

    def test_display_failures_are_indeterminate_if_hardware_was_available(self):
        sw = gpu.Device("gles", "3.2", "llvmpipe", True)
        with mock.patch.object(gpu, "_library", return_value=True), mock.patch.object(gpu, "EGL") as factory:
            egl = factory.return_value
            egl.displays.return_value = [(1, False, "surfaceless"), (2, True, "device")]
            egl.init.side_effect = lambda display, *unused: display == 2
            egl.context.return_value = sw
            with mock.patch.object(gpu.glob, "glob", return_value=["/dev/dri/renderD128"]):
                with self.assertRaises(gpu.EGLFailure):
                    list(gpu.egl_devices())
                with mock.patch.object(gpu, "vulkan_devices", return_value=[]):
                    self.assertEqual(gpu.detect(allow_software=True), {"gles": sw})
                # A failed fallback to X on a headless system is expected.
                egl.displays.return_value = [(1, False, "default"), (2, True, "device")]
                self.assertTrue(all(d.software for d in gpu.egl_devices()))
            with mock.patch.object(gpu.glob, "glob", return_value=[]):
                egl.displays.return_value = [(1, False, "device"), (2, True, "device")]
                with self.assertRaises(gpu.EGLFailure):
                    list(gpu.egl_devices())
                egl.displays.return_value = [(1, False, "device"), (2, False, "surfaceless")]
                egl.context.return_value = gpu.Device("gles", "3.2", "Mali", False)
                self.assertTrue(any(not d.software for d in gpu.egl_devices()))

    def test_vulkan_cpu_device_and_version(self):
        def enumerate_devices(instance, count, devices):
            count._obj.value = 1
            if devices is not None:
                devices[0] = 42
            return 0
        def properties(device, buf):
            struct.pack_into("=5I", buf, 0, (1 << 22) | (3 << 12) | 287, 0, 0x10005, 0, 4)
            ctypes.memmove(ctypes.addressof(buf) + 20, b"lavapipe", 8)
        destroy = mock.Mock()
        with mock.patch.object(gpu, "_library", return_value=True), mock.patch.object(
                gpu, "_bind", side_effect=[mock.Mock(return_value=0), enumerate_devices, properties, destroy]):
            self.assertEqual(list(gpu.vulkan_devices()), [gpu.Device("vulkan", "1.3", "lavapipe", True,
                                                                    vendor_id="0x10005", device_id="0x0000")])
        destroy.assert_called_once()

    def test_no_usable_vulkan_device_keeps_the_egl_profile(self):
        gles = gpu.Device("gles", "3.2", "Intel", False)
        def fail_on_fill(instance, count, devices):
            count._obj.value = 1
            return -3 if devices is not None else 0

        for enumerate_devices in (mock.Mock(return_value=-3), fail_on_fill):
            with self.subTest(enumerate=enumerate_devices):
                destroy = mock.Mock()
                with mock.patch.object(gpu, "egl_devices", return_value=[gles]), mock.patch.object(
                        gpu, "_library", return_value=True), mock.patch.object(
                        gpu, "_bind", side_effect=[mock.Mock(return_value=0), enumerate_devices,
                                                  mock.Mock(), destroy]):
                    profile = hardware.probe()
                self.assertEqual(profile["graphics"], {"gles": "3.2"})
                self.assertEqual(profile["vulkan_devices"], [])
                destroy.assert_called_once()

    def test_incomplete_vulkan_listing_recounts_devices(self):
        counts = iter([1, 2])
        def enumerate_devices(instance, count, devices):
            if devices is None:
                count._obj.value = next(counts)
                return 0
            for i in range(len(devices)):
                devices[i] = i + 1
            return 5 if len(devices) == 1 else 0

        self.assertEqual(gpu._physical_devices(None, enumerate_devices), [1, 2])

    def test_repeated_incomplete_listing_returns_valid_handles_in_bounded_time(self):
        def hotplug(instance, count, devices):
            count._obj.value = 1
            if devices is None:
                return 0
            devices[0] = 42
            return 5

        enumerate_devices = mock.Mock(side_effect=hotplug)
        self.assertEqual(gpu._physical_devices(None, enumerate_devices), [42])
        self.assertEqual(enumerate_devices.call_count, 6)

    def test_profile_filters_software(self):
        egl = gpu.Device("gles", "3.2", "llvmpipe", True, 16384)
        vk = gpu.Device("vulkan", "1.4", "lavapipe", True)
        with mock.patch.object(gpu, "egl_devices", return_value=[egl]), mock.patch.object(
                gpu, "vulkan_devices", return_value=[vk]):
            profile = hardware.probe(False, 3000)
            self.assertEqual(profile["graphics"], {})
            self.assertFalse(profile["software_gpu"])
            self.assertTrue(profile["software_only"])
            sim = hardware.probe(True, 3000)
        self.assertEqual(sim["graphics"], {"gles": "3.2", "vulkan": "1.4"})
        self.assertTrue(sim["software_gpu"])
        self.assertEqual(sim["preferred_graphics"], "gles")

    def test_vulkan_inventory_keeps_the_integrated_gpu_and_distinguishes_missing_icds(self):
        intel = gpu.Device("vulkan", "1.3", "Intel", False, vendor_id="0x8086", device_id="0x1234")
        dgpu = gpu.Device("vulkan", "1.4", "NVIDIA", False, vendor_id="0x10de", device_id="0x5678")
        with mock.patch.object(gpu, "egl_devices", return_value=[]), mock.patch.object(
                gpu, "vulkan_devices", side_effect=[[intel, dgpu], []]):
            profile = hardware.probe()
            self.assertEqual(profile["vendors"], {"vulkan": "0x10de"})
            self.assertEqual(profile["graphics"]["vulkan"], "1.4")
            self.assertEqual(profile["vulkan_devices"][0], {"name": "Intel", "vendor": "0x8086", "device": "0x1234",
                                                            "version": "1.3", "software": False})
            self.assertFalse(hardware.probe()["software_only"])

    def test_software_overrides(self):
        for env in ({"WLR_RENDERER": "pixman"}, {"WLR_BACKENDS": "headless"}, {"LIBGL_ALWAYS_SOFTWARE": "1"},
                    {"COUCHMIX_ALLOW_SOFTWARE_GPU": "1"}):
            self.assertTrue(hardware.software_gpu_allowed(env))
        self.assertFalse(hardware.software_gpu_allowed({}))
