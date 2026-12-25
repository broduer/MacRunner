"""Draw tray badge PNG and ICO icons for MacRunner, with no third-party packages."""

from __future__ import annotations

import math
import struct
import zlib
from typing import Any


def tray_failed_count(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def tray_badge_text(failed_count: Any) -> str:
    count = tray_failed_count(failed_count)
    if count <= 0:
        return ""
    return str(count) if count <= 99 else "99+"


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
BADGE_DIGITS = {
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("00110", "01000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00010", "01100"),
    "+": ("00000", "00100", "00100", "11111", "00100", "00100", "00000"),
}


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def _decode_png_rgba(png: bytes) -> tuple[int, int, list[bytearray]]:
    if not png.startswith(PNG_SIGNATURE):
        raise ValueError("Not a PNG image.")
    pos = len(PNG_SIGNATURE)
    idat = bytearray()
    width = height = 0
    color_type = 0
    while pos + 8 <= len(png):
        length, kind = struct.unpack_from(">I4s", png, pos)
        data = png[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, depth, color_type, _compression, _filter, interlace = struct.unpack(">IIBBBBB", data)
            if depth != 8 or color_type not in (2, 6) or interlace != 0:
                raise ValueError("Unsupported PNG format.")
        elif kind == b"IDAT":
            idat.extend(data)
        elif kind == b"IEND":
            break
    if width <= 0 or height <= 0:
        raise ValueError("PNG has no image data.")
    bpp = 4 if color_type == 6 else 3
    stride = width * bpp
    raw = zlib.decompress(bytes(idat))
    rows: list[bytearray] = []
    previous = bytearray(stride)
    offset = 0
    for _ in range(height):
        filter_type = raw[offset]
        offset += 1
        row = bytearray(raw[offset : offset + stride])
        offset += stride
        if filter_type == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif filter_type == 2:
            for i in range(stride):
                row[i] = (row[i] + previous[i]) & 0xFF
        elif filter_type == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + previous[i]) >> 1)) & 0xFF
        elif filter_type == 4:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                upper = previous[i]
                upper_left = previous[i - bpp] if i >= bpp else 0
                estimate = left + upper - upper_left
                pa, pb, pc = abs(estimate - left), abs(estimate - upper), abs(estimate - upper_left)
                predictor = left if pa <= pb and pa <= pc else (upper if pb <= pc else upper_left)
                row[i] = (row[i] + predictor) & 0xFF
        elif filter_type != 0:
            raise ValueError("Unsupported PNG filter.")
        if bpp == 3:
            rgba = bytearray(width * 4)
            for x in range(width):
                rgba[x * 4 : x * 4 + 3] = row[x * 3 : x * 3 + 3]
                rgba[x * 4 + 3] = 255
            rows.append(rgba)
        else:
            rows.append(row)
        previous = row
    return width, height, rows


def _encode_png_rgba(width: int, height: int, rows: list[bytearray]) -> bytes:
    raw = b"".join(b"\x00" + bytes(row) for row in rows)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, 9))
        + _png_chunk(b"IEND", b"")
    )


def _ico_png_entry(ico: bytes, preferred_size: int = 32) -> bytes:
    if len(ico) < 6:
        raise ValueError("Not an ICO file.")
    _reserved, kind, count = struct.unpack_from("<HHH", ico, 0)
    if kind != 1:
        raise ValueError("Not an ICO file.")
    fallback: bytes | None = None
    for index in range(count):
        entry = 6 + 16 * index
        if entry + 16 > len(ico):
            break
        width, _height, _colors, _reserved, _planes, _bpp, size, offset = struct.unpack_from("<BBBBHHII", ico, entry)
        width = width or 256
        if offset + size > len(ico):
            continue
        data = ico[offset : offset + size]
        if not data.startswith(PNG_SIGNATURE):
            continue
        if width == preferred_size:
            return data
        if fallback is None:
            fallback = data
    if fallback is None:
        raise ValueError("The ICO file has no PNG image.")
    return fallback


def _draw_badge(rows: list[bytearray], width: int, height: int, text: str) -> None:
    center_x = width - 9.5
    center_y = height - 9.5
    for y in range(height):
        for x in range(width):
            distance = math.hypot((x + 0.5) - center_x, (y + 0.5) - center_y)
            if distance <= 8.0:
                rows[y][x * 4 : x * 4 + 4] = bytes((217, 74, 48, 255))
            elif distance <= 9.2:
                rows[y][x * 4 : x * 4 + 4] = bytes((255, 255, 255, 255))
    glyphs = [BADGE_DIGITS.get(char, BADGE_DIGITS["+"]) for char in text]
    if not glyphs:
        return
    gap = 1 if len(glyphs) <= 2 else 0
    text_width = len(glyphs) * 5 + (len(glyphs) - 1) * gap
    start_x = int(round(center_x - text_width / 2))
    start_y = int(round(center_y - 7 / 2))
    for glyph_index, glyph in enumerate(glyphs):
        base_x = start_x + glyph_index * (5 + gap)
        for row_index, pattern in enumerate(glyph):
            y = start_y + row_index
            if not 0 <= y < height:
                continue
            for col_index, bit in enumerate(pattern):
                if bit != "1":
                    continue
                x = base_x + col_index
                if 0 <= x < width:
                    rows[y][x * 4 : x * 4 + 4] = bytes((255, 255, 255, 255))


def tray_badge_ico_bytes(base_ico: bytes, failed_count: Any) -> bytes:
    """Return a 32x32 ICO with a red count badge drawn on the base app icon."""
    text = tray_badge_text(failed_count)
    if not text:
        return base_ico
    png = _ico_png_entry(base_ico, 32)
    width, height, rows = _decode_png_rgba(png)
    if width != height or width < 24:
        raise ValueError("The tray icon must be square and at least 24 pixels wide.")
    _draw_badge(rows, width, height, text)
    badge_png = _encode_png_rgba(width, height, rows)
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", width if width < 256 else 0, height if height < 256 else 0, 0, 0, 1, 32, len(badge_png), 22)
    return header + entry + badge_png
