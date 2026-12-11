"""Read an output's primary KMS plane without becoming DRM master.

The compositor's advertised mode and a screencopy can both look correct while
the actual plane extends beyond the CRTC. Read atomic properties instead of
the legacy GetCrtc/GetPlane geometry, which can retain older dimensions.
libdrm is optional and loaded only when a physical output is inspected.
"""

import ctypes as C
import ctypes.util
import glob
import os
import re

U32, U64 = C.c_uint32, C.c_uint64
P32, P64 = C.POINTER(U32), C.POINTER(U64)
CONNECTOR, CRTC, PLANE = 0xC0C0C0C0, 0xCCCCCCCC, 0xEEEEEEEE


# ABI: libdrm xf86drmMode.h (_drmModeObjectProperties, _drmModeProperty,
# _drmModePlaneRes, _drmModePropertyBlob) and drm_mode.h (drm_mode_modeinfo).
class Properties(C.Structure):
    _fields_ = [("count_props", U32), ("props", P32), ("prop_values", P64)]


class Property(C.Structure):
    _fields_ = [("prop_id", U32), ("flags", U32), ("name", C.c_char * 32),
                ("count_values", C.c_int), ("values", P64),
                ("count_enums", C.c_int), ("enums", C.c_void_p),
                ("count_blobs", C.c_int), ("blob_ids", P32)]


class Planes(C.Structure):
    _fields_ = [("count_planes", U32), ("planes", P32)]


class Blob(C.Structure):
    _fields_ = [("id", U32), ("length", U32), ("data", C.c_void_p)]


class Resources(C.Structure):
    _fields_ = [("count_fbs", C.c_int), ("fbs", P32),
                ("count_crtcs", C.c_int), ("crtcs", P32),
                ("count_connectors", C.c_int), ("connectors", P32),
                ("count_encoders", C.c_int), ("encoders", P32),
                ("min_width", U32), ("max_width", U32),
                ("min_height", U32), ("max_height", U32)]


class Connector(C.Structure):
    _fields_ = [("connector_id", U32), ("encoder_id", U32),
                ("connector_type", U32), ("connector_type_id", U32)]


class Mode(C.Structure):
    _fields_ = [("clock", U32), *[(name, C.c_uint16) for name in
                ("hdisplay", "hsync_start", "hsync_end", "htotal", "hskew",
                 "vdisplay", "vsync_start", "vsync_end", "vtotal", "vscan")],
                ("vrefresh", U32), ("flags", U32), ("type", U32), ("name", C.c_char * 32)]


def _library():
    lib = C.CDLL(ctypes.util.find_library("drm") or "libdrm.so.2", use_errno=True)
    signatures = {
        "drmSetClientCap": (C.c_int, [C.c_int, U64, U64]),
        "drmModeObjectGetProperties": (C.POINTER(Properties), [C.c_int, U32, U32]),
        "drmModeGetProperty": (C.POINTER(Property), [C.c_int, U32]),
        "drmModeGetPlaneResources": (C.POINTER(Planes), [C.c_int]),
        "drmModeGetPropertyBlob": (C.POINTER(Blob), [C.c_int, U32]),
        "drmModeGetResources": (C.POINTER(Resources), [C.c_int]),
        "drmModeGetConnectorCurrent": (C.POINTER(Connector), [C.c_int, U32]),
        "drmModeGetConnectorTypeName": (C.c_char_p, [U32]),
        "drmModeFreeObjectProperties": (None, [C.POINTER(Properties)]),
        "drmModeFreeProperty": (None, [C.POINTER(Property)]),
        "drmModeFreePlaneResources": (None, [C.POINTER(Planes)]),
        "drmModeFreePropertyBlob": (None, [C.POINTER(Blob)]),
        "drmModeFreeResources": (None, [C.POINTER(Resources)]),
        "drmModeFreeConnector": (None, [C.POINTER(Connector)]),
    }
    for name, (result, arguments) in signatures.items():
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments
    return lib


class Scanout:
    def __init__(self, root="/sys/class/drm", devices="/dev/dri"):
        self.root, self.devices = root, devices
        self.error = None
        self._lib = None

    def _connector(self, name):
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,63}", name):
            raise ValueError("Invalid DRM output name")
        matches = [path for path in glob.glob(os.path.join(self.root, "card*-" + name))
                   if os.path.isdir(path)]
        if len(matches) != 1:
            raise OSError("No unique DRM connector for " + name)
        path = matches[0]
        card = os.path.basename(path).removesuffix("-" + name)
        if not re.fullmatch(r"card[0-9]+", card):
            raise OSError("Invalid DRM card name")
        id_path = os.path.join(path, "connector_id")
        connector = None
        if os.path.isfile(id_path):
            with open(id_path) as source:
                connector = int(source.read().strip())
            if not 0 < connector <= 0xFFFFFFFF:
                raise ValueError("Invalid DRM connector ID")
        return os.path.join(self.devices, card), connector

    def _connector_id(self, fd, name):
        """Resolve a connector ID via libdrm on kernels without sysfs connector_id (e.g. 6.1)."""
        lib = self._lib
        pointer = lib.drmModeGetResources(fd)
        if not pointer:
            raise OSError("Could not read DRM resources")
        matches = []
        try:
            resources = pointer.contents
            if resources.count_connectors < 0 or resources.count_connectors > 4096 or (
                    resources.count_connectors and not resources.connectors):
                raise ValueError("Invalid DRM connector array")
            for index in range(resources.count_connectors):
                cid = int(resources.connectors[index])
                conn_ptr = lib.drmModeGetConnectorCurrent(fd, cid)
                if not conn_ptr:
                    continue
                try:
                    conn = conn_ptr.contents
                    type_name = lib.drmModeGetConnectorTypeName(conn.connector_type)
                    if type_name and f"{type_name.decode('ascii')}-{conn.connector_type_id}" == name:
                        matches.append(cid)
                finally:
                    lib.drmModeFreeConnector(conn_ptr)
        finally:
            lib.drmModeFreeResources(pointer)
        if len(matches) != 1 or not 0 < matches[0] <= 0xFFFFFFFF:
            raise OSError("No unique DRM connector for " + name)
        return matches[0]

    def _properties(self, fd, object_id, kind, names):
        lib = self._lib
        pointer = lib.drmModeObjectGetProperties(fd, object_id, kind)
        if not pointer:
            raise OSError("Could not read DRM object properties")
        try:
            properties = pointer.contents
            if properties.count_props > 4096 or (properties.count_props and
                    (not properties.props or not properties.prop_values)):
                raise ValueError("Invalid DRM property array")
            result = {}
            for index in range(properties.count_props):
                prop_id = properties.props[index]
                if prop_id not in names:
                    prop = lib.drmModeGetProperty(fd, prop_id)
                    if not prop:
                        raise OSError("Could not read DRM property definition")
                    try:
                        names[prop_id] = prop.contents.name.decode("ascii")
                    finally:
                        lib.drmModeFreeProperty(prop)
                result[names[prop_id]] = int(properties.prop_values[index])
            return result
        finally:
            lib.drmModeFreeObjectProperties(pointer)

    def _mode(self, fd, blob_id):
        pointer = self._lib.drmModeGetPropertyBlob(fd, blob_id)
        if not pointer:
            raise OSError("Could not read DRM mode blob")
        try:
            blob = pointer.contents
            if blob.length != C.sizeof(Mode) or not blob.data:
                raise ValueError("Invalid DRM mode blob")
            mode = Mode.from_buffer_copy(C.string_at(blob.data, blob.length))
            if not mode.hdisplay or not mode.vdisplay:
                raise ValueError("Invalid DRM mode dimensions")
            return [mode.hdisplay, mode.vdisplay]
        finally:
            self._lib.drmModeFreePropertyBlob(pointer)

    def _read(self, fd, connector):
        names = {}
        connection = self._properties(fd, connector, CONNECTOR, names)
        crtc = connection["CRTC_ID"]
        if not crtc:
            return None
        state = self._properties(fd, crtc, CRTC, names)
        if not state["ACTIVE"] or not state["MODE_ID"]:
            return None
        mode = self._mode(fd, state["MODE_ID"])
        pointer = self._lib.drmModeGetPlaneResources(fd)
        if not pointer:
            raise OSError("Could not read DRM plane resources")
        try:
            resources = pointer.contents
            if resources.count_planes > 4096 or (resources.count_planes and not resources.planes):
                raise ValueError("Invalid DRM plane array")
            primary = []
            for index in range(resources.count_planes):
                plane = int(resources.planes[index])
                props = self._properties(fd, plane, PLANE, names)
                if props["type"] == 1 and props["CRTC_ID"] == crtc and props["FB_ID"]:
                    destination = [C.c_int32(props[axis]).value for axis in ("CRTC_X", "CRTC_Y")]
                    destination += [props[axis] for axis in ("CRTC_W", "CRTC_H")]
                    if destination[2] <= 0 or destination[3] <= 0:
                        raise ValueError("Invalid DRM plane dimensions")
                    source = [props[axis] / 65536 for axis in ("SRC_X", "SRC_Y", "SRC_W", "SRC_H")]
                    primary.append({"connector": connector, "crtc": crtc, "plane": plane,
                                    "mode": mode, "destination": destination, "source": source,
                                    "fb": props["FB_ID"]})
        finally:
            self._lib.drmModeFreePlaneResources(pointer)
        # A modeset or connector reassignment during the read is not evidence
        # of a broken plane. The caller can sample again at its next boundary.
        current = self._properties(fd, crtc, CRTC, names)
        connection = self._properties(fd, connector, CONNECTOR, names)
        if (connection["CRTC_ID"] != crtc or current["ACTIVE"] != state["ACTIVE"] or
                current["MODE_ID"] != state["MODE_ID"]):
            return None
        return primary[0] if len(primary) == 1 else None

    def read(self, output_name):
        self.error = None
        try:
            device, connector = self._connector(output_name)
            if self._lib is None:
                self._lib = _library()
            fd = os.open(device, os.O_RDONLY | os.O_CLOEXEC)
            try:
                # These only expose more query properties on this private fd.
                # Neither changes KMS state, requests master, or affects labwc.
                for capability in (2, 3):  # UNIVERSAL_PLANES, ATOMIC (drm.h)
                    if self._lib.drmSetClientCap(fd, capability, 1) != 0:
                        raise OSError("DRM atomic plane queries are unsupported")
                if connector is None:
                    connector = self._connector_id(fd, output_name)
                return self._read(fd, connector)
            finally:
                os.close(fd)
        except (OSError, ValueError, KeyError, AttributeError, UnicodeError) as error:
            self.error = str(error)
            return None
