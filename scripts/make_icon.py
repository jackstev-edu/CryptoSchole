"""Generate the CryptoSchole icon (assets/cryptoschole.ico + .svg) with no third-party packages.

Design (original): a dark rounded tile with a normal-distribution bell curve. The area to the
right of the strike line is filled — that shaded tail is N(d2), the probability a binary pays.

    python scripts/make_icon.py
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BG = (11, 14, 20)
TILE = (17, 24, 39)
CURVE = (94, 234, 212)
TAIL = (251, 191, 36)
AXIS = (71, 85, 105)

STRIKE_X = 0.60  # strike line position, as a fraction of the tile width


def bell(x: float) -> float:
    """Curve height (0..1) at horizontal position x (0..1)."""
    z = (x - 0.46) / 0.17
    return math.exp(-0.5 * z * z)


def curve_y(x: float) -> float:
    return 0.76 - 0.50 * bell(x)


def pixel(u: float, v: float) -> tuple[int, int, int, float]:
    """Colour + alpha at normalized coordinates (u right, v down)."""
    # rounded-square tile
    r = 0.22
    dx = max(abs(u - 0.5) - (0.5 - r), 0.0)
    dy = max(abs(v - 0.5) - (0.5 - r), 0.0)
    if math.hypot(dx, dy) > r:
        return (*BG, 0.0)
    colour = TILE
    if 0.12 <= u <= 0.88:
        y = curve_y(u)
        if u >= STRIKE_X and y <= v <= 0.76:
            colour = TAIL
        if abs(v - 0.76) <= 0.014:
            colour = AXIS
        # stroke: distance to the curve, approximated along the normal
        slope = (curve_y(u + 0.002) - curve_y(u - 0.002)) / 0.004
        if abs(v - y) / math.sqrt(1 + slope * slope) <= 0.030:
            colour = CURVE
        if abs(u - STRIKE_X) <= 0.012 and y - 0.06 <= v <= 0.76 and colour != CURVE:
            colour = (255, 255, 255)
    return (*colour, 1.0)


def render(size: int, ss: int = 4) -> bytes:
    """RGBA bytes, supersampled for anti-aliasing."""
    out = bytearray()
    n = size * ss
    for py in range(size):
        for px in range(size):
            r = g = b = a = 0.0
            for sy in range(ss):
                for sx in range(ss):
                    cr, cg, cb, ca = pixel((px * ss + sx + 0.5) / n, (py * ss + sy + 0.5) / n)
                    r += cr * ca
                    g += cg * ca
                    b += cb * ca
                    a += ca
            if a > 0:
                out += bytes((round(r / a), round(g / a), round(b / a), round(255 * a / (ss * ss))))
            else:
                out += b"\x00\x00\x00\x00"
    return bytes(out)


def png(size: int, rgba: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + rgba[y * size * 4 : (y + 1) * size * 4] for y in range(size))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def ico(sizes: list[int]) -> bytes:
    images = [png(s, render(s)) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = b""
    for size, data in zip(sizes, images, strict=True):
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return header + entries + b"".join(images)


def svg() -> str:
    pts = [(12 + 76 * i / 60, 100 * curve_y(0.12 + 0.76 * i / 60)) for i in range(61)]
    line = " ".join(f"{x:.2f},{y:.2f}" for x, y in pts)
    tail = [(x, y) for x, y in pts if x >= STRIKE_X * 100]
    area = f"M{tail[0][0]:.2f},76 " + " ".join(f"L{x:.2f},{y:.2f}" for x, y in tail) + f" L{tail[-1][0]:.2f},76 Z"

    def hexc(c: tuple[int, int, int]) -> str:
        return "#%02x%02x%02x" % c

    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" role="img" aria-label="CryptoSchole">\n'
        f'  <rect width="100" height="100" rx="22" fill="{hexc(TILE)}"/>\n'
        f'  <path d="{area}" fill="{hexc(TAIL)}"/>\n'
        f'  <line x1="12" y1="76" x2="88" y2="76" stroke="{hexc(AXIS)}" stroke-width="2.6" stroke-linecap="round"/>\n'
        f'  <line x1="{STRIKE_X * 100:.0f}" y1="{100 * curve_y(STRIKE_X) - 6:.1f}" x2="{STRIKE_X * 100:.0f}" y2="76" stroke="#fff" stroke-width="2.2"/>\n'
        f'  <polyline points="{line}" fill="none" stroke="{hexc(CURVE)}" stroke-width="5.5" stroke-linecap="round" stroke-linejoin="round"/>\n'
        "</svg>\n"
    )


def main() -> None:
    assets = ROOT / "assets"
    assets.mkdir(exist_ok=True)
    (assets / "cryptoschole.ico").write_bytes(ico([16, 24, 32, 48, 64, 128, 256]))
    (assets / "cryptoschole.svg").write_text(svg(), encoding="utf-8", newline="\n")
    (assets / "cryptoschole.png").write_bytes(png(256, render(256)))
    print("wrote", assets / "cryptoschole.ico", assets / "cryptoschole.svg", assets / "cryptoschole.png")


if __name__ == "__main__":
    main()
