#!/usr/bin/env python3
"""jpeg_baseline.py — Bộ mã hoá JPEG baseline 4:4:4 thuần stdlib (không lấy mẫu màu, chất lượng 1..100)."""
from __future__ import annotations

import math
import struct

STD_LUMA_QUANT = [
    16, 11, 10, 16, 24, 40, 51, 61,
    12, 12, 14, 19, 26, 58, 60, 55,
    14, 13, 16, 24, 40, 57, 69, 56,
    14, 17, 22, 29, 51, 87, 80, 62,
    18, 22, 37, 56, 68, 109, 103, 77,
    24, 35, 55, 64, 81, 104, 113, 92,
    49, 64, 78, 87, 103, 121, 120, 101,
    72, 92, 95, 98, 112, 100, 103, 99,
]
STD_CHROMA_QUANT = [
    17, 18, 24, 47, 99, 99, 99, 99,
    18, 21, 26, 66, 99, 99, 99, 99,
    24, 26, 56, 99, 99, 99, 99, 99,
    47, 66, 99, 99, 99, 99, 99, 99,
    99, 99, 99, 99, 99, 99, 99, 99,
    99, 99, 99, 99, 99, 99, 99, 99,
    99, 99, 99, 99, 99, 99, 99, 99,
    99, 99, 99, 99, 99, 99, 99, 99,
]
ZIGZAG = [
    0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5,
    12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6, 7, 14, 21, 28,
    35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51,
    58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63,
]
DC_LUMA_BITS = [0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0]
DC_LUMA_VALS = list(range(12))
DC_CHROMA_BITS = [0, 3, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0]
DC_CHROMA_VALS = list(range(12))
AC_LUMA_BITS = [0, 2, 1, 3, 3, 2, 4, 3, 5, 5, 4, 4, 0, 0, 1, 0x7D]
AC_LUMA_VALS = [
    0x01, 0x02, 0x03, 0x00, 0x04, 0x11, 0x05, 0x12, 0x21, 0x31, 0x41, 0x06, 0x13, 0x51, 0x61, 0x07,
    0x22, 0x71, 0x14, 0x32, 0x81, 0x91, 0xA1, 0x08, 0x23, 0x42, 0xB1, 0xC1, 0x15, 0x52, 0xD1, 0xF0,
    0x24, 0x33, 0x62, 0x72, 0x82, 0x09, 0x0A, 0x16, 0x17, 0x18, 0x19, 0x1A, 0x25, 0x26, 0x27, 0x28,
    0x29, 0x2A, 0x34, 0x35, 0x36, 0x37, 0x38, 0x39, 0x3A, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49,
    0x4A, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59, 0x5A, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68, 0x69,
    0x6A, 0x73, 0x74, 0x75, 0x76, 0x77, 0x78, 0x79, 0x7A, 0x83, 0x84, 0x85, 0x86, 0x87, 0x88, 0x89,
    0x8A, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98, 0x99, 0x9A, 0xA2, 0xA3, 0xA4, 0xA5, 0xA6, 0xA7,
    0xA8, 0xA9, 0xAA, 0xB2, 0xB3, 0xB4, 0xB5, 0xB6, 0xB7, 0xB8, 0xB9, 0xBA, 0xC2, 0xC3, 0xC4, 0xC5,
    0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9, 0xDA, 0xE1, 0xE2,
    0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9, 0xEA, 0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6, 0xF7, 0xF8,
    0xF9, 0xFA,
]
AC_CHROMA_BITS = [0, 2, 1, 2, 4, 4, 3, 4, 7, 5, 4, 4, 0, 1, 2, 0x77]
AC_CHROMA_VALS = [
    0x00, 0x01, 0x02, 0x03, 0x11, 0x04, 0x05, 0x21, 0x31, 0x06, 0x12, 0x41, 0x51, 0x07, 0x61, 0x71,
    0x13, 0x22, 0x32, 0x81, 0x08, 0x14, 0x42, 0x91, 0xA1, 0xB1, 0xC1, 0x09, 0x23, 0x33, 0x52, 0xF0,
    0x15, 0x62, 0x72, 0xD1, 0x0A, 0x16, 0x24, 0x34, 0xE1, 0x25, 0xF1, 0x17, 0x18, 0x19, 0x1A, 0x26,
    0x27, 0x28, 0x29, 0x2A, 0x35, 0x36, 0x37, 0x38, 0x39, 0x3A, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48,
    0x49, 0x4A, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59, 0x5A, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68,
    0x69, 0x6A, 0x73, 0x74, 0x75, 0x76, 0x77, 0x78, 0x79, 0x7A, 0x82, 0x83, 0x84, 0x85, 0x86, 0x87,
    0x88, 0x89, 0x8A, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98, 0x99, 0x9A, 0xA2, 0xA3, 0xA4, 0xA5,
    0xA6, 0xA7, 0xA8, 0xA9, 0xAA, 0xB2, 0xB3, 0xB4, 0xB5, 0xB6, 0xB7, 0xB8, 0xB9, 0xBA, 0xC2, 0xC3,
    0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9, 0xDA,
    0xE2, 0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9, 0xEA, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6, 0xF7, 0xF8,
    0xF9, 0xFA,
]

_COS = [[math.cos((2 * x + 1) * u * math.pi / 16.0) for x in range(8)] for u in range(8)]
_SCALE = [[0.25 * (1.0 / math.sqrt(2.0) if u == 0 else 1.0) * (1.0 / math.sqrt(2.0) if v == 0 else 1.0) for u in range(8)] for v in range(8)]


def quant_table_for_quality(base: list[int], quality: int) -> list[int]:
    q = max(1, min(100, int(quality)))
    scale = 5000 // q if q < 50 else 200 - 2 * q
    return [max(1, min(255, (b * scale + 50) // 100)) for b in base]


def _huffman_codes(bits: list[int], vals: list[int]) -> dict[int, tuple[int, int]]:
    codes: dict[int, tuple[int, int]] = {}
    code = 0
    k = 0
    for length in range(1, 17):
        for _ in range(bits[length - 1]):
            codes[vals[k]] = (code, length)
            code += 1
            k += 1
        code <<= 1
    return codes


_DC_LUMA = _huffman_codes(DC_LUMA_BITS, DC_LUMA_VALS)
_DC_CHROMA = _huffman_codes(DC_CHROMA_BITS, DC_CHROMA_VALS)
_AC_LUMA = _huffman_codes(AC_LUMA_BITS, AC_LUMA_VALS)
_AC_CHROMA = _huffman_codes(AC_CHROMA_BITS, AC_CHROMA_VALS)


class _BitWriter:
    def __init__(self) -> None:
        self.out = bytearray()
        self.acc = 0
        self.nbits = 0

    def write(self, code: int, length: int) -> None:
        self.acc = (self.acc << length) | (code & ((1 << length) - 1))
        self.nbits += length
        while self.nbits >= 8:
            self.nbits -= 8
            byte = (self.acc >> self.nbits) & 0xFF
            self.out.append(byte)
            if byte == 0xFF:
                self.out.append(0)
        self.acc &= (1 << self.nbits) - 1 if self.nbits else 0

    def flush(self) -> bytes:
        if self.nbits:
            self.write(0x7F, 8 - self.nbits)
        return bytes(self.out)


def _magnitude_bits(value: int) -> tuple[int, int]:
    if value == 0:
        return 0, 0
    size = abs(value).bit_length()
    code = value if value > 0 else (value + (1 << size) - 1)
    return size, code


def _fdct_quant(block: list[float], quant: list[int]) -> list[int]:
    lo = min(block)
    if lo == max(block):
        dc = int(round(8.0 * lo / quant[0]))
        return [dc] + [0] * 63
    rows = [block[8 * y: 8 * y + 8] for y in range(8)]
    tmp = [[sum(cu[x] * row[x] for x in range(8)) for cu in _COS] for row in rows]
    out = [0] * 64
    for v in range(8):
        cv = _COS[v]
        for u in range(8):
            val = _SCALE[v][u] * sum(cv[y] * tmp[y][u] for y in range(8))
            out[v * 8 + u] = int(round(val / quant[v * 8 + u]))
    return out


def _encode_block(bw: _BitWriter, coeffs: list[int], prev_dc: int, dc_tab: dict, ac_tab: dict) -> int:
    dc = coeffs[0]
    size, code = _magnitude_bits(dc - prev_dc)
    hc, hl = dc_tab[size]
    bw.write(hc, hl)
    if size:
        bw.write(code, size)
    run = 0
    last_nonzero = 0
    for i in range(63, 0, -1):
        if coeffs[ZIGZAG[i]] != 0:
            last_nonzero = i
            break
    for i in range(1, last_nonzero + 1):
        c = coeffs[ZIGZAG[i]]
        if c == 0:
            run += 1
            continue
        while run >= 16:
            hc, hl = ac_tab[0xF0]
            bw.write(hc, hl)
            run -= 16
        size, code = _magnitude_bits(c)
        hc, hl = ac_tab[(run << 4) | size]
        bw.write(hc, hl)
        bw.write(code, size)
        run = 0
    if last_nonzero < 63:
        hc, hl = ac_tab[0x00]
        bw.write(hc, hl)
    return dc


def _dht_segment(table_class: int, table_id: int, bits: list[int], vals: list[int]) -> bytes:
    body = bytes([(table_class << 4) | table_id]) + bytes(bits) + bytes(vals)
    return b"\xFF\xC4" + struct.pack(">H", len(body) + 2) + body


def _dqt_segment(table_id: int, quant: list[int]) -> bytes:
    body = bytes([table_id]) + bytes(quant[ZIGZAG[i]] for i in range(64))
    return b"\xFF\xDB" + struct.pack(">H", len(body) + 2) + body


def encode_rgb_jpeg(width: int, height: int, rgb: bytes, quality: int = 92) -> bytes:
    if len(rgb) != width * height * 3:
        raise ValueError("rgb buffer must hold width*height*3 bytes")
    ql = quant_table_for_quality(STD_LUMA_QUANT, quality)
    qc = quant_table_for_quality(STD_CHROMA_QUANT, quality)
    planes = _rgb_to_ycbcr_planes(width, height, rgb)
    bw = _BitWriter()
    prev = [0, 0, 0]
    bw_pad = (width + 7) // 8
    bh_pad = (height + 7) // 8
    tabs = ((_DC_LUMA, _AC_LUMA, ql), (_DC_CHROMA, _AC_CHROMA, qc), (_DC_CHROMA, _AC_CHROMA, qc))
    for by in range(bh_pad):
        for bx in range(bw_pad):
            for ci in range(3):
                block = _sample_block(planes[ci], width, height, bx * 8, by * 8)
                dc_tab, ac_tab, quant = tabs[ci]
                coeffs = _fdct_quant(block, quant)
                prev[ci] = _encode_block(bw, coeffs, prev[ci], dc_tab, ac_tab)
    scan = bw.flush()
    out = bytearray(b"\xFF\xD8")
    out += b"\xFF\xE0" + struct.pack(">H", 16) + b"JFIF\x00" + bytes([1, 1, 0]) + struct.pack(">HH", 1, 1) + bytes([0, 0])
    out += _dqt_segment(0, ql)
    out += _dqt_segment(1, qc)
    sof = bytes([8]) + struct.pack(">HH", height, width) + bytes([3])
    sof += bytes([1, 0x11, 0]) + bytes([2, 0x11, 1]) + bytes([3, 0x11, 1])
    out += b"\xFF\xC0" + struct.pack(">H", len(sof) + 2) + sof
    out += _dht_segment(0, 0, DC_LUMA_BITS, DC_LUMA_VALS)
    out += _dht_segment(1, 0, AC_LUMA_BITS, AC_LUMA_VALS)
    out += _dht_segment(0, 1, DC_CHROMA_BITS, DC_CHROMA_VALS)
    out += _dht_segment(1, 1, AC_CHROMA_BITS, AC_CHROMA_VALS)
    sos = bytes([3, 1, 0x00, 2, 0x11, 3, 0x11, 0, 63, 0])
    out += b"\xFF\xDA" + struct.pack(">H", len(sos) + 2) + sos
    out += scan
    out += b"\xFF\xD9"
    return bytes(out)


def _rgb_to_ycbcr_planes(width: int, height: int, rgb: bytes) -> tuple[list[float], list[float], list[float]]:
    n = width * height
    y_pl = [0.0] * n
    cb_pl = [0.0] * n
    cr_pl = [0.0] * n
    for i in range(n):
        r = rgb[3 * i]
        g = rgb[3 * i + 1]
        b = rgb[3 * i + 2]
        y_pl[i] = 0.299 * r + 0.587 * g + 0.114 * b - 128.0
        cb_pl[i] = -0.168736 * r - 0.331264 * g + 0.5 * b
        cr_pl[i] = 0.5 * r - 0.418688 * g - 0.081312 * b
    return y_pl, cb_pl, cr_pl


def _sample_block(plane: list[float], width: int, height: int, x0: int, y0: int) -> list[float]:
    block = [0.0] * 64
    for y in range(8):
        sy = min(height - 1, y0 + y)
        row = sy * width
        for x in range(8):
            sx = min(width - 1, x0 + x)
            block[y * 8 + x] = plane[row + sx]
    return block


def jpeg_info(blob: bytes) -> dict:
    if blob[:2] != b"\xFF\xD8":
        raise ValueError("not a JPEG stream")
    i = 2
    quant0: list[int] | None = None
    sampling: list[tuple[int, int]] = []
    width = height = 0
    while i + 4 <= len(blob):
        if blob[i] != 0xFF:
            i += 1
            continue
        marker = blob[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if marker == 0xD9:
            break
        seg_len = struct.unpack_from(">H", blob, i + 2)[0]
        body = blob[i + 4: i + 2 + seg_len]
        if marker == 0xDB:
            j = 0
            while j < len(body):
                precision = body[j] >> 4
                table_id = body[j] & 0x0F
                j += 1
                count = 64 * (2 if precision else 1)
                raw = body[j: j + count]
                j += count
                if table_id == 0 and quant0 is None:
                    vals = list(struct.unpack(">64H", raw)) if precision else list(raw)
                    quant0 = [0] * 64
                    for k in range(64):
                        quant0[ZIGZAG[k]] = vals[k]
        elif marker in (0xC0, 0xC1, 0xC2):
            height, width = struct.unpack_from(">HH", body, 1)
            ncomp = body[5]
            for c in range(ncomp):
                hv = body[6 + 3 * c + 1]
                sampling.append((hv >> 4, hv & 0x0F))
        elif marker == 0xDA:
            break
        i += 2 + seg_len
    if sampling:
        hmax = max(h for h, _ in sampling)
        vmax = max(v for _, v in sampling)
        if hmax == 1 and vmax == 1:
            subsampling = "4:4:4"
        elif hmax == 2 and vmax == 1:
            subsampling = "4:2:2"
        elif hmax == 2 and vmax == 2:
            subsampling = "4:2:0"
        else:
            subsampling = "%dx%d" % (hmax, vmax)
    else:
        subsampling = "unknown"
    quality = 0
    if quant0:
        for q in range(100, 0, -1):
            if quant_table_for_quality(STD_LUMA_QUANT, q) == quant0:
                quality = q
                break
        if quality == 0:
            ratio = sum(quant0) * 100.0 / float(sum(STD_LUMA_QUANT))
            quality = int(round((200.0 - ratio) / 2.0)) if ratio <= 100.0 else int(round(5000.0 / ratio))
            quality = max(1, min(100, quality))
    return {"width": width, "height": height, "subsampling": subsampling, "quality": quality, "components": len(sampling)}
