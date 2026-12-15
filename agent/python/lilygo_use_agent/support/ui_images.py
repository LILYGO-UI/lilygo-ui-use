"""Bounded PNG / P6 handling shared by the isolated test runner and the publisher."""

import re
import struct
import zlib

MAX_IMAGE = 6 * 1024 * 1024
MAX_PIXELS = 4096 * 4096
MAX_BATCH = 18 * 1024 * 1024
SIGNATURE = b"\x89PNG\r\n\x1a\n"
FILENAME = re.compile(r"[a-z0-9][a-z0-9-]{0,60}\.png")


def chunk(kind, payload):
    return struct.pack("!I", len(payload)) + kind + payload + struct.pack("!I", zlib.crc32(kind + payload))


def png(data):
    if not data.startswith(SIGNATURE) or not 45 <= len(data) <= MAX_IMAGE:
        raise ValueError("Invalid or oversized PNG screenshot")
    pos, kept, compressed = 8, [], []
    width = height = 0
    while pos + 12 <= len(data):
        length, kind = struct.unpack_from("!I4s", data, pos)
        end = pos + 12 + length
        if (
            end > len(data)
            or zlib.crc32(data[pos + 4 : end - 4]) != struct.unpack_from("!I", data, end - 4)[0]
        ):
            raise ValueError("Invalid PNG chunk")
        value = data[pos + 8 : end - 4]
        if not kept and kind != b"IHDR":
            raise ValueError("Missing PNG header")
        if kind == b"IHDR":
            if kept or length != 13:
                raise ValueError("Invalid PNG header")
            width, height, depth, color, method, filtering, interlace = struct.unpack("!IIBBBBB", value)
            depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
            if (
                not width
                or not height
                or width * height > MAX_PIXELS
                or max(width, height) > 8192
                or depth not in depths.get(color, ())
                or method
                or filtering
                or interlace not in (0, 1)
            ):
                raise ValueError("Unsupported PNG dimensions or format")
        if kind == b"IDAT":
            compressed.append(value)
        if kind in (b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"):
            kept.append(data[pos:end])
        elif not kind[0] & 32:
            raise ValueError("Unknown critical PNG chunk")
        pos = end
        if kind == b"IEND":
            if length or pos != len(data):
                raise ValueError("Unexpected trailing PNG data")
            break
    if not compressed or kept[-1][4:8] != b"IEND":
        raise ValueError("Incomplete screenshot")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    passes = (
        ((0, 0, 1, 1),)
        if not interlace
        else (
            (0, 0, 8, 8),
            (4, 0, 8, 8),
            (0, 4, 4, 8),
            (2, 0, 4, 4),
            (0, 2, 2, 4),
            (1, 0, 2, 2),
            (0, 1, 1, 2),
        )
    )
    size = 0
    for x, y, sx, sy in passes:
        cols, rows = (width - x + sx - 1) // sx, (height - y + sy - 1) // sy
        if cols > 0 and rows > 0:
            size += rows * (1 + (cols * channels * depth + 7) // 8)
    dec = zlib.decompressobj()
    try:
        actual_size = len(dec.decompress(b"".join(compressed), size + 1))
    except zlib.error as exc:
        raise ValueError("Invalid PNG pixels") from exc
    if actual_size != size or not dec.eof or dec.unused_data:
        raise ValueError("Invalid PNG scanlines")
    return SIGNATURE + b"".join(kept), width, height


def from_ppm(data):
    header = re.match(rb"P6\s+(\d{1,5})\s+(\d{1,5})\s+255(?:\r\n|\s)", data)
    if not header:
        raise ValueError("Unsupported PPM screenshot")
    width, height = map(int, header.groups())
    if (
        not width
        or not height
        or width * height > MAX_PIXELS
        or len(data) - header.end() != width * height * 3
    ):
        raise ValueError("Invalid PPM image size")
    stride = width * 3
    pixels = memoryview(data)[header.end() :]
    compressor = zlib.compressobj()
    rows = [
        compressor.compress(b"\0" + pixels[i : i + stride].tobytes()) for i in range(0, len(pixels), stride)
    ]
    rows.append(compressor.flush())
    return (
        SIGNATURE
        + chunk(b"IHDR", struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", b"".join(rows))
        + chunk(b"IEND", b"")
    )
