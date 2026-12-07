"""Read the product cache written by Steam. All offsets and allocations are bounded."""
import os
import struct
import zlib

MAX_RECORD = 32 << 20
MAX_STRINGS = 500_000
MAX_APPS = 1_000_000
MAX_FILE = 2 << 30


def read(stream, size, limit):
    if not 0 <= size <= limit:
        raise ValueError("Oversized Steam cache section.")
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("Incomplete Steam cache.")
    return data


class Buffer:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def take(self, size):
        end = self.pos + size
        if end > len(self.data):
            raise ValueError("Incomplete binary VDF.")
        data = self.data[self.pos:end]
        self.pos = end
        return data

    def u32(self):
        return int.from_bytes(self.take(4), "little")

    def string(self):
        end = self.data.find(b"\0", self.pos, self.pos + (2 << 20))
        if end < 0:
            raise ValueError("Unterminated binary VDF string.")
        value = self.data[self.pos:end].decode("utf-8", "replace")
        self.pos = end + 1
        return value

    def tree(self, keys=None, depth=0):
        if not depth:
            self.fields = 0
        if depth > 48:
            raise ValueError("Deeply nested binary VDF.")
        obj = {}
        while True:
            kind = self.take(1)[0]
            if kind == 8:
                return obj
            self.fields += 1
            if self.fields > 500_000:
                raise ValueError("Too many fields in binary VDF record.")
            if keys is None:
                key = self.string().lower()
            else:
                index = self.u32()
                if index >= len(keys):
                    raise ValueError("Invalid appinfo string index.")
                key = keys[index]
            if kind == 0:
                value = self.tree(keys, depth + 1)
            elif kind == 1:
                value = self.string()
            elif kind in (2, 4, 6):
                value = self.u32()
            elif kind == 3:
                value, = struct.unpack("<f", self.take(4))
            elif kind in (7, 10):
                value = int.from_bytes(self.take(8), "little")
            elif kind == 5:
                length = self.u32()
                if length > 1 << 20:
                    raise ValueError("Oversized binary VDF wide string.")
                value = self.take(length * 2).decode("utf-16-le", "replace").rstrip("\0")
            else:
                raise ValueError("Unsupported binary VDF value type.")
            obj[key] = value


def _strings(data, count):
    if count > MAX_STRINGS:
        raise ValueError("Oversized appinfo string table.")
    buf = Buffer(data)
    keys = [buf.string().lower() for _ in range(count)]
    if buf.pos != len(data):
        raise ValueError("Invalid appinfo string table length.")
    return keys


def _common(data, keys):
    buf = Buffer(data)
    root = buf.tree(keys)
    if buf.pos != len(data):
        raise ValueError("Unexpected trailing appinfo data.")
    fields = root.get("appinfo", root)
    return fields.get("common", {}) if isinstance(fields, dict) else {}


def _shard(stream, size, wanted):
    header = read(stream, 36, 36)
    index, shards, count, ilen, nkeys, klen, dlen, checksum, _ = struct.unpack("<9I", header)
    if not 0 <= index < shards <= 256 or count > MAX_APPS or 44 + ilen + klen + dlen != size:
        raise ValueError("Invalid appinfo shard header.")
    index_bytes = read(stream, ilen, MAX_RECORD)
    key_bytes = read(stream, klen, MAX_RECORD)
    if zlib.crc32(key_bytes, zlib.crc32(index_bytes)) != checksum:
        raise ValueError("Incomplete appinfo shard index.")
    keys = _strings(key_bytes, nkeys)
    entries = Buffer(index_bytes)
    start = stream.tell()
    for _ in range(count):
        appid, offset, length, summary_size = struct.unpack("<4I", entries.take(16))
        entries.take(summary_size)
        if length < 20 or offset + length > dlen:
            raise ValueError("Invalid appinfo shard entry.")
        if appid in wanted:
            stream.seek(start + offset + 20)
            yield appid, _common(read(stream, length - 20, MAX_RECORD), keys)
    if entries.pos != ilen:
        raise ValueError("Unexpected appinfo index length.")


def apps(path, wanted):
    """Yield requested app IDs and their common metadata, skipping unrelated payloads."""
    with path.open("rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        magic, universe = struct.unpack("<II", read(stream, 8, 8))
        if size > MAX_FILE or universe != 1:
            raise ValueError("Invalid Steam appinfo header.")
        if magic == 0x0756442A:
            yield from _shard(stream, size, wanted)
            return
        if magic not in (0x07564428, 0x07564429):
            raise ValueError("Unsupported Steam appinfo version.")
        end, keys = size, None
        if magic == 0x07564429:
            end, = struct.unpack("<Q", read(stream, 8, 8))
            if not 20 <= end <= size - 4:
                raise ValueError("Invalid appinfo table offset.")
            stream.seek(end)
            count, = struct.unpack("<I", read(stream, 4, 4))
            keys = _strings(read(stream, size - stream.tell(), MAX_RECORD), count)
            stream.seek(16)
        for _ in range(MAX_APPS):
            appid, = struct.unpack("<I", read(stream, 4, 4))
            if appid == 0:
                if stream.tell() != end:
                    raise ValueError("Unexpected appinfo record boundary.")
                return
            length, = struct.unpack("<I", read(stream, 4, 4))
            next_entry = stream.tell() + length
            if length < 60 or next_entry > end:
                raise ValueError("Invalid appinfo record size.")
            if appid in wanted:
                stream.seek(60, os.SEEK_CUR)
                yield appid, _common(read(stream, length - 60, MAX_RECORD), keys)
            else:
                stream.seek(next_entry)
        raise ValueError("Too many Steam app records.")


def granted_apps(path, licenses):
    """Intersect machine-wide cached package metadata with the user's license IDs."""
    with path.open("rb") as stream:
        buf = Buffer(read(stream, os.fstat(stream.fileno()).st_size, 128 << 20))
    magic, universe = buf.u32(), buf.u32()
    if magic not in (0x06565527, 0x06565528) or universe != 1:
        raise ValueError("Unsupported Steam packageinfo header.")
    granted = set()
    for _ in range(MAX_APPS):
        package = buf.u32()
        if package == 0xffffffff:
            if buf.pos != len(buf.data):
                raise ValueError("Unexpected packageinfo trailer.")
            return granted
        buf.take(32 if magic == 0x06565528 else 24)
        tree = buf.tree()
        package_data = tree.get(str(package), {})
        if package and package in licenses and isinstance(package_data, dict):
            ids = package_data.get("appids", {})
            if isinstance(ids, dict):
                granted.update(int(i) for i in ids.values()
                               if str(i).isascii() and str(i).isdecimal() and len(str(i)) <= 10)
    raise ValueError("Too many Steam packages.")
