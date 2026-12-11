#!/usr/bin/env python3
"""material_recipes.py — Công thức PBR theo bề mặt: sinh MR/normal/emissive từ atlas, tiếp tuyến, mã hoá JPEG 4:4:4 / PNG RGBA."""
from __future__ import annotations

import hashlib
import math
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import jpeg_baseline  # noqa: E402

JPEG_QUALITY = 92
RECIPES: dict[str, dict] = {
    "glass": {"roughness": 0.12, "metallic": 0.06, "height": -0.30, "emissive": (255, 214, 150)},
    "stone_wall": {"roughness": 0.78, "metallic": 0.0, "height": 0.0, "emissive": None},
    "plaster_wall": {"roughness": 0.72, "metallic": 0.0, "height": 0.0, "emissive": None},
    "trim": {"roughness": 0.60, "metallic": 0.0, "height": 0.12, "emissive": None},
    "frame_metal": {"roughness": 0.42, "metallic": 0.70, "height": 0.06, "emissive": None},
    "slate_roof": {"roughness": 0.66, "metallic": 0.0, "height": 0.04, "emissive": None},
    "terracotta_roof": {"roughness": 0.80, "metallic": 0.0, "height": 0.05, "emissive": None},
    "wrought_iron": {"roughness": 0.38, "metallic": 0.85, "height": 0.08, "emissive": None},
    "teak_wood": {"roughness": 0.58, "metallic": 0.0, "height": 0.02, "emissive": None},
    "ground": {"roughness": 0.92, "metallic": 0.0, "height": 0.0, "emissive": None},
    "water": {"roughness": 0.08, "metallic": 0.02, "height": 0.0, "emissive": None},
}
DEFAULT_REGION_RECIPES: dict[str, str] = {
    "UV_SHOP_WALL": "stone_wall",
    "UV_TOWN_WALL": "plaster_wall",
    "UV_SLATE_ROOF": "slate_roof",
    "UV_TERRA_ROOF": "terracotta_roof",
    "UV_STONE_TRIM": "trim",
    "UV_WROUGHT_IRON": "wrought_iron",
    "UV_DARK_GLASS": "glass",
    "UV_TEAK_WOOD": "teak_wood",
}
_ENCODE_CACHE: dict[str, bytes] = {}


def classify_pixel(r: int, g: int, b: int) -> str:
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    if b > r + 10 and b >= g and lum < 150:
        return "glass"
    if lum < 70:
        return "frame_metal"
    if r > b + 40 and g < r - 20 and lum < 170:
        return "terracotta_roof"
    if lum > 196:
        return "plaster_wall"
    if abs(r - g) < 12 and abs(g - b) < 12:
        return "stone_wall"
    return "trim"


def _recipe_map(width: int, height: int, rgb: bytes, regions: list[tuple] | None) -> list[str]:
    names = [""] * (width * height)
    for i in range(width * height):
        names[i] = classify_pixel(rgb[3 * i], rgb[3 * i + 1], rgb[3 * i + 2])
    for u0, v0, u1, v1, recipe in regions or []:
        x0, x1 = int(u0 * width), int(math.ceil(u1 * width))
        y0, y1 = int(v0 * height), int(math.ceil(v1 * height))
        for y in range(max(0, y0), min(height, y1)):
            row = y * width
            for x in range(max(0, x0), min(width, x1)):
                i = row + x
                if recipe == "glass" or names[i] != "glass":
                    names[i] = recipe
    return names


def _window_lit(x: int, y: int, cell: int = 24) -> float:
    h = hashlib.blake2b(struct.pack("<ii", x // cell, y // cell), digest_size=2).digest()
    v = (h[0] << 8 | h[1]) / 65535.0
    return 1.0 if v < 0.62 else (0.25 if v < 0.75 else 0.0)


def derive_pbr_maps(width: int, height: int, rgb: bytes, regions: list[tuple] | None = None,
                    normal_strength: float = 2.2) -> tuple[bytes, bytes, bytes]:
    n = width * height
    names = _recipe_map(width, height, rgb, regions)
    heights = [0.0] * n
    mr = bytearray(n * 3)
    em = bytearray(n * 3)
    for i in range(n):
        rec = RECIPES[names[i]]
        r, g, b = rgb[3 * i], rgb[3 * i + 1], rgb[3 * i + 2]
        lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
        heights[i] = rec["height"] + 0.18 * (lum - 0.5)
        mr[3 * i] = 255
        mr[3 * i + 1] = max(0, min(255, int(round(rec["roughness"] * 255))))
        mr[3 * i + 2] = max(0, min(255, int(round(rec["metallic"] * 255))))
        glow = rec["emissive"]
        if glow:
            lit = _window_lit(i % width, i // width)
            em[3 * i] = int(glow[0] * lit)
            em[3 * i + 1] = int(glow[1] * lit)
            em[3 * i + 2] = int(glow[2] * lit)
    nm = bytearray(n * 3)
    for y in range(height):
        ym = (y - 1) % height
        yp = (y + 1) % height
        for x in range(width):
            xm = (x - 1) % width
            xp = (x + 1) % width
            dx = (heights[y * width + xp] - heights[y * width + xm]) * normal_strength
            dy = (heights[yp * width + x] - heights[ym * width + x]) * normal_strength
            inv = 1.0 / math.sqrt(dx * dx + dy * dy + 1.0)
            i = 3 * (y * width + x)
            nm[i] = max(0, min(255, int(round((-dx * inv * 0.5 + 0.5) * 255))))
            nm[i + 1] = max(0, min(255, int(round((dy * inv * 0.5 + 0.5) * 255))))
            nm[i + 2] = max(0, min(255, int(round((inv * 0.5 + 0.5) * 255))))
    return bytes(mr), bytes(nm), bytes(em)


def compute_tangents(positions: list[tuple], normals: list[tuple], uvs: list[tuple], indices: list[int]) -> list[tuple[float, float, float, float]]:
    count = len(positions)
    tan = [[0.0, 0.0, 0.0] for _ in range(count)]
    bit = [[0.0, 0.0, 0.0] for _ in range(count)]
    for k in range(0, len(indices) - 2, 3):
        i0, i1, i2 = indices[k], indices[k + 1], indices[k + 2]
        p0, p1, p2 = positions[i0], positions[i1], positions[i2]
        w0, w1, w2 = uvs[i0], uvs[i1], uvs[i2]
        e1 = (p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2])
        e2 = (p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2])
        s1, t1 = w1[0] - w0[0], w1[1] - w0[1]
        s2, t2 = w2[0] - w0[0], w2[1] - w0[1]
        det = s1 * t2 - s2 * t1
        if abs(det) < 1e-12:
            continue
        r = 1.0 / det
        sd = ((t2 * e1[0] - t1 * e2[0]) * r, (t2 * e1[1] - t1 * e2[1]) * r, (t2 * e1[2] - t1 * e2[2]) * r)
        td = ((s1 * e2[0] - s2 * e1[0]) * r, (s1 * e2[1] - s2 * e1[1]) * r, (s1 * e2[2] - s2 * e1[2]) * r)
        for i in (i0, i1, i2):
            tan[i][0] += sd[0]
            tan[i][1] += sd[1]
            tan[i][2] += sd[2]
            bit[i][0] += td[0]
            bit[i][1] += td[1]
            bit[i][2] += td[2]
    out: list[tuple[float, float, float, float]] = []
    for i in range(count):
        n = normals[i]
        t = tan[i]
        d = n[0] * t[0] + n[1] * t[1] + n[2] * t[2]
        tx, ty, tz = t[0] - n[0] * d, t[1] - n[1] * d, t[2] - n[2] * d
        ln = math.sqrt(tx * tx + ty * ty + tz * tz)
        if ln < 1e-9:
            helper = (0.0, 0.0, 1.0) if abs(n[1]) > 0.9 else (0.0, 1.0, 0.0)
            tx = helper[1] * n[2] - helper[2] * n[1]
            ty = helper[2] * n[0] - helper[0] * n[2]
            tz = helper[0] * n[1] - helper[1] * n[0]
            ln = math.sqrt(tx * tx + ty * ty + tz * tz) or 1.0
        tx, ty, tz = tx / ln, ty / ln, tz / ln
        cx = n[1] * tz - n[2] * ty
        cy = n[2] * tx - n[0] * tz
        cz = n[0] * ty - n[1] * tx
        b = bit[i]
        w = -1.0 if (cx * b[0] + cy * b[1] + cz * b[2]) < 0.0 else 1.0
        out.append((round(tx, 6), round(ty, 6), round(tz, 6), w))
    return out


def _png_chunk(tag: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)


def encode_png(width: int, height: int, pixels: bytes, channels: int = 4) -> bytes:
    color_type = {1: 0, 3: 2, 4: 6}[channels]
    stride = width * channels
    raw = b"".join(b"\x00" + pixels[y * stride: (y + 1) * stride] for y in range(height))
    return (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0))
            + _png_chunk(b"IDAT", zlib.compress(raw, 9)) + _png_chunk(b"IEND", b""))


def encode_texture(width: int, height: int, pixels: bytes, channels: int = 3, quality: int = JPEG_QUALITY) -> tuple[bytes, str]:
    if channels == 4:
        alpha_opaque = all(pixels[i] == 255 for i in range(3, len(pixels), 4))
        if not alpha_opaque:
            return encode_png(width, height, pixels, 4), "image/png"
        pixels = bytes(pixels[i] for i in range(len(pixels)) if i % 4 != 3)
        channels = 3
    if channels == 1:
        pixels = bytes(v for v in pixels for _ in range(3))
    key = hashlib.sha256(struct.pack("<IIi", width, height, quality) + pixels).hexdigest()
    blob = _ENCODE_CACHE.get(key)
    if blob is None:
        blob = jpeg_baseline.encode_rgb_jpeg(width, height, pixels, quality)
        _ENCODE_CACHE[key] = blob
    return blob, "image/jpeg"


def jpeg_info(blob: bytes) -> dict:
    return jpeg_baseline.jpeg_info(blob)


def decode_jpeg_rgb(blob: bytes) -> tuple[int, int, bytes]:
    return jpeg_baseline.decode_rgb(blob)


def downsample_rgb(width: int, height: int, rgb: bytes, factor: int = 2) -> tuple[int, int, bytes]:
    if factor <= 1:
        return width, height, rgb
    w2, h2 = max(1, width // factor), max(1, height // factor)
    out = bytearray(w2 * h2 * 3)
    f2 = factor * factor
    for y in range(h2):
        for x in range(w2):
            acc = [0, 0, 0]
            for dy in range(factor):
                row = ((y * factor + dy) * width + x * factor) * 3
                for dx in range(factor):
                    acc[0] += rgb[row + 3 * dx]
                    acc[1] += rgb[row + 3 * dx + 1]
                    acc[2] += rgb[row + 3 * dx + 2]
            o = 3 * (y * w2 + x)
            out[o] = acc[0] // f2
            out[o + 1] = acc[1] // f2
            out[o + 2] = acc[2] // f2
    return w2, h2, bytes(out)


def leaf_card_rgba(size: int = 128, seed: int = 3) -> bytes:
    out = bytearray(size * size * 4)
    c = size / 2.0
    for y in range(size):
        for x in range(size):
            i = 4 * (y * size + x)
            dx, dy = (x - c) / c, (y - c) / c
            d = math.sqrt(dx * dx + dy * dy)
            h = hashlib.blake2b(struct.pack("<iii", x // 6, y // 6, seed), digest_size=1).digest()[0] / 255.0
            alpha = 255 if (d < 0.78 and h > 0.22) or d < 0.35 else 0
            shade = 0.72 + 0.28 * h
            out[i] = int(236 * shade)
            out[i + 1] = int(240 * shade)
            out[i + 2] = int(232 * shade)
            out[i + 3] = alpha
    return bytes(out)
