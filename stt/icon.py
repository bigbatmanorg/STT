"""The STT icon: a white microphone on a rounded, coloured tile.

Drawn here from a few shapes, so the tray (whose colour shows the state), the windows and
the menu entry share one picture at any size and no image files are needed.
"""

from __future__ import annotations

import struct
import zlib
from functools import cache
from math import hypot

RGB = tuple[int, int, int]
BLUE: RGB = (59, 111, 224)
WINDOW_SIZES = (128, 64, 48, 32, 16)


def _line(x: float, y: float, x1: float, y1: float, x2: float, y2: float) -> float:
    """Distance from a point to a line segment."""
    dx, dy = x2 - x1, y2 - y1
    t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy)))
    return hypot(x - x1 - t * dx, y - y1 - t * dy)


def _tile(x: float, y: float) -> float:
    """Signed distance to the tile's edge (negative inside); the icon is 1 x 1."""
    half, radius = 0.48, 0.22
    qx, qy = abs(x - 0.5) - half + radius, abs(y - 0.5) - half + radius
    return hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - radius


def _microphone(x: float, y: float) -> float:
    x = abs(x - 0.5)  # left and right halves are the same
    head = _line(x, y, 0, 0.29, 0, 0.44) - 0.135
    # The holder: a half circle under the head, with round ends.
    holder = abs(hypot(x, y - 0.45) - 0.235) if y > 0.45 else hypot(x - 0.235, y - 0.45)
    stand = min(_line(x, y, 0, 0.685, 0, 0.81), _line(x, y, 0, 0.81, 0.13, 0.81))
    return min(head, min(holder, stand) - 0.036)


@cache
def rgba(color: RGB, size: int) -> bytes:
    """The icon as RGBA pixels, row by row."""
    out = bytearray()
    for row in range(size):
        y = (row + 0.5) / size
        light = 0.22 * (1 - y)  # the tile is a little lighter at the top
        tile = [c + (255 - c) * light for c in color]
        for column in range(size):
            x = (column + 0.5) / size
            # Distances in pixels give smooth edges.
            alpha = max(0.0, min(1.0, 0.5 - _tile(x, y) * size))
            white = max(0.0, min(1.0, 0.5 - _microphone(x, y) * size))
            out += bytes(round(c + (255 - c) * white) for c in tile)
            out.append(round(255 * alpha))
    return bytes(out)


def argb(color: RGB, size: int) -> bytes:
    """ARGB32 in network byte order, as the tray protocol wants it."""
    data, out = rgba(color, size), bytearray(size * size * 4)
    out[0::4] = data[3::4]
    out[1::4], out[2::4], out[3::4] = data[0::4], data[1::4], data[2::4]
    return bytes(out)


def png(color: RGB, size: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    data, stride = rgba(color, size), size * 4
    rows = b"".join(b"\0" + data[i : i + stride] for i in range(0, len(data), stride))
    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows, 9))
        + chunk(b"IEND", b"")
    )
