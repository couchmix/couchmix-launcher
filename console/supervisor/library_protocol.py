"""Newline-delimited library replies, with size-bounded frames for capable clients."""
import json


SECTIONS = ("games", "steam_history", "steam_free")
FRAME_BYTES = 512 << 10


def encode(message):
    return (json.dumps(message, separators=(",", ":"), allow_nan=False) + "\n").encode()


def frames(reply, negotiated, limit=FRAME_BYTES):
    """Encode the ordinary reply when small, otherwise stream records by section."""
    if not negotiated or not reply["ok"] or sum(len(reply[name]) for name in SECTIONS) <= 1024:
        ordinary = encode(reply)
        if not negotiated or not reply["ok"] or len(ordinary) <= limit:
            yield True, ordinary
            return
    count = 0
    for section in SECTIONS:
        rows = bytearray()
        for record in reply[section]:
            item = encode(record).rstrip(b"\n")
            # Leave room for the section, index and JSON envelope.
            if len(item) + 128 > limit:
                raise ValueError("A library game record is too large to display.")
            if rows and len(rows) + len(item) + 128 > limit:
                yield False, _chunk(section, count, rows)
                count += 1
                rows.clear()
            if rows:
                rows.extend(b",")
            rows.extend(item)
        if rows:
            yield False, _chunk(section, count, rows)
            count += 1
    final = {key: value for key, value in reply.items() if key not in SECTIONS}
    yield True, encode({**final, "chunk_count": count})


def _chunk(section, index, rows):
    header = f'{{"event":"library_chunk","section":"{section}","index":{index},"rows":['.encode()
    return header + rows + b"]}\n"
