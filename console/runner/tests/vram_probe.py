#!/usr/bin/python3
"""Query a real Vulkan loader/ICD, including device dispatch through the layer."""
import ctypes as C
import json
import sys

U, U64, P = C.c_uint32, C.c_uint64, C.c_void_p
ref, ptr = C.byref, C.POINTER


class App(C.Structure):
    _fields_ = [("type", U), ("next", P), ("name", P), ("version", U),
                ("engine", P), ("engine_version", U), ("api", U)]


class InstanceInfo(C.Structure):
    _fields_ = [("type", U), ("next", P), ("flags", U), ("app", ptr(App)),
                ("layers", U), ("layer_names", P), ("exts", U), ("ext_names", P)]


class Heap(C.Structure):
    _fields_ = [("size", U64), ("flags", U)]


class Memory(C.Structure):
    _fields_ = [("types", U), ("memory_types", U * 64), ("count", U), ("heaps", Heap * 16)]


class Budget(C.Structure):
    _fields_ = [("type", U), ("next", P), ("budget", U64 * 16), ("usage", U64 * 16)]


class Memory2(C.Structure):
    _fields_ = [("type", U), ("next", P), ("memory", Memory)]


class QueueInfo(C.Structure):
    _fields_ = [("type", U), ("next", P), ("flags", U), ("family", U), ("count", U),
                ("priorities", ptr(C.c_float))]


class DeviceInfo(C.Structure):
    _fields_ = [("type", U), ("next", P), ("flags", U), ("count", U), ("queues", ptr(QueueInfo)),
                ("layers", U), ("layer_names", P), ("exts", U), ("ext_names", P), ("features", P)]


def main():
    try:
        lib = C.CDLL("libvulkan.so.1")
    except OSError:
        return 77
    gipa = lib.vkGetInstanceProcAddr
    gipa.argtypes, gipa.restype = [P, C.c_char_p], P
    instance = P()

    def function(name, result, *args):
        address = gipa(instance, name.encode())
        if not address:
            raise RuntimeError(f"loader did not resolve {name}")
        return C.CFUNCTYPE(result, *args)(address)

    app = App(api=(1 << 22) | (1 << 12))  # Vulkan 1.1
    info = InstanceInfo(type=1, app=C.pointer(app))
    status = function("vkCreateInstance", C.c_int, P, P, P)(ref(info), None, ref(instance))
    if status == -9:  # VK_ERROR_INCOMPATIBLE_DRIVER
        return 77
    assert status == 0, status
    try:
        devices = function("vkEnumeratePhysicalDevices", C.c_int, P, P, P)
        count = U()
        assert devices(instance, ref(count), None) == 0
        if not count.value:
            return 77
        handles = (P * count.value)()
        assert devices(instance, ref(count), handles) == 0
        dev = handles[0]
        memory = Memory()
        function("vkGetPhysicalDeviceMemoryProperties", None, P, P)(dev, ref(memory))
        exts = function("vkEnumerateDeviceExtensionProperties", C.c_int, P, P, P, P)
        assert exts(dev, None, ref(count), None) == 0
        # VkExtensionProperties is 256 chars followed by a uint32_t.
        names = ((C.c_char * 260) * count.value)()
        assert exts(dev, None, ref(count), names) == 0
        supported = any(n.value == b"VK_EXT_memory_budget" for n in names)
        budget = Budget(type=1000237000)
        props = Memory2(type=1000059006, next=C.addressof(budget) if supported else None)
        function("vkGetPhysicalDeviceMemoryProperties2", None, P, P)(dev, ref(props))
        sizes = [h.size for h in memory.heaps[:memory.count]]
        assert sizes and sizes == [h.size for h in props.memory.heaps[:props.memory.count]]
        # The layer observes instance queries. Device creation and destruction
        # still have to chain correctly for games to allocate GPU resources.
        priority = C.c_float(1)
        q = QueueInfo(type=2, family=0, count=1, priorities=C.pointer(priority))
        device = P()
        d = DeviceInfo(type=3, count=1, queues=C.pointer(q))
        assert function("vkCreateDevice", C.c_int, P, P, P, P)(dev, ref(d), None, ref(device)) == 0
        function("vkDestroyDevice", None, P, P)(device, None)
        print(json.dumps({"heaps": sizes, "budgets": list(budget.budget[:memory.count]) if supported else []}))
    finally:
        function("vkDestroyInstance", None, P, P)(instance, None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
