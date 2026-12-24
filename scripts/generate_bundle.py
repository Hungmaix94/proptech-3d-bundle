#!/usr/bin/env python3
"""generate_bundle.py — Bộ sinh gói 3D chuẩn hóa v2 (2 GLB + behavior.json 1.1 + assets + .zip).

Hỗ trợ 100% stdlib Python:
  - Cao tầng: BLDG__<tòa>__SHELL có texture mặt dựng + NORMAL; FLOOR__<tòa>__<tầng> giữ vỏ mặt dựng ngoài,
    gờ viền và mặt trên trải UV mặt bằng tầng; UNIT__<mã> là tấm đa giác phẳng <= 0.15m (<= 12 tam giác)
    đặt sát trên y_top_slab để 0 lệch thị sai.
  - Thấp tầng: ZONE__<khu>__MASS gộp 1 mesh, UNIT__<lô> vỏ chọn <= 12 tam giác, lưới phân khu.
  - Tiện ích 3 lớp (DECOR__amenities) + cây multi-puff (DECOR__trees) gộp tối đa <= 50 lệnh vẽ.
  - Bối cảnh OSM (context.glb): lọc bỏ công trình rơi vào parcel_polygon_lnglat.
  - Xuất trọn bộ hợp đồng đầu ra chuẩn + <slug>-bundle.zip (ghi nguyên tử qua os.replace).
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import re
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import batch_draws  # noqa: E402
import lint_io  # noqa: E402
import material_recipes  # noqa: E402
import vertex_ao  # noqa: E402
import package_cms_zip  # noqa: E402
import validate_bundle as vb  # noqa: E402

QUADRANT = [(1, -1), (1, 1), (-1, 1), (-1, -1)]
LOT_W, LOT_D, LOT_H = 8.0, 12.0, 7.5
TOWER_W, TOWER_D = 30.0, 30.0
UNIT_W = 12.0


VIEWER_FILE = "viewer-3d.html"
VIEWER_SOURCE = os.path.normpath(os.path.join(HERE, "..", "assets", VIEWER_FILE))


def _atomic_write_bytes(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def _atomic_write_json(path: str, obj: object) -> None:
    payload = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _atomic_write_bytes(path, payload)


def safe_node_id(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "-", str(raw).strip())


def xz_to_lnglat(x: float, z: float, origin: dict) -> list[float]:
    lat0 = float(origin["lat"])
    lng0 = float(origin["lng"])
    lng = lng0 + x / (111320.0 * max(0.1, math.cos(math.radians(lat0))))
    lat = lat0 - z / 110574.0
    return [round(lng, 7), round(lat, 7)]


def calc_pose_angles(position_m: list[float], target_m: list[float]) -> tuple[float, float]:
    dx = float(target_m[0]) - float(position_m[0])
    dy = float(target_m[1]) - float(position_m[1])
    dz = float(target_m[2]) - float(position_m[2])
    h = math.hypot(dx, dz)
    pitch = round(math.degrees(math.atan2(h, -dy)), 2)
    bearing = round(math.degrees(math.atan2(dx, -dz)) % 360.0, 2)
    return pitch, bearing


def _make_camera_pose(pos: list[float], tgt: list[float], fov_deg: float = 45.0, duration_ms: int = 1200) -> dict:
    pitch, bearing = calc_pose_angles(pos, tgt)
    return {
        "position_m": [round(float(v), 3) for v in pos],
        "target_m": [round(float(v), 3) for v in tgt],
        "fov_deg": fov_deg,
        "pitch_deg": pitch,
        "bearing_deg": bearing,
        "duration_ms": duration_ms,
    }


def _png_chunk(tag: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)


def _rgb(style: dict | None, key: str, default: tuple[int, int, int]) -> tuple[int, int, int]:
    val = (style or {}).get(key)
    if isinstance(val, (list, tuple)) and len(val) == 3:
        return (max(0, min(255, int(val[0]))), max(0, min(255, int(val[1]))), max(0, min(255, int(val[2]))))
    return default


def make_clean_png(width: int, height: int, pattern: str = "ground", arch_style: dict | None = None, facade_bays: int = 8, facade_floors: int = 8) -> bytes:
    """Sinh PNG 8-bit RGB sắc nét, sạch viền (< 2% điểm trắng ở viền 8px) bằng stdlib."""
    raw = bytearray()
    if pattern == "arch_atlas":
        st = arch_style if isinstance(arch_style, dict) else {}
        c_wall = _rgb(st, "wall_rgb", (224, 214, 196))
        c_trim = _rgb(st, "trim_rgb", (192, 182, 164))
        c_arcade = _rgb(st, "ground_floor_rgb", (128, 46, 44))
        c_frame = _rgb(st, "frame_rgb", (46, 50, 58))
        c_store = _rgb(st, "storefront_rgb", (182, 152, 104))
        c_win_a = _rgb(st, "window_rgb", (58, 90, 122))
        c_win_b = (min(255, c_win_a[0] + 16), min(255, c_win_a[1] + 18), min(255, c_win_a[2] + 20))
        c_mullion = _rgb(st, "mullion_rgb", (208, 200, 186))
        c_roof_a = _rgb(st, "roof_rgb", (64, 72, 86))
        c_roof_b = (max(0, c_roof_a[0] - 18), max(0, c_roof_a[1] - 18), max(0, c_roof_a[2] - 20))
        c_cap_a = _rgb(st, "roof_cap_rgb", (218, 210, 194))
        c_cap_b = (max(0, c_cap_a[0] - 20), max(0, c_cap_a[1] - 20), max(0, c_cap_a[2] - 20))
        has_dormers = bool(st.get("mansard_dormers", False))
        shop_floors = max(2, min(5, int(st.get("upper_floors", 3))))
        hw, hh = max(1, width // 2), max(1, height // 2)
        for y in range(height):
            raw.append(0)
            in_top = y < hh
            ly = y if in_top else (y - hh)
            fy = ly / float(max(1, hh))
            edge_y = y < 8 or y >= height - 8 or abs(y - hh) < 3
            for x in range(width):
                in_left = x < hw
                lx = x if in_left else (x - hw)
                fx = lx / float(max(1, hw))
                if edge_y or x < 8 or x >= width - 8 or abs(x - hw) < 3:
                    raw.extend((92, 96, 102))
                elif in_top and in_left:
                    if fy > 0.74:
                        if fy < 0.79:
                            rgb = c_arcade
                        elif (lx % max(8, hw // 3)) < 6 or fy > 0.96:
                            rgb = c_arcade if st.get("ground_floor_rgb") else c_frame
                        else:
                            rgb = c_store if (lx % 17 < 12) else c_win_a
                    else:
                        fl_pos = (fy / 0.74 * float(shop_floors)) % 1.0
                        bay_pos = (fx * 3.0) % 1.0
                        if fl_pos < 0.11:
                            rgb = c_trim
                        elif (0.82 <= fl_pos <= 0.89 if has_dormers else (0.76 <= fl_pos <= 0.88)) and 0.14 <= bay_pos <= 0.86:
                            rgb = c_trim if has_dormers else (c_frame if (lx % 4 < 2) else c_trim)
                        elif 0.18 <= fl_pos < 0.86 and 0.18 <= bay_pos <= 0.82:
                            if abs(bay_pos - 0.5) < 0.038 or abs(fl_pos - 0.50) < 0.032:
                                rgb = c_mullion
                            else:
                                rgb = c_win_a if fl_pos < 0.52 else c_win_b
                        else:
                            rgb = c_wall
                    raw.extend(rgb)
                elif in_top and not in_left:
                    if fy > 0.78:
                        rgb = c_arcade if st.get("ground_floor_rgb") else ((156, 150, 142) if ((lx + ly) % 14 != 0) else (132, 126, 118))
                    else:
                        fl_pos = (fy / 0.78 * 3.0) % 1.0
                        bay_pos = (fx * 2.0) % 1.0
                        if fl_pos < 0.09:
                            rgb = c_trim
                        elif 0.16 <= fl_pos <= 0.84 and 0.10 <= bay_pos <= 0.64:
                            rgb = c_win_b if fl_pos > 0.70 else c_win_a
                        elif 0.16 <= fl_pos <= 0.84 and 0.68 <= bay_pos <= 0.90:
                            rgb = (138, 94, 62) if (lx % 5 != 0) else (104, 68, 44)
                        else:
                            rgb = c_wall
                    raw.extend(rgb)
                elif not in_top and in_left:
                    course = (ly % 10 == 0) or ((lx + (ly // 10) * 7) % 14 == 0)
                    if fy < 0.5:
                        if has_dormers:
                            dfy = fy / 0.5
                            dbay = (fx * 3.0) % 1.0
                            in_dormer_frame = 0.24 <= dfy <= 0.84 and 0.22 <= dbay <= 0.78
                            in_dormer_glass = 0.34 <= dfy <= 0.76 and 0.32 <= dbay <= 0.68
                            if in_dormer_glass:
                                rgb = c_win_b if dfy > 0.55 else c_win_a
                            elif in_dormer_frame:
                                rgb = c_wall
                            else:
                                rgb = c_roof_b if course else c_roof_a
                        else:
                            rgb = c_roof_b if course else c_roof_a
                    else:
                        rgb = (122, 58, 40) if course else (162, 82, 58)
                    raw.extend(rgb)
                else:
                    if fy < 0.5:
                        rgb = c_cap_a if (ly % 16 != 0) else c_cap_b
                    elif fy < 0.68:
                        # Clean Parisian wrought-iron balustrade strip (fine vertical pickets + dark top/bottom rails)
                        rfy = (fy - 0.5) / 0.18
                        if rfy < 0.16 or rfy > 0.84:
                            rgb = (30, 36, 44)
                        elif (lx % 5) == 0:
                            rgb = (32, 38, 46)
                        elif (lx % 5) == 1:
                            rgb = (54, 62, 74)
                        else:
                            rgb = (182, 188, 196)
                    elif fy < 0.84:
                        # Clean architectural slate-blue dormer glass with slim central mullion
                        gfy = (fy - 0.68) / 0.16
                        if gfy < 0.08 or gfy > 0.92 or fx < 0.08 or fx > 0.92:
                            rgb = c_frame
                        elif abs(fx - 0.5) < 0.04 or abs(gfy - 0.52) < 0.04:
                            rgb = c_mullion
                        else:
                            rgb = c_win_b if gfy > 0.54 else c_win_a
                    else:
                        rgb = (148, 104, 68) if (ly % 7 != 0) else (118, 80, 50)
                    raw.extend(rgb)
    elif pattern == "facade":
        st = arch_style if isinstance(arch_style, dict) else {}
        f_wall = _rgb(st, "wall_rgb", (214, 206, 192))
        f_trim = _rgb(st, "trim_rgb", (232, 226, 214))
        f_band = _rgb(st, "ground_floor_rgb", (198, 186, 166))
        f_frame = _rgb(st, "frame_rgb", (82, 70, 58))
        f_mullion = _rgb(st, "mullion_rgb", (218, 212, 200))
        f_win_a = _rgb(st, "window_rgb", (66, 110, 148))
        f_win_b = (min(255, f_win_a[0] + 22), min(255, f_win_a[1] + 26), min(255, f_win_a[2] + 28))
        f_win_hi = (min(255, f_win_a[0] + 58), min(255, f_win_a[1] + 62), min(255, f_win_a[2] + 60))
        f_course = (max(0, f_wall[0] - 7), max(0, f_wall[1] - 7), max(0, f_wall[2] - 7))
        f_slab = (max(0, f_trim[0] - 70), max(0, f_trim[1] - 66), max(0, f_trim[2] - 60))
        bays = max(1, facade_bays)
        floors = max(1, facade_floors)
        bay_w = max(16, width // bays)
        fl_h = max(16, height // floors)
        line = max(2, round(min(bay_w, fl_h) * 0.016))
        frame_px = max(2, round(fl_h * 0.024))
        mullion_px = max(2, round(bay_w * 0.018))
        sill_px = max(2, round(fl_h * 0.03))
        win_x0, win_x1 = int(bay_w * 0.16), int(bay_w * 0.84)
        win_y0, win_y1 = int(fl_h * 0.36), int(fl_h * 0.80)
        transom_y = int(fl_h * 0.56)
        for y in range(height):
            raw.append(0)
            edge_y = y < 8 or y >= height - 8
            ly = y % fl_h
            ry = ly / float(fl_h)
            for x in range(width):
                if edge_y or x < 8 or x >= width - 8:
                    raw.extend(f_trim)
                    continue
                lx = x % bay_w
                if ry < 0.06:
                    rgb = f_trim
                elif ry < 0.08:
                    rgb = f_slab
                elif ry < 0.30:
                    grain = ((lx * 7 + ly * 13) % 5) - 2
                    rgb = f_course if (ly % 10 == 0 or (lx + (ly // 10) * 13) % 26 == 0) else (max(0, min(255, f_wall[0] + grain)), max(0, min(255, f_wall[1] + grain)), max(0, min(255, f_wall[2] + grain)))
                elif ly < win_y0:
                    rgb = f_band if ly >= win_y0 - sill_px else f_trim
                elif ly < win_y1:
                    if lx < win_x0 or lx >= win_x1:
                        rgb = f_wall if (lx % 9 != 0) else f_course
                    elif lx < win_x0 + frame_px or lx >= win_x1 - frame_px or ly < win_y0 + frame_px or ly >= win_y1 - frame_px:
                        rgb = (min(255, f_frame[0] + 18), min(255, f_frame[1] + 16), min(255, f_frame[2] + 14)) if ly < win_y0 + frame_px else f_frame
                    elif abs(lx - (win_x0 + win_x1) // 2) < mullion_px or abs(ly - transom_y) < max(1, mullion_px // 2 + 1):
                        rgb = f_mullion
                    else:
                        gy = (ly - win_y0) / float(max(1, win_y1 - win_y0))
                        gx = (lx - win_x0) / float(max(1, win_x1 - win_x0))
                        reflect = max(0.0, 1.0 - abs(gx - 0.62 + gy * 0.35) * 3.2)
                        tone = min(1.0, gy * 0.9 + reflect * 0.35)
                        base_glass = tuple(int(round(f_win_a[k] + (f_win_b[k] - f_win_a[k]) * tone)) for k in range(3))
                        if gy < 0.16 and gx > 0.08 + gy * 2.0:
                            rgb = tuple(int(round(base_glass[k] + (f_win_hi[k] - base_glass[k]) * (1.0 - gy / 0.16))) for k in range(3))
                        elif (gy * 8.0) % 1.0 < 0.05:
                            rgb = (max(0, base_glass[0] - 12), max(0, base_glass[1] - 12), max(0, base_glass[2] - 10))
                        else:
                            rgb = base_glass
                elif ly < win_y1 + sill_px:
                    rgb = f_band
                else:
                    rgb = f_wall if ((lx + ly) % 17 != 0) else f_course
                raw.extend(rgb)
    elif pattern == "ground":
        for y in range(height):
            raw.append(0)
            border_y = y < 10 or y >= height - 10
            path_y = (y % max(24, height // 6)) < 3
            for x in range(width):
                if border_y or x < 10 or x >= width - 10:
                    rgb = (86, 116, 74)
                elif path_y or (x % max(24, width // 6)) < 3:
                    rgb = (148, 152, 144)
                elif ((x // 12 + y // 12) % 2) == 0:
                    rgb = (112, 146, 94)
                else:
                    rgb = (122, 156, 102)
                raw.extend(rgb)
    else:
        for y in range(height):
            raw.append(0)
            for x in range(width):
                if pattern == "layout":
                    border = x < 6 or x >= width - 6 or y < 6 or y >= height - 6
                    grid = (x % 24 == 0) or (y % 24 == 0)
                    rgb = (74, 88, 102) if border else ((176, 188, 198) if grid else (216, 222, 226))
                else:
                    border = x < 6 or x >= width - 6 or y < 6 or y >= height - 6
                    rgb = (68, 116, 94) if border else ((104, 168, 146) if (x + y) % 18 < 9 else (86, 148, 128))
                raw.extend(rgb)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + _png_chunk(b"IEND", b"")
    )


def _triangulate_polygon_2d(pts: list[tuple[float, float]]) -> list[tuple[int, int, int]]:
    """Ear-clipping triangulation cho đa giác 2D đơn giản (lồi hoặc lõm chữ L, <= 14 đỉnh)."""
    n = len(pts)
    if n < 3:
        return []
    if n == 3:
        return [(0, 1, 2)]

    def signed_area(poly: list[tuple[float, float]]) -> float:
        a = 0.0
        for i in range(len(poly)):
            x1, y1 = poly[i]
            x2, y2 = poly[(i + 1) % len(poly)]
            a += x1 * y2 - x2 * y1
        return 0.5 * a

    idxs = list(range(n))
    if signed_area(pts) < 0:
        idxs.reverse()

    def cross(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    def in_tri(p, a, b, c):
        c1 = cross(a, b, p)
        c2 = cross(b, c, p)
        c3 = cross(c, a, p)
        return (c1 >= -1e-9 and c2 >= -1e-9 and c3 >= -1e-9) or (c1 <= 1e-9 and c2 <= 1e-9 and c3 <= 1e-9)

    tris: list[tuple[int, int, int]] = []
    guard = 0
    while len(idxs) > 3 and guard < n * n:
        guard += 1
        ear_found = False
        m = len(idxs)
        for i in range(m):
            ia, ib, ic = idxs[(i - 1) % m], idxs[i], idxs[(i + 1) % m]
            a, b, c = pts[ia], pts[ib], pts[ic]
            if cross(a, b, c) <= 1e-9:
                continue
            if any(in_tri(pts[k], a, b, c) for k in idxs if k not in (ia, ib, ic)):
                continue
            tris.append((ia, ib, ic))
            del idxs[i]
            ear_found = True
            break
        if not ear_found:
            break
    if len(idxs) == 3:
        tris.append((idxs[0], idxs[1], idxs[2]))
    if not tris:
        for i in range(1, n - 1):
            tris.append((0, i, i + 1))
    return tris


def _signed_area_xz(poly: list[tuple[float, float]]) -> float:
    s = 0.0
    for i in range(len(poly)):
        x1, z1 = poly[i]
        x2, z2 = poly[(i + 1) % len(poly)]
        s += x1 * z2 - x2 * z1
    return 0.5 * s


def _ensure_ccw_xz(poly: list[tuple[float, float]]) -> list[tuple[float, float]]:
    pts = [(float(p[0]), float(p[1])) for p in poly]
    if len(pts) > 3 and abs(pts[0][0] - pts[-1][0]) < 1e-6 and abs(pts[0][1] - pts[-1][1]) < 1e-6:
        pts = pts[:-1]
    if len(pts) >= 3 and _signed_area_xz(pts) < 0:
        pts = list(reversed(pts))
    return pts


def _offset_polygon_outward(poly: list[tuple[float, float]], offset_m: float) -> list[tuple[float, float]]:
    pts = _ensure_ccw_xz(poly)
    n = len(pts)
    if n < 3 or abs(offset_m) < 1e-6:
        return pts
    cx = sum(p[0] for p in pts) / n
    cz = sum(p[1] for p in pts) / n
    out: list[tuple[float, float]] = []
    for x, z in pts:
        dx, dz = x - cx, z - cz
        dist = math.hypot(dx, dz)
        if dist < 1e-6:
            out.append((x, z))
        else:
            out.append((round(x + dx / dist * offset_m, 4), round(z + dz / dist * offset_m, 4)))
    return out


def _boxes_aabb(boxes: list[tuple]) -> list[list[float]] | None:
    if not boxes:
        return None
    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
    for b in boxes:
        cx, cy, cz, sx, sy, sz = float(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4]), float(b[5])
        yaw_deg = float(b[6]) if len(b) >= 7 else 0.0
        if abs(yaw_deg) > 1e-6:
            rad = math.radians(yaw_deg)
            c, s = abs(math.cos(rad)), abs(math.sin(rad))
            hx = (sx * c + sz * s) / 2.0
            hz = (sx * s + sz * c) / 2.0
        else:
            hx, hz = sx / 2.0, sz / 2.0
        hy = sy / 2.0
        min_x = min(min_x, cx - hx)
        max_x = max(max_x, cx + hx)
        min_y = min(min_y, cy - hy)
        max_y = max(max_y, cy + hy)
        min_z = min(min_z, cz - hz)
        max_z = max(max_z, cz + hz)
    return [
        [round(min_x, 3), round(min_y, 3), round(min_z, 3)],
        [round(max_x, 3), round(max_y, 3), round(max_z, 3)],
    ]


def _rot_xz(lx: float, lz: float, yaw_deg: float) -> tuple[float, float]:
    if abs(yaw_deg) <= 1e-6:
        return lx, lz
    rad = math.radians(yaw_deg)
    c, s = math.cos(rad), math.sin(rad)
    return lx * c - lz * s, lx * s + lz * c


def _road_segment_to_box(x0: float, z0: float, x1: float, z1: float, width_m: float, y: float = 0.02, h: float = 0.04) -> tuple[float, float, float, float, float, float, float]:
    dx, dz = float(x1) - float(x0), float(z1) - float(z0)
    seg_len = math.hypot(dx, dz)
    yaw_deg = math.degrees(math.atan2(dz, dx)) if seg_len > 1e-6 else 0.0
    return ((x0 + x1) / 2.0, y, (z0 + z1) / 2.0, max(0.5, seg_len), h, float(width_m), yaw_deg)


DEFAULT_AO_STRENGTH = 0.8
DERIVED_MAP_DOWNSAMPLE = 2
ATLAS_REGION_RECIPES: list[tuple] = []


def _opaque_image_blob(blob: bytes) -> tuple[bytes, str]:
    if blob[:8] != b"\x89PNG\r\n\x1a\n":
        return blob, "image/jpeg"
    decoded = vb.png_decode_rgb(blob)
    if decoded is None:
        return blob, "image/png"
    w, h, ch, data = decoded
    if ch == 4 and any(data[i] != 255 for i in range(3, len(data), 4)):
        return blob, "image/png"
    return material_recipes.encode_texture(w, h, bytes(data), ch)


def _load_floor_plan_blob(path: str, max_dim: int = 1024) -> tuple[bytes, str]:
    with open(path, "rb") as fh:
        blob = fh.read()
    if blob[:2] == b"\xff\xd8":
        dec = vb.jpeg_decode_rgb(blob)
        if dec is not None and max(dec[0], dec[1]) <= max_dim:
            return blob, "image/jpeg"
    try:
        from PIL import Image
        import io
        im = Image.open(io.BytesIO(blob)).convert("RGB")
        w, h = im.size
        if max(w, h) > max_dim:
            scale = max_dim / float(max(w, h))
            w = max(64, int(round(w * scale)))
            h = max(64, int(round(h * scale)))
            im = im.resize((w, h), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=84, subsampling=0, optimize=True)
        out_jpg = buf.getvalue()
        if vb.jpeg_decode_rgb(out_jpg) is not None:
            return out_jpg, "image/jpeg"
        return material_recipes.encode_texture(w, h, im.tobytes(), 3)
    except Exception:
        return _opaque_image_blob(blob)


def _make_floor_plan_uv_fn(fp_uv_cfg: dict | None):
    if not isinstance(fp_uv_cfg, dict):
        return None
    if isinstance(fp_uv_cfg.get("bounds_xz_m"), list) and len(fp_uv_cfg["bounds_xz_m"]) == 4:
        bx0, bz0, bx1, bz1 = [float(v) for v in fp_uv_cfg["bounds_xz_m"]]
        bw, bd = max(1e-6, bx1 - bx0), max(1e-6, bz1 - bz0)
        return lambda x, z: (max(0.0, min(1.0, (x - bx0) / bw)), max(0.0, min(1.0, (z - bz0) / bd)))
    origin = fp_uv_cfg.get("origin_xz_m")
    half_ext = fp_uv_cfg.get("half_extent_m")
    if isinstance(origin, list) and len(origin) >= 2 and half_ext:
        ox, oz = float(origin[0]), float(origin[1])
        r = max(1e-6, float(half_ext))
        rad = math.radians(float(fp_uv_cfg.get("rotate_deg", 0.0)))
        ca, sa = math.cos(rad), math.sin(rad)

        def _uv(x: float, z: float) -> tuple[float, float]:
            e = x - ox
            n = -(z - oz)
            xr = e * ca + n * sa
            yr = e * sa - n * ca
            return (max(0.0, min(1.0, 0.5 + xr / (2.0 * r))), max(0.0, min(1.0, 0.5 + yr / (2.0 * r))))

        return _uv
    return None


def _make_ghost_glass_png(size: int = 256) -> bytes:
    pixels = bytearray()
    fl_step = max(8, size // 8)
    col_step = max(8, size // 6)
    for y in range(size):
        ly = y % fl_step
        for x in range(size):
            lx = x % col_step
            if ly < 3:
                pixels += bytes((238, 243, 249, 178))
            elif lx < 2:
                pixels += bytes((194, 210, 226, 148))
            else:
                gy = ly / float(fl_step)
                r = int(round(202 + 20 * (1.0 - gy)))
                g = int(round(216 + 18 * (1.0 - gy)))
                b = int(round(230 + 14 * (1.0 - gy)))
                pixels += bytes((r, g, b, 118))
    return material_recipes.encode_png(size, size, bytes(pixels), 4)


def _image_blob_has_transparency(blob: bytes) -> bool:
    if blob[:8] != b"\x89PNG\r\n\x1a\n":
        return False
    decoded = vb.png_decode_rgb(blob)
    if decoded is None:
        return False
    _, _, ch, data = decoded
    return ch == 4 and any(data[i] < 128 for i in range(3, len(data), 4))


def _rgba_png(png_blob: bytes) -> bytes:
    w, h, ch, data = vb.png_decode_rgb(png_blob)
    if ch == 4:
        return png_blob
    rgba = bytearray()
    for i in range(0, len(data), 3):
        rgba += data[i: i + 3] + b"\xff"
    return material_recipes.encode_png(w, h, bytes(rgba), 4)


def _pbr_texture_set(gb: "RichGlbBuilder", base_png: bytes, regions: list[tuple] | None) -> tuple[int, int, int, int]:
    w, h, ch, data = vb.png_decode_rgb(base_png)
    rgb = bytes(data) if ch == 3 else bytes(data[i] for i in range(len(data)) if i % 4 != 3)
    ds = 4 if min(w, h) >= 1024 else (DERIVED_MAP_DOWNSAMPLE if min(w, h) >= 256 else 1)
    w2, h2, rgb2 = material_recipes.downsample_rgb(w, h, rgb, ds)
    mr, nm, em = material_recipes.derive_pbr_maps(w2, h2, rgb2, regions)
    t_base = gb.image(*material_recipes.encode_texture(w, h, rgb, 3))
    t_mr = gb.image(*material_recipes.encode_texture(w2, h2, mr, 3))
    t_nm = gb.image(*material_recipes.encode_texture(w2, h2, nm, 3))
    t_em = gb.image(*material_recipes.encode_texture(w2, h2, em, 3))
    return t_base, t_mr, t_nm, t_em


class RichGlbBuilder(vb.GlbBuilder):
    """Mở rộng GlbBuilder với NORMAL, TEXCOORD_0 và đa giác phẳng."""

    def material(
        self,
        rgba,
        metallic=0.0,
        roughness=0.8,
        texture: int | None = None,
        double_sided: bool = False,
        mr_texture: int | None = None,
        normal_texture: int | None = None,
        emissive_texture: int | None = None,
        emissive_factor: list[float] | None = None,
        alpha_mask: bool = False,
    ) -> int:
        pbr = {"baseColorFactor": list(rgba), "metallicFactor": metallic, "roughnessFactor": roughness}
        if texture is not None:
            pbr["baseColorTexture"] = {"index": texture}
        if mr_texture is not None:
            pbr["metallicRoughnessTexture"] = {"index": mr_texture}
        mat: dict = {"name": "mat_%d" % len(self.materials), "pbrMetallicRoughness": pbr}
        if normal_texture is not None:
            mat["normalTexture"] = {"index": normal_texture, "scale": 1.0}
        if emissive_texture is not None:
            mat["emissiveTexture"] = {"index": emissive_texture}
            mat["emissiveFactor"] = list(emissive_factor or [1.0, 1.0, 1.0])
        if alpha_mask:
            mat["alphaMode"] = "MASK"
            mat["alphaCutoff"] = 0.5
        elif len(rgba) >= 4 and rgba[3] < 0.999:
            mat["alphaMode"] = "BLEND"
        if double_sided:
            mat["doubleSided"] = True
        self.materials.append(mat)
        return len(self.materials) - 1

    def _prim_from_data(self, pos: list, nrm: list, uvs: list, idx: list, material: int, colors: list | None = None) -> dict:
        pos_blob = b"".join(struct.pack("<fff", *p) for p in pos)
        nrm_blob = b"".join(struct.pack("<fff", *n) for n in nrm)
        uv_blob = b"".join(struct.pack("<ff", *u) for u in uvs)
        use32 = len(pos) > 65535
        idx_blob = b"".join(struct.pack("<I" if use32 else "<H", i) for i in idx)
        xs, ys, zs = zip(*pos)
        pos_bv = self._buffer_view(pos_blob, 34962)
        nrm_bv = self._buffer_view(nrm_blob, 34962)
        uv_bv = self._buffer_view(uv_blob, 34962)
        idx_bv = self._buffer_view(idx_blob, 34963)
        self.accessors.append({
            "bufferView": pos_bv, "componentType": 5126, "count": len(pos), "type": "VEC3",
            "min": [min(xs), min(ys), min(zs)], "max": [max(xs), max(ys), max(zs)],
        })
        pa = len(self.accessors) - 1
        self.accessors.append({"bufferView": nrm_bv, "componentType": 5126, "count": len(nrm), "type": "VEC3"})
        na = len(self.accessors) - 1
        self.accessors.append({"bufferView": uv_bv, "componentType": 5126, "count": len(uvs), "type": "VEC2"})
        ua = len(self.accessors) - 1
        self.accessors.append({"bufferView": idx_bv, "componentType": 5125 if use32 else 5123, "count": len(idx), "type": "SCALAR"})
        ia = len(self.accessors) - 1
        attrs = {"POSITION": pa, "NORMAL": na, "TEXCOORD_0": ua}
        if self.materials[material].get("normalTexture") is not None:
            tangents = material_recipes.compute_tangents(pos, nrm, uvs, idx)
            tan_bv = self._buffer_view(b"".join(struct.pack("<ffff", *t) for t in tangents), 34962)
            self.accessors.append({"bufferView": tan_bv, "componentType": 5126, "count": len(tangents), "type": "VEC4"})
            attrs["TANGENT"] = len(self.accessors) - 1
        if colors:
            col_bv = self._buffer_view(b"".join(struct.pack("<BBBB", int(c[0]), int(c[1]), int(c[2]), 255) for c in colors), 34962)
            self.accessors.append({"bufferView": col_bv, "componentType": 5121, "count": len(colors), "type": "VEC4", "normalized": True})
            attrs["COLOR_0"] = len(self.accessors) - 1
        return {"attributes": attrs, "indices": ia, "material": material, "mode": 4}

    def _add_mesh_buffers(
        self,
        positions: list[tuple[float, float, float]],
        normals: list[tuple[float, float, float]],
        uvs: list[tuple[float, float]],
        indices: list[int],
        material: int,
    ) -> int:
        self.meshes.append({"name": "mesh_%d" % len(self.meshes), "primitives": [self._prim_from_data(positions, normals, uvs, indices, material)]})
        return len(self.meshes) - 1

    def boxes_to_mesh_data(
        self,
        boxes: list[tuple],
        uv_scale: tuple[float, float] = (1.0, 1.0),
        top_uv_bounds: tuple[float, float, float, float] | None = None,
    ) -> tuple[list, list, list, list]:
        positions, normals, uvs, indices = [], [], [], []
        face_defs = [
            ((0, 0, 1), [(0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]),
            ((0, 0, -1), [(1, 0, 0), (0, 0, 0), (0, 1, 0), (1, 1, 0)]),
            ((1, 0, 0), [(1, 0, 1), (1, 0, 0), (1, 1, 0), (1, 1, 1)]),
            ((-1, 0, 0), [(0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0)]),
            ((0, 1, 0), [(0, 1, 1), (1, 1, 1), (1, 1, 0), (0, 1, 0)]),
            ((0, -1, 0), [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)]),
        ]
        for box in boxes:
            cx, cy, cz, sx, sy, sz = float(box[0]), float(box[1]), float(box[2]), float(box[3]), float(box[4]), float(box[5])
            yaw_deg = float(box[6]) if len(box) >= 7 else 0.0
            has_rot = abs(yaw_deg) > 1e-6
            c = math.cos(math.radians(yaw_deg)) if has_rot else 1.0
            s = math.sin(math.radians(yaw_deg)) if has_rot else 0.0
            hx, hy, hz = sx / 2.0, sy / 2.0, sz / 2.0
            for nrm, corners in face_defs:
                base = len(positions)
                rnrm = (nrm[0] * c - nrm[2] * s, float(nrm[1]), nrm[0] * s + nrm[2] * c) if has_rot else nrm
                for ix, iy, iz in corners:
                    lx = hx if ix else -hx
                    ly = hy if iy else -hy
                    lz = hz if iz else -hz
                    if has_rot:
                        px = cx + lx * c - lz * s
                        pz = cz + lx * s + lz * c
                    else:
                        px = cx + lx
                        pz = cz + lz
                    py = cy + ly
                    positions.append((px, py, pz))
                    normals.append(rnrm)
                    if nrm == (0, 1, 0) and top_uv_bounds is not None:
                        bx0, bz0, bw, bd = top_uv_bounds
                        uvs.append(((px - bx0) / max(1e-6, bw), (pz - bz0) / max(1e-6, bd)))
                    elif nrm[1] != 0:
                        uvs.append((ix * uv_scale[0], iz * uv_scale[1]))
                    elif nrm[0] != 0:
                        uvs.append((iz * uv_scale[0], iy * uv_scale[1]))
                    else:
                        uvs.append((ix * uv_scale[0], iy * uv_scale[1]))
                indices.extend([base, base + 1, base + 2, base, base + 2, base + 3])
        return positions, normals, uvs, indices

    def mansard_unit_shell_to_mesh_data(
        self,
        cx: float,
        cz: float,
        bw: float,
        bd: float,
        lh: float,
        roof_h: float,
        yaw_deg: float = 0.0,
        ridge_z_ratio: float = 0.72,
    ) -> tuple[list, list, list, list]:
        """Vỏ chọn UNIT__ ôm sát thân + mái vát Mansard (10 tam giác <= 12, không nhô hộp vuông)."""
        c = math.cos(math.radians(yaw_deg)) if abs(yaw_deg) > 1e-6 else 1.0
        s = math.sin(math.radians(yaw_deg)) if abs(yaw_deg) > 1e-6 else 0.0
        hx = bw * 0.5
        hz_eave = bd * 0.5 + 0.26
        hz_top = (bd * 0.5 + 0.22) * ridge_z_ratio + 0.06
        y_top = lh + roof_h + 0.08

        def wp(lx: float, ly: float, lz: float) -> tuple[float, float, float]:
            return (cx + lx * c - lz * s, ly, cz + lx * s + lz * c)

        positions: list[tuple[float, float, float]] = []
        normals: list[tuple[float, float, float]] = []
        uvs: list[tuple[float, float]] = []
        indices: list[int] = []

        def add_quad(p0, p1, p2, p3):
            ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
            vx, vy, vz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
            nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
            ln = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
            nrm = (nx / ln, ny / ln, nz / ln)
            base = len(positions)
            for pt, uv in zip((p0, p1, p2, p3), ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))):
                positions.append(pt)
                normals.append(nrm)
                uvs.append(uv)
            indices.extend([base, base + 1, base + 2, base, base + 2, base + 3])

        # 1. Front wall, 2. Front Mansard slope, 3. Top flat cap, 4. Back Mansard slope, 5. Back wall (10 tris)
        add_quad(wp(-hx, 0.0, hz_eave), wp(hx, 0.0, hz_eave), wp(hx, lh, hz_eave), wp(-hx, lh, hz_eave))
        add_quad(wp(-hx, lh, hz_eave), wp(hx, lh, hz_eave), wp(hx, y_top, hz_top), wp(-hx, y_top, hz_top))
        add_quad(wp(-hx, y_top, hz_top), wp(hx, y_top, hz_top), wp(hx, y_top, -hz_top), wp(-hx, y_top, -hz_top))
        add_quad(wp(hx, lh, -hz_eave), wp(-hx, lh, -hz_eave), wp(-hx, y_top, -hz_top), wp(hx, y_top, -hz_top))
        add_quad(wp(hx, 0.0, -hz_eave), wp(-hx, 0.0, -hz_eave), wp(-hx, lh, -hz_eave), wp(hx, lh, -hz_eave))
        return positions, normals, uvs, indices

    def node_boxes_uv(
        self,
        name: str,
        boxes: list[tuple[float, float, float, float, float, float]],
        material: int,
        visible: bool = True,
        parent: int | None = None,
        extras: dict | None = None,
        uv_scale: tuple[float, float] = (1.0, 1.0),
        top_uv_bounds: tuple[float, float, float, float] | None = None,
    ) -> int:
        pos, nrm, uvs, idx = self.boxes_to_mesh_data(boxes, uv_scale=uv_scale, top_uv_bounds=top_uv_bounds)
        mesh_idx = self._add_mesh_buffers(pos, nrm, uvs, idx, material)
        return self._attach_node(name, mesh_idx, visible=visible, parent=parent, extras=extras)

    def node_multi_prim(
        self,
        name: str,
        parts: list[tuple[list[tuple[float, float, float, float, float, float]], int, tuple[float, float], tuple[float, float, float, float] | None]],
        visible: bool = True,
        parent: int | None = None,
        extras: dict | None = None,
    ) -> int:
        prims = []
        for boxes, mat, uv_scale, top_uv in parts:
            if not boxes:
                continue
            pos, nrm, uvs, idx = self.boxes_to_mesh_data(boxes, uv_scale=uv_scale, top_uv_bounds=top_uv)
            prims.append(self._prim_from_data(pos, nrm, uvs, idx, mat))
        self.meshes.append({"name": "mesh_%d" % len(self.meshes), "primitives": prims})
        return self._attach_node(name, len(self.meshes) - 1, visible=visible, parent=parent, extras=extras)

    def polygon_prism_to_mesh_data(
        self,
        poly_xz: list[tuple[float, float]],
        y0: float,
        y1: float,
        uv_scale: tuple[float, float] = (1.0, 1.0),
        top_uv_bounds: tuple[float, float, float, float] | None = None,
        include_top: bool = True,
        include_bottom: bool = True,
        u_per_m: float | None = None,
        top_uv_fn=None,
        include_sides: bool = True,
    ) -> tuple[list, list, list, list]:
        pts = _ensure_ccw_xz(poly_xz)
        n = len(pts)
        positions, normals, uvs, indices = [], [], [], []
        if n < 3 or y1 <= y0:
            return positions, normals, uvs, indices
        xs = [p[0] for p in pts]
        zs = [p[1] for p in pts]
        bx0 = top_uv_bounds[0] if top_uv_bounds else min(xs)
        bz0 = top_uv_bounds[1] if top_uv_bounds else min(zs)
        bw = top_uv_bounds[2] if top_uv_bounds else max(1e-6, max(xs) - min(xs))
        bd = top_uv_bounds[3] if top_uv_bounds else max(1e-6, max(zs) - min(zs))
        perim = 0.0
        if include_sides:
            for i in range(n):
                x0, z0 = pts[i]
                x1, z1 = pts[(i + 1) % n]
                ex, ez = x1 - x0, z1 - z0
                elen = math.hypot(ex, ez)
                if elen < 1e-6:
                    continue
                # Outward normal for CCW polygon in (x, z)
                nx, nz = ez / elen, -ex / elen
                if u_per_m is not None:
                    u0 = perim * u_per_m
                    perim += elen
                    u1 = perim * u_per_m
                else:
                    u0 = perim / max(1.0, bw) * uv_scale[0]
                    perim += elen
                    u1 = perim / max(1.0, bw) * uv_scale[0]
                base = len(positions)
                positions.extend([(x0, y0, z0), (x1, y0, z1), (x1, y1, z1), (x0, y1, z0)])
                normals.extend([(nx, 0.0, nz)] * 4)
                uvs.extend([(u0, 0.0), (u1, 0.0), (u1, uv_scale[1]), (u0, uv_scale[1])])
                indices.extend([base, base + 2, base + 1, base, base + 3, base + 2])
        tris = _triangulate_polygon_2d(pts)
        if include_top and tris:
            base = len(positions)
            for x, z in pts:
                positions.append((x, y1, z))
                normals.append((0.0, 1.0, 0.0))
                uvs.append(top_uv_fn(x, z) if top_uv_fn is not None else ((x - bx0) / max(1e-6, bw), (z - bz0) / max(1e-6, bd)))
            for ia, ib, ic in tris:
                indices.extend([base + ia, base + ic, base + ib])
        if include_bottom and tris:
            base = len(positions)
            for x, z in pts:
                positions.append((x, y0, z))
                normals.append((0.0, -1.0, 0.0))
                uvs.append(top_uv_fn(x, z) if top_uv_fn is not None else ((x - bx0) / max(1e-6, bw), (z - bz0) / max(1e-6, bd)))
            for ia, ib, ic in tris:
                indices.extend([base + ia, base + ib, base + ic])
        return positions, normals, uvs, indices

    def ring_strip_to_mesh_data(
        self,
        outer_poly: list[tuple[float, float]],
        inner_poly: list[tuple[float, float]],
        y0: float,
        y1: float,
    ) -> tuple[list, list, list, list]:
        out_p = _ensure_ccw_xz(outer_poly)
        in_p = _ensure_ccw_xz(inner_poly)
        n = min(len(out_p), len(in_p))
        positions, normals, uvs, indices = [], [], [], []
        if n < 3 or y1 <= y0:
            return positions, normals, uvs, indices
        for i in range(n):
            j = (i + 1) % n
            ox0, oz0 = out_p[i]
            ox1, oz1 = out_p[j]
            ix0, iz0 = in_p[i]
            ix1, iz1 = in_p[j]
            elen = math.hypot(ox1 - ox0, oz1 - oz0)
            if elen < 1e-6:
                continue
            nx, nz = (oz1 - oz0) / elen, -(ox1 - ox0) / elen
            b = len(positions)
            positions.extend([(ox0, y0, oz0), (ox1, y0, oz1), (ox1, y1, oz1), (ox0, y1, oz0)])
            normals.extend([(nx, 0.0, nz)] * 4)
            uvs.extend([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)])
            indices.extend([b, b + 2, b + 1, b, b + 3, b + 2])
            b = len(positions)
            positions.extend([(ox0, y1, oz0), (ox1, y1, oz1), (ix1, y1, iz1), (ix0, y1, iz0)])
            normals.extend([(0.0, 1.0, 0.0)] * 4)
            uvs.extend([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)])
            indices.extend([b, b + 2, b + 1, b, b + 3, b + 2])
            b = len(positions)
            positions.extend([(ox0, y0, oz0), (ix0, y0, iz0), (ix1, y0, iz1), (ox1, y0, oz1)])
            normals.extend([(0.0, -1.0, 0.0)] * 4)
            uvs.extend([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)])
            indices.extend([b, b + 2, b + 1, b, b + 3, b + 2])
        return positions, normals, uvs, indices

    def quad_plate_to_mesh_data(
        self,
        corners_xz: list[tuple[float, float]],
        y0: float,
        y1: float,
    ) -> tuple[list, list, list, list]:
        """Tạo tấm nền 4 góc [TL(0,0), TR(1,0), BR(1,1), BL(0,1)] trải đúng ảnh mặt bằng thật không xoay lệch."""
        p0, p1, p2, p3 = [(float(p[0]), float(p[1])) for p in corners_xz[:4]]
        cross_y = (p1[0] - p0[0]) * (p2[1] - p0[1]) - (p1[1] - p0[1]) * (p2[0] - p0[0])
        top_uvs = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
        positions = [
            (p0[0], y1, p0[1]), (p1[0], y1, p1[1]), (p2[0], y1, p2[1]), (p3[0], y1, p3[1]),
            (p0[0], y0, p0[1]), (p1[0], y0, p1[1]), (p2[0], y0, p2[1]), (p3[0], y0, p3[1]),
        ]
        normals = [(0.0, 1.0, 0.0)] * 4 + [(0.0, -1.0, 0.0)] * 4
        uvs = top_uvs + top_uvs
        if cross_y >= 0:
            indices = [0, 2, 1, 0, 3, 2, 4, 5, 6, 4, 6, 7]
        else:
            indices = [0, 1, 2, 0, 2, 3, 4, 6, 5, 4, 7, 6]
        return positions, normals, uvs, indices

    def sphere_to_mesh_data(
        self,
        cx: float,
        cy: float,
        cz: float,
        rx: float,
        ry: float,
        rz: float,
        segs: int = 8,
        rings: int = 5,
        hemi: bool = False,
    ) -> tuple[list, list, list, list]:
        """Sinh hình cầu / ellipsoid hoặc bán cầu mượt (pháp tuyến trơn) bằng stdlib."""
        positions, normals, uvs, indices = [], [], [], []
        max_phi = (math.pi * 0.5) if hemi else math.pi
        for r in range(rings + 1):
            v = r / float(rings)
            phi = v * max_phi
            sp, cp = math.sin(phi), math.cos(phi)
            for s in range(segs + 1):
                u = s / float(segs)
                theta = u * math.tau
                st, ct = math.sin(theta), math.cos(theta)
                nx, ny, nz = sp * ct, cp, sp * st
                positions.append((cx + rx * nx, cy + ry * ny, cz + rz * nz))
                nl = math.hypot(nx / max(1e-5, rx), math.hypot(ny / max(1e-5, ry), nz / max(1e-5, rz))) or 1.0
                normals.append((nx / max(1e-5, rx) / nl, ny / max(1e-5, ry) / nl, nz / max(1e-5, rz) / nl))
                uvs.append((u, v))
        stride = segs + 1
        for r in range(rings):
            for s in range(segs):
                a = r * stride + s
                b = a + 1
                c = a + stride
                d = c + 1
                indices.extend([a, b, c, b, d, c])
        return positions, normals, uvs, indices

    def cylinder_to_mesh_data(
        self,
        cx: float,
        y0: float,
        y1: float,
        cz: float,
        r0: float,
        r1: float,
        segs: int = 10,
        cap_top: bool = True,
    ) -> tuple[list, list, list, list]:
        """Sinh trụ tròn/thuôn mượt (thân cây, hồ tròn, bệ đài phun nước)."""
        positions, normals, uvs, indices = [], [], [], []
        for s in range(segs + 1):
            u = s / float(segs)
            th = u * math.tau
            ct, st = math.cos(th), math.sin(th)
            positions.append((cx + r0 * ct, y0, cz + r0 * st))
            normals.append((ct, 0.0, st))
            uvs.append((u, 0.0))
            positions.append((cx + r1 * ct, y1, cz + r1 * st))
            normals.append((ct, 0.0, st))
            uvs.append((u, 1.0))
        for s in range(segs):
            a = s * 2
            indices.extend([a, a + 1, a + 2, a + 1, a + 3, a + 2])
        if cap_top and r1 > 1e-4:
            center_i = len(positions)
            positions.append((cx, y1, cz))
            normals.append((0.0, 1.0, 0.0))
            uvs.append((0.5, 0.5))
            ring_start = len(positions)
            for s in range(segs):
                th = (s / float(segs)) * math.tau
                positions.append((cx + r1 * math.cos(th), y1, cz + r1 * math.sin(th)))
                normals.append((0.0, 1.0, 0.0))
                uvs.append((0.5 + 0.5 * math.cos(th), 0.5 + 0.5 * math.sin(th)))
            for s in range(segs):
                indices.extend([center_i, ring_start + ((s + 1) % segs), ring_start + s])
        return positions, normals, uvs, indices

    def merge_mesh_data(self, chunks: list[tuple[list, list, list, list]]) -> tuple[list, list, list, list]:
        pos, nrm, uvs, idx = [], [], [], []
        for cp, cn, cu, ci in chunks:
            if not cp or not ci:
                continue
            off = len(pos)
            pos.extend(cp)
            nrm.extend(cn)
            uvs.extend(cu)
            idx.extend(i + off for i in ci)
        return pos, nrm, uvs, idx

    def boxes_uv_rect_to_mesh_data(
        self,
        boxes: list[tuple],
        uv_rect: tuple[float, float, float, float],
        top_uv_rect: tuple[float, float, float, float] | None = None,
    ) -> tuple[list, list, list, list]:
        u0, v0, u1, v1 = uv_rect
        tu0, tv0, tu1, tv1 = top_uv_rect or uv_rect
        positions, normals, uvs, indices = [], [], [], []
        face_defs = [
            ((0, 0, 1), [(0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]),
            ((0, 0, -1), [(1, 0, 0), (0, 0, 0), (0, 1, 0), (1, 1, 0)]),
            ((1, 0, 0), [(1, 0, 1), (1, 0, 0), (1, 1, 0), (1, 1, 1)]),
            ((-1, 0, 0), [(0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0)]),
            ((0, 1, 0), [(0, 1, 1), (1, 1, 1), (1, 1, 0), (0, 1, 0)]),
            ((0, -1, 0), [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)]),
        ]
        for box in boxes:
            cx, cy, cz, sx, sy, sz = float(box[0]), float(box[1]), float(box[2]), float(box[3]), float(box[4]), float(box[5])
            yaw_deg = float(box[6]) if len(box) >= 7 else 0.0
            has_rot = abs(yaw_deg) > 1e-6
            c = math.cos(math.radians(yaw_deg)) if has_rot else 1.0
            s = math.sin(math.radians(yaw_deg)) if has_rot else 0.0
            hx, hy, hz = sx / 2.0, sy / 2.0, sz / 2.0
            for nrm, corners in face_defs:
                base = len(positions)
                rnrm = (nrm[0] * c - nrm[2] * s, float(nrm[1]), nrm[0] * s + nrm[2] * c) if has_rot else nrm
                for ix, iy, iz in corners:
                    lx = hx if ix else -hx
                    ly = hy if iy else -hy
                    lz = hz if iz else -hz
                    px = (cx + lx * c - lz * s) if has_rot else (cx + lx)
                    pz = (cz + lx * s + lz * c) if has_rot else (cz + lz)
                    py = cy + ly
                    positions.append((px, py, pz))
                    normals.append(rnrm)
                    if nrm[1] != 0:
                        uvs.append((tu0 + ix * (tu1 - tu0), tv0 + iz * (tv1 - tv0)))
                    elif nrm[0] != 0:
                        uvs.append((u0 + iz * (u1 - u0), v1 - iy * (v1 - v0)))
                    else:
                        uvs.append((u0 + ix * (u1 - u0), v1 - iy * (v1 - v0)))
                indices.extend([base, base + 1, base + 2, base, base + 2, base + 3])
        return positions, normals, uvs, indices

    def pitched_roof_to_mesh_data(
        self,
        cx: float,
        y_eave: float,
        cz: float,
        sx: float,
        roof_h: float,
        sz: float,
        yaw_deg: float = 0.0,
        ridge_x_ratio: float = 0.85,
        ridge_z_ratio: float = 0.10,
        uv_rect: tuple[float, float, float, float] = (0.03, 0.53, 0.47, 0.73),
        cap_uv_rect: tuple[float, float, float, float] | None = None,
    ) -> tuple[list, list, list, list]:
        u0, v0, u1, v1 = uv_rect
        cu0, cv0, cu1, cv1 = cap_uv_rect or uv_rect
        c = math.cos(math.radians(yaw_deg)) if abs(yaw_deg) > 1e-6 else 1.0
        s = math.sin(math.radians(yaw_deg)) if abs(yaw_deg) > 1e-6 else 0.0
        hx0, hz0 = sx / 2.0, sz / 2.0
        hx1, hz1 = max(0.08, hx0 * ridge_x_ratio), max(0.08, hz0 * ridge_z_ratio)
        y1 = y_eave + roof_h

        def wp(lx: float, ly: float, lz: float) -> tuple[float, float, float]:
            return (cx + lx * c - lz * s, ly, cz + lx * s + lz * c)

        b0, b1, b2, b3 = wp(-hx0, y_eave, hz0), wp(hx0, y_eave, hz0), wp(hx0, y_eave, -hz0), wp(-hx0, y_eave, -hz0)
        t0, t1, t2, t3 = wp(-hx1, y1, hz1), wp(hx1, y1, hz1), wp(hx1, y1, -hz1), wp(-hx1, y1, -hz1)

        positions, normals, uvs, indices = [], [], [], []
        quads = [
            (b0, b1, t1, t0, (u0, v1), (u1, v1), (u1, v0), (u0, v0)),
            (b1, b2, t2, t1, (u0, v1), (u1, v1), (u1, v0), (u0, v0)),
            (b2, b3, t3, t2, (u0, v1), (u1, v1), (u1, v0), (u0, v0)),
            (b3, b0, t0, t3, (u0, v1), (u1, v1), (u1, v0), (u0, v0)),
            (t0, t1, t2, t3, (cu0, cv1), (cu1, cv1), (cu1, cv0), (cu0, cv0)),
            (b3, b2, b1, b0, (cu0, cv0), (cu1, cv0), (cu1, cv1), (cu0, cv1)),
        ]
        for p0, p1, p2, p3, q0, q1, q2, q3 in quads:
            ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
            vx, vy, vz = p3[0] - p0[0], p3[1] - p0[1], p3[2] - p0[2]
            nx = uy * vz - uz * vy
            ny = uz * vx - ux * vz
            nz = ux * vy - uy * vx
            nl = math.hypot(nx, math.hypot(ny, nz)) or 1.0
            nrm = (nx / nl, ny / nl, nz / nl)
            base = len(positions)
            positions.extend([p0, p1, p2, p3])
            normals.extend([nrm] * 4)
            uvs.extend([q0, q1, q2, q3])
            indices.extend([base, base + 1, base + 2, base, base + 2, base + 3])
        return positions, normals, uvs, indices

    def node_raw_multi_prim(
        self,
        name: str,
        parts: list[tuple[tuple[list, list, list, list], int]],
        visible: bool = True,
        parent: int | None = None,
        extras: dict | None = None,
    ) -> int:
        prims = []
        for part in parts:
            (pos, nrm, uvs, idx), mat = part[0], part[1]
            colors = part[2] if len(part) > 2 else None
            if not pos or not idx:
                continue
            prims.append(self._prim_from_data(pos, nrm, uvs, idx, mat, colors=colors))
        self.meshes.append({"name": "mesh_%d" % len(self.meshes), "primitives": prims})
        return self._attach_node(name, len(self.meshes) - 1, visible=visible, parent=parent, extras=extras)

    def merge_mesh_data_with_tints(self, chunks: list[tuple[tuple[list, list, list, list], tuple[int, int, int]]]) -> tuple[tuple[list, list, list, list], list]:
        kept = [c for c, _ in chunks if c[0] and c[3]]
        colors: list = []
        for (cp, _cn, _cu, ci), tint in chunks:
            if cp and ci:
                colors.extend([tint] * len(cp))
        return self.merge_mesh_data(kept), colors

    def node_flat_polygon(
        self,
        name: str,
        poly_xz: list[tuple[float, float]],
        y_top_slab: float,
        material: int,
        visible: bool = False,
        parent: int | None = None,
    ) -> int:
        """Tạo vỏ chọn UNIT__ cao tầng phẳng (<= 12 tam giác, cao <= 0.15m) khớp CAD."""
        pts = [(float(p[0]), float(p[1])) for p in poly_xz[:14]]
        if len(pts) == 4:
            xs = [p[0] for p in pts]
            zs = [p[1] for p in pts]
            # nếu hình chữ nhật trục thẳng hàng → hộp mỏng 0.08m (12 tam giác)
            if len({round(x, 3) for x in xs}) == 2 and len({round(z, 3) for z in zs}) == 2:
                cx, cz = (min(xs) + max(xs)) / 2.0, (min(zs) + max(zs)) / 2.0
                sx, sz = max(0.5, max(xs) - min(xs)), max(0.5, max(zs) - min(zs))
                return self.node_boxes_uv(name, [(cx, y_top_slab + 0.05, cz, sx, 0.08, sz)], material, visible=visible, parent=parent)

        tris = _triangulate_polygon_2d(pts)
        y_plate = round(y_top_slab + 0.04, 4)
        positions = [(x, y_plate, z) for x, z in pts]
        normals = [(0.0, 1.0, 0.0) for _ in pts]
        xs, zs = [p[0] for p in pts], [p[1] for p in pts]
        span_x = max(1e-5, max(xs) - min(xs))
        span_z = max(1e-5, max(zs) - min(zs))
        uvs = [((x - min(xs)) / span_x, (z - min(zs)) / span_z) for x, z in pts]
        indices = [i for tri in tris for i in tri]
        mesh_idx = self._add_mesh_buffers(positions, normals, uvs, indices, material)
        return self._attach_node(name, mesh_idx, visible=visible, parent=parent)

    def _attach_node(self, name: str, mesh_idx: int | None, visible: bool = True, parent: int | None = None, extras: dict | None = None) -> int:
        n: dict = {"name": name}
        if mesh_idx is not None:
            n["mesh"] = mesh_idx
        ex = dict(extras or {})
        if not visible:
            ex["visible"] = False
        if ex:
            n["extras"] = ex
        self.nodes.append(n)
        idx = len(self.nodes) - 1
        if parent is None:
            self.roots.append(idx)
        else:
            self.nodes[parent].setdefault("children", []).append(idx)
        return idx


UV_SHOP_WALL = (0.03, 0.03, 0.47, 0.47)
UV_TOWN_WALL = (0.53, 0.03, 0.97, 0.47)
UV_SLATE_ROOF = (0.03, 0.53, 0.47, 0.73)
UV_TERRA_ROOF = (0.03, 0.77, 0.47, 0.97)
UV_STONE_TRIM = (0.53, 0.53, 0.97, 0.73)
UV_WROUGHT_IRON = (0.53, 0.76, 0.97, 0.83)
UV_DARK_GLASS = (0.53, 0.85, 0.97, 0.91)
UV_TEAK_WOOD = (0.53, 0.93, 0.97, 0.98)
ATLAS_REGION_RECIPES.extend([
    UV_SHOP_WALL + ("stone_wall",), UV_TOWN_WALL + ("plaster_wall",), UV_SLATE_ROOF + ("slate_roof",), UV_TERRA_ROOF + ("terracotta_roof",),
    UV_STONE_TRIM + ("trim",), UV_WROUGHT_IRON + ("wrought_iron",), UV_DARK_GLASS + ("glass",), UV_TEAK_WOOD + ("teak_wood",),
])


def _build_detailed_house_mesh(
    gb: RichGlbBuilder,
    hx: float,
    hz: float,
    lw: float,
    ld: float,
    lh: float,
    yaw_deg: float,
    kind: str,
    contiguous: bool = False,
    corner: bool = False,
    slate_cap: bool = False,
) -> list[tuple[list, list, list, list]]:
    chunks: list[tuple[list, list, list, list]] = []
    k = (kind or "townhouse").lower()
    if k == "shophouse":
        bw = max(2.2, lw + 0.04) if contiguous else max(2.2, lw - 0.28)
        bd = max(4.0, ld - 0.35) if contiguous else max(4.0, ld - 1.5)
        chunks.append(gb.boxes_uv_rect_to_mesh_data([(hx, lh / 2.0, hz, bw, lh, bd, yaw_deg)], UV_SHOP_WALL, top_uv_rect=UV_STONE_TRIM))
        trim_w_pad = 0.02 if contiguous else 0.22
        trim_boxes = [
            (hx, 0.18, hz, bw + trim_w_pad, 0.36, bd + 0.36, yaw_deg),
            (hx, min(3.8, lh * 0.27), hz, bw + trim_w_pad, 0.34, bd + 0.68, yaw_deg),
            (hx, lh * (0.51 if contiguous else 0.54), hz, bw * (0.86 if contiguous else 0.76), 0.18 if contiguous else 0.24, bd + (0.76 if contiguous else 0.84), yaw_deg),
            (hx, lh * (0.755 if contiguous else 0.78), hz, bw * (0.86 if contiguous else 0.76), 0.18 if contiguous else 0.24, bd + (0.76 if contiguous else 0.84), yaw_deg),
            (hx, lh - 0.14, hz, bw + (0.04 if contiguous else 0.26), 0.38, bd + 0.52, yaw_deg),
        ]
        # 3D architectural pilasters, projecting French balconies, and sculpted Mansard dormers for contiguous Haussmann blocks
        if contiguous:
            # Corner pilasters on both facades separating bays
            for px_f in (-0.48, 0.48):
                ox, oz = _rot_xz(bw * px_f, 0.0, yaw_deg)
                trim_boxes.append((hx + ox, lh * 0.5, hz + oz, 0.34, lh, bd + 0.42, yaw_deg))
            # Sculpted 3D Mansard dormer frames protruding on both front & back roof slopes
            roof_h = 2.85 if corner else 2.45
            dormer_boxes = []
            dormer_glass = []
            balcony_rails = []
            d_offsets = (-0.24, 0.24) if bw >= 4.4 else (0.0,)
            for side_z in (-1.0, 1.0):
                z_face = side_z * (bd * 0.46)
                for dx_f in d_offsets:
                    ox, oz = _rot_xz(bw * dx_f, z_face, yaw_deg)
                    dormer_boxes.append((hx + ox, lh + 1.15, hz + oz, min(1.35, bw * 0.34), 1.65, 1.10, yaw_deg))
                    dormer_boxes.append((hx + ox, lh + 2.02, hz + oz, min(1.52, bw * 0.38), 0.22, 1.24, yaw_deg))
                    gx, gz = _rot_xz(bw * dx_f, z_face + side_z * 0.44, yaw_deg)
                    dormer_glass.append((hx + gx, lh + 1.10, hz + gz, min(0.86, bw * 0.22), 1.12, 0.32, yaw_deg))
                # Parisian wrought-iron French balconies on floors 3 & 4 (clean vertical picket balustrade + slim handrail)
                for fl_slab in (lh * 0.51, lh * 0.755):
                    rx, rz = _rot_xz(0.0, side_z * (bd * 0.5 + 0.34), yaw_deg)
                    balcony_rails.append((hx + rx, fl_slab + 0.44, hz + rz, bw * 0.80, 0.72, 0.06, yaw_deg))
                    balcony_rails.append((hx + rx, fl_slab + 0.82, hz + rz, bw * 0.82, 0.06, 0.10, yaw_deg))
            # Rooftop terrace parapet rim (offset cleanly above roof cap to avoid z-fighting)
            if not slate_cap:
                trim_boxes.append((hx, lh + roof_h + 0.16, hz, bw * 0.94, 0.24, bd * 0.70, yaw_deg))
            chunks.append(gb.boxes_uv_rect_to_mesh_data(trim_boxes + dormer_boxes, UV_STONE_TRIM))
            chunks.append(gb.boxes_uv_rect_to_mesh_data(dormer_glass, UV_DARK_GLASS))
            chunks.append(gb.boxes_uv_rect_to_mesh_data(balcony_rails, UV_WROUGHT_IRON))
            chunks.append(gb.pitched_roof_to_mesh_data(
                hx, lh, hz, bw + 0.04, roof_h, bd + 0.44, yaw_deg=yaw_deg,
                ridge_x_ratio=0.96, ridge_z_ratio=0.56 if slate_cap else 0.72,
                uv_rect=UV_SLATE_ROOF, cap_uv_rect=UV_SLATE_ROOF if slate_cap else UV_STONE_TRIM,
            ))
            if corner:
                chunks.append(gb.pitched_roof_to_mesh_data(
                    hx, lh + roof_h, hz, bw * 0.76, 1.35, bd * 0.62, yaw_deg=yaw_deg,
                    ridge_x_ratio=0.42, ridge_z_ratio=0.42,
                    uv_rect=UV_SLATE_ROOF, cap_uv_rect=UV_SLATE_ROOF if slate_cap else UV_STONE_TRIM,
                ))
        else:
            chunks.append(gb.boxes_uv_rect_to_mesh_data(trim_boxes, UV_STONE_TRIM))
            chunks.append(gb.pitched_roof_to_mesh_data(
                hx, lh, hz, bw + 0.34, 2.05, bd + 0.36, yaw_deg=yaw_deg,
                ridge_x_ratio=0.88, ridge_z_ratio=0.56 if slate_cap else 0.66,
                uv_rect=UV_SLATE_ROOF, cap_uv_rect=UV_SLATE_ROOF if slate_cap else UV_STONE_TRIM,
            ))
    elif k == "villa":
        bw = max(3.6, lw - 1.1)
        bd = max(5.0, ld - 2.0)
        off_main_x, off_main_z = _rot_xz(-bw * 0.12, -bd * 0.05, yaw_deg)
        off_wing_x, off_wing_z = _rot_xz(bw * 0.22, bd * 0.18, yaw_deg)
        chunks.append(gb.boxes_uv_rect_to_mesh_data([(hx, 0.18, hz, lw - 0.35, 0.36, ld - 0.45, yaw_deg)], UV_STONE_TRIM))
        chunks.append(gb.boxes_uv_rect_to_mesh_data([
            (hx + off_main_x, lh / 2.0, hz + off_main_z, bw * 0.74, lh, bd * 0.88, yaw_deg),
            (hx + off_wing_x, lh * 0.39, hz + off_wing_z, bw * 0.54, lh * 0.78, bd * 0.58, yaw_deg),
        ], UV_TOWN_WALL, top_uv_rect=UV_STONE_TRIM))
        chunks.append(gb.boxes_uv_rect_to_mesh_data([
            (hx, lh * 0.48, hz, bw * 0.88, 0.26, bd * 0.96, yaw_deg),
        ], UV_STONE_TRIM))
        chunks.append(gb.boxes_uv_rect_to_mesh_data([
            (hx + off_wing_x, lh * 0.78 + 0.14, hz + off_wing_z, bw * 0.50, 0.22, bd * 0.54, yaw_deg),
        ], UV_TEAK_WOOD))
        chunks.append(gb.pitched_roof_to_mesh_data(
            hx + off_main_x, lh, hz + off_main_z, bw * 0.74 + 0.75, 2.25, bd * 0.88 + 0.75,
            yaw_deg=yaw_deg, ridge_x_ratio=0.42, ridge_z_ratio=0.08, uv_rect=UV_SLATE_ROOF, cap_uv_rect=UV_STONE_TRIM,
        ))
    else:  # townhouse
        bw = max(2.2, lw - 0.38)
        bd = max(4.0, ld - 1.8)
        chunks.append(gb.boxes_uv_rect_to_mesh_data([(hx, lh / 2.0, hz, bw, lh, bd, yaw_deg)], UV_TOWN_WALL, top_uv_rect=UV_STONE_TRIM))
        chunks.append(gb.boxes_uv_rect_to_mesh_data([
            (hx, 0.15, hz, bw + 0.16, 0.30, bd + 0.6, yaw_deg),
            (hx, lh * 0.56, hz, bw * 0.82, lh * 0.44, bd + 0.75, yaw_deg),
            (hx, lh - 0.12, hz, bw + 0.20, 0.26, bd + 0.35, yaw_deg),
        ], UV_STONE_TRIM))
        chunks.append(gb.boxes_uv_rect_to_mesh_data([
            (hx, lh * 0.34, hz, bw * 0.74, 0.20, bd + 1.0, yaw_deg),
        ], UV_TEAK_WOOD))
        chunks.append(gb.pitched_roof_to_mesh_data(
            hx, lh, hz, bw + 0.28, 1.85, bd + 0.32, yaw_deg=yaw_deg,
            ridge_x_ratio=0.92, ridge_z_ratio=0.09, uv_rect=UV_TERRA_ROOF, cap_uv_rect=UV_STONE_TRIM,
        ))
    return chunks


HIGHRISE_FACADE_DEFAULTS = {
    "ribbon_every_floors": 4,
    "balcony_glass": True,
    "piers": 4,
    "crown_floors": 1,
    "mast_m": 0.0,
    "ledge_out_m": 0.36,
    "ribbon_out_m": 0.54,
    "penthouse_inset_m": 2.5,
    "bay_w_m": 3.9,
    "tile_bays": 4,
    "tile_floors": 4,
}

ROOFTOP_DEFAULTS = {"garden": True, "pergola": True, "solar": False, "trees": 4, "water": False}


def _poly_centroid_xz(poly: list[tuple[float, float]]) -> tuple[float, float]:
    return sum(p[0] for p in poly) / float(len(poly)), sum(p[1] for p in poly) / float(len(poly))


def _poly_main_axis(poly: list[tuple[float, float]]) -> tuple[float, float, float]:
    cx, cz = _poly_centroid_xz(poly)
    far = max(poly, key=lambda p: (p[0] - cx) ** 2 + (p[1] - cz) ** 2)
    dist = math.hypot(far[0] - cx, far[1] - cz)
    if dist < 1e-6:
        return 1.0, 0.0, 0.0
    return (far[0] - cx) / dist, (far[1] - cz) / dist, dist


def _poly_edge_boxes(poly: list[tuple[float, float]], y0: float, y1: float, thickness_m: float, inset_m: float = 0.0) -> list[tuple]:
    boxes: list[tuple] = []
    n = len(poly)
    for i in range(n):
        ax, az = poly[i]
        bx, bz = poly[(i + 1) % n]
        ex, ez = bx - ax, bz - az
        length = math.hypot(ex, ez)
        if length < 1e-6:
            continue
        tx, tz = ex / length, ez / length
        nx, nz = tz, -tx
        mx, mz = (ax + bx) / 2.0 - nx * inset_m, (az + bz) / 2.0 - nz * inset_m
        boxes.append((mx, (y0 + y1) / 2.0, mz, length + thickness_m, y1 - y0, thickness_m, math.degrees(math.atan2(tz, tx))))
    return boxes


def _poly_perimeter_points(poly: list[tuple[float, float]], count: int) -> list[tuple[float, float, float, float, float]]:
    n = len(poly)
    edges = []
    total = 0.0
    for i in range(n):
        ax, az = poly[i]
        bx, bz = poly[(i + 1) % n]
        length = math.hypot(bx - ax, bz - az)
        edges.append((ax, az, bx, bz, length))
        total += length
    out: list[tuple[float, float, float, float, float]] = []
    if total < 1e-6 or count <= 0:
        return out
    step = total / float(count)
    target = step * 0.5
    walked = 0.0
    for ax, az, bx, bz, length in edges:
        while target <= walked + length and len(out) < count:
            t = (target - walked) / length if length > 1e-9 else 0.0
            tx, tz = (bx - ax) / max(1e-9, length), (bz - az) / max(1e-9, length)
            out.append((ax + (bx - ax) * t, az + (bz - az) * t, math.degrees(math.atan2(tz, tx)), tz, -tx))
            target += step
        walked += length
    return out


def _highrise_facade_cfg(cfg: dict | None, cb: dict) -> dict | None:
    base = (cfg or {}).get("highrise_facade") if isinstance(cfg, dict) else None
    local = cb.get("facade") if isinstance(cb, dict) else None
    if not isinstance(base, dict) and not isinstance(local, dict):
        return None
    merged = dict(HIGHRISE_FACADE_DEFAULTS)
    if isinstance(base, dict):
        merged.update(base)
    if isinstance(local, dict):
        merged.update(local)
    return merged


def _rooftop_cfg(hf: dict | None, cb: dict) -> dict | None:
    local = cb.get("rooftop") if isinstance(cb, dict) else None
    base = hf.get("rooftop") if isinstance(hf, dict) else None
    if local is None and base is None:
        return None
    if local is False or base is False and local is None:
        return None
    merged = dict(ROOFTOP_DEFAULTS)
    if isinstance(base, dict):
        merged.update(base)
    if isinstance(local, dict):
        merged.update(local)
    return merged


def _build_highrise_facade_chunks(
    gb: RichGlbBuilder,
    bldg_poly: list[tuple[float, float]],
    floors: list[dict],
    top: float,
    pod_h: float,
    hf: dict,
) -> tuple[list, list, list, float, list[tuple[float, float]]]:
    ribbon_chunks: list = []
    ledge_chunks: list = []
    glass_chunks: list = []
    ledge_poly = _offset_polygon_outward(bldg_poly, float(hf["ledge_out_m"]))
    ribbon_poly = _offset_polygon_outward(bldg_poly, float(hf["ribbon_out_m"]))
    every = max(1, int(hf.get("ribbon_every_floors") or 4))
    floor_hs = sorted(float(f["height_m"]) for f in floors) or [3.3]
    floor_h = floor_hs[len(floor_hs) // 2]
    ordered = sorted(floors, key=lambda f: float(f["base_m"]))
    ledge_perimeter_m = sum(math.hypot(ledge_poly[(i + 1) % len(ledge_poly)][0] - p[0], ledge_poly[(i + 1) % len(ledge_poly)][1] - p[1]) for i, p in enumerate(ledge_poly))
    rail_post_count = max(4, int(round(ledge_perimeter_m / max(1.0, float(hf.get("bay_w_m") or 4.2)))))
    rail_post_pts = _poly_perimeter_points(ledge_poly, rail_post_count)
    for idx, f in enumerate(ordered):
        base = float(f["base_m"])
        if base < pod_h + 0.5 or base > top - 0.6:
            continue
        if idx % every == 0:
            ribbon_chunks.append(gb.ring_strip_to_mesh_data(ribbon_poly, bldg_poly, base - 0.42, base + 0.22))
        else:
            ledge_chunks.append(gb.ring_strip_to_mesh_data(ledge_poly, bldg_poly, base - 0.30, base + 0.22))
        if hf.get("balcony_glass"):
            glass_chunks.append(gb.polygon_prism_to_mesh_data(ledge_poly, base + 0.22, base + 1.08, include_top=False, include_bottom=False))
            ledge_chunks.append(gb.boxes_to_mesh_data([
                (px - nx * 0.05, base + 0.71, pz - nz * 0.05, 0.10, 0.98, 0.10, yaw) for px, pz, yaw, nx, nz in rail_post_pts
            ]))
    ribbon_chunks.append(gb.ring_strip_to_mesh_data(ribbon_poly, bldg_poly, top - 0.40, top + 0.24))
    pier_count = int(hf.get("piers") or 0)
    if pier_count > 0:
        pier_boxes: list[tuple] = []
        strip_boxes: list[tuple] = []
        pier_h = top - pod_h + 0.4
        for px, pz, yaw, nx, nz in _poly_perimeter_points(bldg_poly, pier_count):
            pier_boxes.append((px + nx * 0.25, (pod_h + top) / 2.0, pz + nz * 0.25, 0.70, pier_h, 0.42, yaw))
            strip_boxes.append((px + nx * 0.48, (pod_h + top) / 2.0, pz + nz * 0.48, 0.12, pier_h, 0.08, yaw))
        ledge_chunks.append(gb.boxes_to_mesh_data(pier_boxes))
        ribbon_chunks.append(gb.boxes_to_mesh_data(strip_boxes))
    ledge_chunks.append(gb.boxes_to_mesh_data(_poly_edge_boxes(bldg_poly, top, top + 1.2, 0.22, inset_m=0.08)))
    y_top = top
    pent_poly = _offset_polygon_outward(bldg_poly, -float(hf["penthouse_inset_m"]))
    crown_floors = max(0, int(hf.get("crown_floors") or 0))
    if crown_floors > 0 and len(pent_poly) >= 3:
        eave_poly = _offset_polygon_outward(bldg_poly, -float(hf["penthouse_inset_m"]) + 0.75)
        for sk in range(crown_floors):
            ys = top + 0.05 + sk * floor_h
            ledge_chunks.append(gb.polygon_prism_to_mesh_data(pent_poly, ys, ys + 0.80))
            glass_chunks.append(gb.polygon_prism_to_mesh_data(pent_poly, ys + 0.80, ys + floor_h - 0.55, include_top=False, include_bottom=False))
            ribbon_chunks.append(gb.polygon_prism_to_mesh_data(pent_poly, ys + floor_h - 0.55, ys + floor_h))
        y_top = top + 0.05 + crown_floors * floor_h
        ribbon_chunks.append(gb.polygon_prism_to_mesh_data(eave_poly, y_top, y_top + 0.36))
        y_top += 0.36
    mast_m = float(hf.get("mast_m") or 0.0)
    if mast_m > 0.0:
        dx, dz, dist = _poly_main_axis(bldg_poly)
        cx, cz = _poly_centroid_xz(bldg_poly)
        ribbon_chunks.append(gb.cylinder_to_mesh_data(cx - dx * dist * 0.25, y_top, y_top + mast_m, cz - dz * dist * 0.25, 0.16, 0.08, segs=6))
    return ribbon_chunks, ledge_chunks, glass_chunks, y_top, pent_poly


def _build_rooftop_parts(
    gb: RichGlbBuilder,
    bldg_poly: list[tuple[float, float]],
    top: float,
    pent_top: float,
    pent_poly: list[tuple[float, float]],
    rooftop: dict,
) -> dict[str, list]:
    parts: dict[str, list] = {"lawn": [], "wood": [], "solar": [], "water": [], "trunk": [], "canopy": []}
    cx, cz = _poly_centroid_xz(bldg_poly)
    dx, dz, dist = _poly_main_axis(bldg_poly)
    yaw = math.degrees(math.atan2(dz, dx))
    px, pz = -dz, dx
    if rooftop.get("garden"):
        lawn_poly = _offset_polygon_outward(bldg_poly, -1.0)
        if len(lawn_poly) >= 3:
            parts["lawn"].append(gb.polygon_prism_to_mesh_data(lawn_poly, top + 0.06, top + 0.22))
        deck_x, deck_z = cx + dx * dist * 0.36, cz + dz * dist * 0.36
        parts["wood"].append(gb.boxes_to_mesh_data([(deck_x, top + 0.15, deck_z, 4.4, 0.18, 4.8, yaw)]))
    if rooftop.get("pergola"):
        gx, gz = cx + dx * dist * 0.62, cz + dz * dist * 0.62
        y_b, y_t = top + 0.20, top + 2.90
        boxes: list[tuple] = []
        for a in (-2.2, 0.0, 2.2):
            for b in (-2.1, 2.1):
                boxes.append((gx + dx * a + px * b, (y_b + y_t) / 2.0, gz + dz * a + pz * b, 0.24, y_t - y_b, 0.24, yaw))
        for b in (-2.1, 2.1):
            boxes.append((gx + px * b, y_t + 0.11, gz + pz * b, 5.4, 0.22, 0.20, yaw))
        for k in range(7):
            a = -2.4 + 4.8 * k / 6.0
            boxes.append((gx + dx * a, y_t + 0.31, gz + dz * a, 0.12, 0.18, 5.2, yaw))
        parts["wood"].append(gb.boxes_to_mesh_data(boxes))
    if rooftop.get("solar") and len(pent_poly) >= 3:
        sx, sz = _poly_centroid_xz(pent_poly)
        panels: list[tuple] = []
        for ai in range(3):
            a = (-2.1 + ai * 2.1)
            for bi in range(4):
                b = (-3.0 + bi * 2.0)
                panels.append((sx + dx * a + px * b, pent_top + 0.57, sz + dz * a + pz * b, 1.55, 0.30, 1.70, yaw))
        parts["solar"].append(gb.boxes_to_mesh_data(panels))
    if rooftop.get("water"):
        wx, wz = cx + dx * dist * 0.80, cz + dz * dist * 0.80
        parts["water"].append(gb.boxes_to_mesh_data([(wx, top + 0.20, wz, 2.2, 0.12, 3.6, yaw)]))
    n_trees = max(0, int(rooftop.get("trees") or 0))
    if n_trees > 0:
        base_ang = math.atan2(dz, dx)
        for k in range(n_trees):
            ang = base_ang + math.pi * 0.5 + (k + 0.5) * (2.0 * math.pi - math.pi) / n_trees
            tx, tz = cx + math.cos(ang) * dist * 0.48, cz + math.sin(ang) * dist * 0.48
            parts["trunk"].append(gb.cylinder_to_mesh_data(tx, top + 0.16, top + 1.9, tz, 0.20, 0.16, segs=6, cap_top=False))
            parts["canopy"].append(gb.sphere_to_mesh_data(tx, top + 2.7, tz, 1.35, 1.25, 1.35, segs=8, rings=5))
    return parts


def _build_podium_block_parts(gb: RichGlbBuilder, blocks: list[dict]) -> tuple[list, list, list, list]:
    glass_boxes: list[tuple] = []
    stone_boxes: list[tuple] = []
    bronze_boxes: list[tuple] = []
    ghost_boxes: list[tuple] = []
    for blk in blocks:
        if not isinstance(blk, dict) or not blk.get("center_m") or not blk.get("size_m"):
            continue
        bx, bz = float(blk["center_m"][0]), float(blk["center_m"][1])
        bw, bd, bh = [float(v) for v in blk["size_m"][:3]]
        yaw = float(blk.get("yaw_deg", 0.0))
        pod_h = float(blk.get("podium_h_m") or min(15.5, bh * 0.25))
        if str(blk.get("style") or "").lower() == "ghost_glass":
            ghost_boxes.append((bx, bh / 2.0, bz, bw, bh, bd, yaw))
            ghost_boxes.append((bx, pod_h / 2.0, bz, bw * 1.06 + 1.2, pod_h, bd * 1.06 + 1.2, yaw))
            continue
        floor_h = float(blk.get("floor_h_m") or 3.3)
        glass_boxes.append((bx, bh / 2.0, bz, bw, bh, bd, yaw))
        stone_boxes.append((bx, pod_h / 2.0, bz, bw * 1.06 + 1.2, pod_h, bd * 1.06 + 1.2, yaw))
        stone_boxes.append((bx, bh + 0.10, bz, bw * 0.90, 0.20, bd * 0.90, yaw))
        bronze_boxes.append((bx, bh - 0.30, bz, bw + 0.50, 0.60, bd + 0.50, yaw))
        bronze_boxes.append((bx, pod_h + 0.25, bz, bw * 1.06 + 1.6, 0.50, bd * 1.06 + 1.6, yaw))
        y = pod_h + floor_h * 4.0
        while y < bh - 1.0:
            stone_boxes.append((bx, y, bz, bw + 0.36, 0.22, bd + 0.36, yaw))
            y += floor_h * 4.0
    return (
        [gb.boxes_to_mesh_data(glass_boxes)] if glass_boxes else [],
        [gb.boxes_to_mesh_data(stone_boxes)] if stone_boxes else [],
        [gb.boxes_to_mesh_data(bronze_boxes)] if bronze_boxes else [],
        [gb.boxes_to_mesh_data(ghost_boxes, uv_scale=(3.0, 7.0))] if ghost_boxes else [],
    )


def _amenity_dims(a: dict, defaults: tuple[float, float, float]) -> tuple[float, float, float]:
    dims = [float(v) for v in (a.get("size_m") or [])][:3]
    while len(dims) < 3:
        dims.append(float(defaults[len(dims)]))
    return dims[0], dims[1], dims[2]


def _build_amenity_layers_for_item(a: dict) -> tuple[list[tuple], list[tuple], list[tuple]]:
    px, py, pz = a.get("position_m", [0.0, 0.0, 0.0])
    w, d, h = _amenity_dims(a, (18.0, 12.0, 3.0))
    yaw_deg = float(a.get("yaw_deg", 0.0))
    kind = a.get("kind", "park-plaza")
    struct_raw: list[tuple[float, float, float, float, float, float]] = []
    water_raw: list[tuple[float, float, float, float, float, float]] = []
    accent_raw: list[tuple[float, float, float, float, float, float]] = []
    if kind in LIFE_STATIC_KINDS:
        return [], [], []

    def emit(raw_list: list[tuple[float, float, float, float, float, float]]) -> list[tuple]:
        out_l: list[tuple] = []
        for dx, dy, dz, sx, sy, sz in raw_list:
            rx, rz = _rot_xz(dx, dz, yaw_deg)
            if abs(yaw_deg) > 1e-6:
                out_l.append((px + rx, py + dy, pz + rz, sx, sy, sz, yaw_deg))
            else:
                out_l.append((px + rx, py + dy, pz + rz, sx, sy, sz))
        return out_l

    if kind == "resort-pool":
        struct_raw.append((0.0, 0.08, 0.0, w, 0.16, d))
        water_raw.append((-w * 0.06, 0.20, 0.0, w * 0.72, 0.18, d * 0.68))
        struct_raw.append((w * 0.37, 1.45, 0.0, w * 0.20, 2.7, d * 0.48))
        accent_raw.append((w * 0.37, 2.92, 0.0, w * 0.24, 0.26, d * 0.54))
        for sz_i in (-0.28, 0.0, 0.28):
            struct_raw.append((-w * 0.44, 0.35, d * sz_i, w * 0.09, 0.42, d * 0.16))
    elif kind == "sport-courts":
        accent_raw.append((0.0, 0.06, 0.0, w, 0.12, d))
        water_raw.append((-w * 0.23, 0.14, 0.0, w * 0.40, 0.06, d * 0.80))
        water_raw.append((w * 0.23, 0.14, 0.0, w * 0.40, 0.06, d * 0.80))
        struct_raw.append((-w * 0.23, 0.55, 0.0, w * 0.38, 0.85, 0.10))
        struct_raw.append((w * 0.23, 0.55, 0.0, w * 0.38, 0.85, 0.10))
        for sx_m in (-1, 1):
            for sz_m in (-1, 1):
                struct_raw.append((sx_m * w * 0.45, 4.0, sz_m * d * 0.43, 0.22, 8.0, 0.22))
    elif kind == "school-campus":
        struct_raw.append((0.0, 0.06, 0.0, w, 0.12, d))
        accent_raw.append((0.0, 0.14, d * 0.12, w * 0.46, 0.05, d * 0.46))
        struct_raw.append((0.0, h * 0.5, -d * 0.28, w * 0.86, h, d * 0.28))
        struct_raw.append((-w * 0.33, h * 0.44, d * 0.08, w * 0.20, h * 0.88, d * 0.50))
        struct_raw.append((w * 0.33, h * 0.44, d * 0.08, w * 0.20, h * 0.88, d * 0.50))
        water_raw.append((0.0, h + 0.32, -d * 0.28, w * 0.88, 0.64, d * 0.30))
        water_raw.append((-w * 0.33, h * 0.88 + 0.24, d * 0.08, w * 0.22, 0.48, d * 0.52))
        water_raw.append((w * 0.33, h * 0.88 + 0.24, d * 0.08, w * 0.22, 0.48, d * 0.52))
    elif kind == "clubhouse" or kind == "lobby":
        ch = max(4.8, float(h))
        struct_raw.append((0.0, 0.10, 0.0, w, 0.20, d))
        struct_raw.append((0.0, ch * 0.45, -d * 0.05, w * 0.78, ch * 0.90, d * 0.64))
        accent_raw.append((0.0, ch * 0.93, -d * 0.02, w * 0.88, 0.38, d * 0.76))
        struct_raw.append((0.0, ch * 0.34, d * 0.34, w * 0.44, 0.28, d * 0.22))
        water_raw.append((0.0, 0.22, d * 0.38, w * 0.36, 0.14, d * 0.14))
    elif kind == "kids-playground":
        accent_raw.append((0.0, 0.08, 0.0, w, 0.14, d))
        struct_raw.append((-w * 0.16, 1.8, 0.0, 2.6, 3.6, 2.6))
        struct_raw.append((w * 0.18, 1.2, 0.0, 4.0, 2.4, 0.5))
        accent_raw.append((-w * 0.16, 3.85, 0.0, 3.2, 0.5, 3.2))
    else:  # park-plaza / dome / other
        style = str(a.get("style") or "").lower()
        if style == "glass-dome":
            r = max(4.5, min(w, d) * 0.48)
            struct_raw.append((0.0, 0.18, 0.0, r * 2.15, 0.36, r * 2.15))
            rings = [
                (1.1, r * 1.92, 1.8),
                (2.7, r * 1.72, 1.6),
                (4.2, r * 1.44, 1.5),
                (5.5, r * 1.06, 1.3),
                (6.5, r * 0.62, 0.9),
            ]
            for ry, rw_r, rh_r in rings:
                water_raw.append((0.0, ry, 0.0, rw_r, rh_r, rw_r * 0.88))
                water_raw.append((0.0, ry, 0.0, rw_r * 0.88, rh_r, rw_r))
                struct_raw.append((0.0, ry - rh_r * 0.45, 0.0, rw_r + 0.22, 0.18, rw_r * 0.88 + 0.22))
            struct_raw.append((0.0, 3.6, 0.0, 0.32, 6.8, r * 1.96))
            struct_raw.append((0.0, 3.6, 0.0, r * 1.96, 6.8, 0.32))
            struct_raw.append((0.0, 1.8, -r * 0.96, 4.4, 3.6, 1.2))
        elif style == "light-tower":
            r = max(4.0, min(w, d) * 0.46)
            th = max(14.0, float(h))
            struct_raw.append((0.0, 0.22, 0.0, r * 2.0, 0.44, r * 2.0))
            water_raw.append((0.0, 0.40, 0.0, r * 1.65, 0.28, r * 1.65))
            struct_raw.append((0.0, 1.4, 0.0, 5.2, 2.2, 5.2))
            struct_raw.append((0.0, 2.5 + (th - 4.0) * 0.5, 0.0, 3.4, th - 4.0, 3.4))
            struct_raw.append((0.0, th - 1.1, 0.0, 4.0, 0.45, 4.0))
            water_raw.append((0.0, th - 2.4, 0.0, 3.55, 1.8, 3.55))
            struct_raw.append((0.0, th + 0.4, 0.0, 2.4, 2.4, 2.4))
        elif style == "fountain":
            r = max(3.5, min(w, d) * 0.48)
            for rot_i in (0.0, 45.0):
                # Emitted relative to item yaw via inline boxes below
                pass
            accent_raw.append((0.0, 0.05, 0.0, w, 0.10, d))
            struct_raw.append((0.0, 0.24, 0.0, r * 1.9, 0.42, r * 1.9))
            water_raw.append((0.0, 0.36, 0.0, r * 1.62, 0.30, r * 1.62))
            struct_raw.append((0.0, 0.95, 0.0, r * 0.64, 1.15, r * 0.64))
            water_raw.append((0.0, 1.56, 0.0, r * 0.50, 0.18, r * 0.50))
            struct_raw.append((0.0, 2.35, 0.0, r * 0.24, 2.1, r * 0.24))
            accent_raw.append((0.0, 3.55, 0.0, r * 0.32, 0.30, r * 0.32))
        elif style == "canal":
            struct_raw.append((0.0, 0.08, 0.0, w, 0.16, d))
            water_raw.append((0.0, 0.17, 0.0, w * 0.88, 0.12, d * 0.72))
            for bx_m in (-0.28, 0.28):
                struct_raw.append((w * bx_m, 0.28, 0.0, 2.8, 0.24, d * 0.96))
        elif style == "garden":
            accent_raw.append((0.0, 0.07, 0.0, w, 0.14, d))
            struct_raw.append((0.0, 0.16, 0.0, w * 0.78, 0.10, 2.8))
            struct_raw.append((0.0, 0.16, 0.0, 2.8, 0.10, d * 0.78))
            for sx_m in (-0.28, 0.28):
                struct_raw.append((w * sx_m, 1.45, 0.0, 3.2, 2.7, 3.2))
                accent_raw.append((w * sx_m, 2.90, 0.0, 3.8, 0.26, 3.8))
        else:
            accent_raw.append((0.0, 0.06, 0.0, w, 0.12, d))
            struct_raw.append((0.0, 0.14, 0.0, w * 0.56, 0.16, d * 0.56))
            water_raw.append((0.0, 0.26, 0.0, w * 0.28, 0.20, d * 0.28))
            struct_raw.append((0.0, 1.35, 0.0, 1.4, 2.4, 1.4))
            for sx_m in (-0.32, 0.32):
                struct_raw.append((w * sx_m, 1.4, -d * 0.28, 3.4, 2.8, 3.4))
                accent_raw.append((w * sx_m, 2.9, -d * 0.28, 3.9, 0.28, 3.9))
    return emit(struct_raw), emit(water_raw), emit(accent_raw)


LIFE_STATIC_KINDS = ("street-lamps", "street-life")


def _build_life_static_boxes(a: dict) -> tuple[list[tuple], list[tuple]]:
    px, py, pz = [float(v) for v in a.get("position_m", [0.0, 0.0, 0.0])]
    length = float((a.get("size_m") or [24.0, 4.0])[0])
    yaw_deg = float(a.get("yaw_deg", 0.0))
    kind = a.get("kind")
    struct_boxes: list[tuple] = []
    accent_boxes: list[tuple] = []

    def place(dx: float, dy: float, dz: float, sx: float, sy: float, sz: float) -> tuple:
        rx, rz = _rot_xz(dx, dz, yaw_deg)
        return (px + rx, py + dy, pz + rz, sx, sy, sz, yaw_deg)

    if kind == "street-lamps":
        count = max(2, int(length // 8.0) + 1)
        for i in range(count):
            dx = -length / 2.0 + i * (length / max(1, count - 1))
            struct_boxes.append(place(dx, 2.25, 0.0, 0.16, 4.5, 0.16))
            struct_boxes.append(place(dx, 4.5, 0.35, 0.10, 0.10, 0.8))
            accent_boxes.append(place(dx, 4.55, 0.75, 0.7, 0.22, 0.36))
    elif kind == "street-life":
        slot = 0
        dx = -length / 2.0 + 2.5
        while dx < length / 2.0 - 2.0:
            if slot % 3 == 2:
                struct_boxes.append(place(dx, 0.7, 0.0, 4.4, 0.95, 1.8))
                accent_boxes.append(place(dx - 0.2, 1.45, 0.0, 2.4, 0.6, 1.6))
                dx += 7.0
            else:
                accent_boxes.append(place(dx, 0.45, 0.0, 1.8, 0.08, 0.5))
                accent_boxes.append(place(dx, 0.72, -0.22, 1.8, 0.5, 0.06))
                struct_boxes.append(place(dx - 0.75, 0.22, 0.0, 0.08, 0.44, 0.46))
                struct_boxes.append(place(dx + 0.75, 0.22, 0.0, 0.08, 0.44, 0.46))
                dx += 4.5
            slot += 1
    return struct_boxes, accent_boxes


def _build_amenity_boxes_for_item(a: dict) -> list[tuple]:
    s_b, w_b, c_b = _build_amenity_layers_for_item(a)
    return s_b + w_b + c_b


def _build_amenity_boxes(amenities: list[dict]) -> list[tuple]:
    boxes: list[tuple] = []
    for a in amenities:
        boxes.extend(_build_amenity_boxes_for_item(a))
    return boxes


def _build_amenity_pick_aabbs(amenities: list[dict]) -> dict[str, list[list[float]]]:
    out: dict[str, list[list[float]]] = {}
    for a in amenities:
        key = a.get("key")
        if not key:
            continue
        aabb = _boxes_aabb(_build_amenity_boxes_for_item(a))
        if aabb:
            out[str(key)] = aabb
    return out


TREE_SPECIES_TINTS = {
    "shade": (115, 158, 77), "blossom": (237, 107, 133), "purple": (158, 115, 199),
    "palm": (133, 179, 82), "conifer": (64, 117, 77), "hedge": (102, 153, 71),
}
PURPLE_SPECIES = ("purple-blossom", "bang-lang", "lagerstroemia")
BLOSSOM_SPECIES = ("flowering-tree", "flamboyant", "crimson-blossom", "blossom-tree")


def _tree_species_group(species: str) -> str:
    if species == "coastal-palm":
        return "palm"
    if species == "mountain-conifer":
        return "conifer"
    if species == "ornamental-hedge":
        return "hedge"
    if species in PURPLE_SPECIES:
        return "purple"
    if species in BLOSSOM_SPECIES:
        return "blossom"
    return "shade"


def _build_tree_meshes(gb: RichGlbBuilder, trees: list[dict]) -> tuple[list, list]:
    """Tán cây 1 vật liệu MASK, tint theo loài ghi COLOR_0; thân trụ thuôn."""
    trunk_chunks: list = []
    crown_chunks: list = []
    for t in trees:
        px, py, pz = t.get("position_m", [0.0, 0.0, 0.0])
        sc = float(t.get("scale", 1.0))
        species = str(t.get("species", "shade-broadleaf")).lower()
        group = _tree_species_group(species)
        tint = TREE_SPECIES_TINTS[group]
        if group == "palm":
            trunk_chunks.append(gb.cylinder_to_mesh_data(px, py, py + 3.0 * sc, pz, 0.26 * sc, 0.20 * sc, segs=6, cap_top=False))
            trunk_chunks.append(gb.cylinder_to_mesh_data(px + 0.12 * sc, py + 2.9 * sc, py + 5.8 * sc, pz, 0.20 * sc, 0.14 * sc, segs=6))
            frond_boxes = []
            for fi in range(6):
                ang = fi * 60.0
                fx, fz = _rot_xz(1.45 * sc, 0.0, ang)
                frond_boxes.append((px + 0.12 * sc + fx, py + 5.75 * sc, pz + fz, 2.7 * sc, 0.22 * sc, 0.65 * sc, ang))
                fx2, fz2 = _rot_xz(2.45 * sc, 0.0, ang)
                frond_boxes.append((px + 0.12 * sc + fx2, py + 5.25 * sc, pz + fz2, 1.3 * sc, 0.22 * sc, 0.45 * sc, ang))
            crown_chunks.append((gb.boxes_to_mesh_data(frond_boxes), tint))
            crown_chunks.append((gb.sphere_to_mesh_data(px + 0.12 * sc, py + 5.95 * sc, pz, 0.75 * sc, 0.45 * sc, 0.75 * sc, segs=6, rings=3), tint))
        elif group == "conifer":
            trunk_chunks.append(gb.cylinder_to_mesh_data(px, py, py + 2.8 * sc, pz, 0.24 * sc, 0.14 * sc, segs=6))
            crown_chunks.append((gb.cylinder_to_mesh_data(px, py + 1.8 * sc, py + 4.0 * sc, pz, 1.55 * sc, 0.35 * sc, segs=7), tint))
            crown_chunks.append((gb.cylinder_to_mesh_data(px, py + 3.2 * sc, py + 5.6 * sc, pz, 1.15 * sc, 0.12 * sc, segs=7), tint))
        elif group == "hedge":
            crown_chunks.append((gb.sphere_to_mesh_data(px, py + 0.55 * sc, pz, 1.2 * sc, 0.65 * sc, 0.85 * sc, segs=7, rings=4), tint))
        else:
            if group == "purple":
                lobes = ((0.0, 3.85, 0.0, 1.95, 1.35, 1.95), (-0.85, 3.45, 0.55, 1.35, 1.05, 1.35), (0.85, 3.55, -0.50, 1.35, 1.05, 1.35))
            elif group == "blossom":
                lobes = ((0.0, 4.15, 0.0, 2.35, 1.15, 2.35), (-1.10, 3.75, 0.65, 1.55, 0.92, 1.55), (1.10, 3.80, -0.60, 1.55, 0.92, 1.55))
            else:
                lobes = ((0.0, 4.10, 0.0, 2.05, 1.45, 2.05), (-0.95, 3.55, 0.55, 1.45, 1.15, 1.45), (0.90, 3.65, -0.55, 1.40, 1.10, 1.40))
            trunk_chunks.append(gb.cylinder_to_mesh_data(px, py, py + 3.1 * sc, pz, 0.25 * sc, 0.16 * sc, segs=6))
            for dx, dy, dz, rx, ry, rz in lobes:
                crown_chunks.append((gb.sphere_to_mesh_data(px + dx * sc, py + dy * sc, pz + dz * sc, rx * sc, ry * sc, rz * sc, segs=8, rings=4), tint))
    return trunk_chunks, crown_chunks


def _dome_arch_ribs_mesh_data(
    px: float,
    py_base: float,
    pz: float,
    r: float,
    dh: float,
    yaw_deg: float,
    arches: int = 4,
    segs: int = 16,
    half_w: float = 0.14,
    thick: float = 0.18,
) -> tuple[list, list, list, list]:
    """Dựng các thanh gân vòm cong thật ôm sát bán cầu (pháp tuyến hướng ra ngoài, không gai hộp)."""
    positions: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    uvs: list[tuple[float, float]] = []
    indices: list[int] = []
    r_in = max(0.5, r * 0.95)
    r_out = r * 0.96 + thick
    h_in = max(0.5, dh - 0.04)
    h_out = dh + thick

    def _add_quad(
        v0: tuple[float, float, float],
        v1: tuple[float, float, float],
        v2: tuple[float, float, float],
        v3: tuple[float, float, float],
        hint: tuple[float, float, float],
        u0: float,
        u1: float,
    ) -> None:
        e1 = (v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2])
        e2 = (v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2])
        nx = e1[1] * e2[2] - e1[2] * e2[1]
        ny = e1[2] * e2[0] - e1[0] * e2[2]
        nz = e1[0] * e2[1] - e1[1] * e2[0]
        nl = math.sqrt(nx * nx + ny * ny + nz * nz)
        if nl <= 1e-8:
            return
        nx, ny, nz = nx / nl, ny / nl, nz / nl
        flip = (nx * hint[0] + ny * hint[1] + nz * hint[2]) < 0.0
        if flip:
            nx, ny, nz = -nx, -ny, -nz
        base = len(positions)
        positions.extend([v0, v1, v2, v3])
        normals.extend([(nx, ny, nz)] * 4)
        uvs.extend([(u0, 0.0), (u1, 0.0), (u1, 1.0), (u0, 1.0)])
        if flip:
            indices.extend([base, base + 2, base + 1, base, base + 3, base + 2])
        else:
            indices.extend([base, base + 1, base + 2, base, base + 2, base + 3])

    for ai in range(arches):
        ang = yaw_deg + ai * (180.0 / float(max(1, arches)))
        dx, dz = _rot_xz(1.0, 0.0, ang)
        sx, sz = -dz, dx
        rings: list[tuple] = []
        for k in range(segs + 1):
            phi = (k / float(segs)) * math.pi
            cp, sp = math.cos(phi), math.sin(phi)
            ix, iy, iz = px + r_in * cp * dx, py_base + h_in * sp, pz + r_in * cp * dz
            ox, oy, oz = px + r_out * cp * dx, py_base + h_out * sp, pz + r_out * cp * dz
            p0 = (ix - half_w * sx, iy, iz - half_w * sz)
            p1 = (ix + half_w * sx, iy, iz + half_w * sz)
            p2 = (ox + half_w * sx, oy, oz + half_w * sz)
            p3 = (ox - half_w * sx, oy, oz - half_w * sz)
            rings.append((p0, p1, p2, p3, (cp * dx, sp, cp * dz)))
        for k in range(segs):
            a0, a1, a2, a3, na = rings[k]
            b0, b1, b2, b3, nb = rings[k + 1]
            nh = (na[0] + nb[0], na[1] + nb[1], na[2] + nb[2])
            u0, u1 = k / float(segs), (k + 1) / float(segs)
            _add_quad(a3, b3, b2, a2, nh, u0, u1)
            _add_quad(a0, a1, b1, b0, (-nh[0], -nh[1], -nh[2]), u0, u1)
            _add_quad(a1, a2, b2, b1, (sx, 0.0, sz), u0, u1)
            _add_quad(a0, b0, b3, a3, (-sx, 0.0, -sz), u0, u1)
    return positions, normals, uvs, indices


def _build_amenity_curved_meshes(gb: RichGlbBuilder, a: dict) -> tuple[list, list, list] | None:
    """Dựng hình học cong thật cho Mái vòm kính bán cầu 24 múi & Tháp Ánh Sáng tròn."""
    style = str(a.get("style") or a.get("kind") or "").lower()
    if style not in ("glass-dome", "light-tower", "clock-tower", "fountain"):
        return None
    px, py, pz = [float(v) for v in a.get("position_m", [0.0, 0.0, 0.0])]
    w, d, h = _amenity_dims(a, (16.0, 16.0, 7.2))
    yaw_deg = float(a.get("yaw_deg", 0.0))
    s_chunks, w_chunks, c_chunks = [], [], []
    if style == "glass-dome":
        r = max(5.0, min(w, d) * 0.48)
        dh = max(6.2, float(h))
        dome_base_y = py + 0.32
        # Stepped circular granite plinth
        s_chunks.append(gb.cylinder_to_mesh_data(px, py, py + 0.38, pz, r * 1.10, r * 1.06, segs=24))
        # Smooth curved translucent sky-blue glass hemisphere
        w_chunks.append(gb.sphere_to_mesh_data(px, dome_base_y, pz, r * 0.96, dh, r * 0.96, segs=24, rings=10, hemi=True))
        # True tangent-aligned curved meridian arch ribs (4 crossed arches, flush against glass)
        s_chunks.append(_dome_arch_ribs_mesh_data(px, dome_base_y, pz, r, dh, yaw_deg, arches=4, segs=16, half_w=0.14, thick=0.18))
        # Sleek hollow circular base collar ring
        collar_segs = 24
        outer_ring = _ensure_ccw_xz([
            (px + r * 1.00 * math.cos(i * math.tau / collar_segs), pz + r * 1.00 * math.sin(i * math.tau / collar_segs))
            for i in range(collar_segs)
        ])
        inner_ring = _ensure_ccw_xz([
            (px + r * 0.93 * math.cos(i * math.tau / collar_segs), pz + r * 0.93 * math.sin(i * math.tau / collar_segs))
            for i in range(collar_segs)
        ])
        s_chunks.append(gb.ring_strip_to_mesh_data(outer_ring, inner_ring, py + 0.30, py + 0.56))
        # Smooth circular apex oculus cap sitting flush on top of the hemisphere
        apex_y = dome_base_y + dh
        s_chunks.append(gb.cylinder_to_mesh_data(px, apex_y - 0.14, apex_y + 0.20, pz, 1.25, 0.80, segs=16))
    elif style == "clock-tower":
        r = max(3.0, min(w, d) * 0.42)
        th = max(12.0, float(h))
        s_chunks.append(gb.cylinder_to_mesh_data(px, py, py + 0.45, pz, r * 1.15, r * 1.10, segs=12))
        s_chunks.append(gb.boxes_to_mesh_data([
            (px, py + 0.45 + th * 0.5, pz, r * 1.1, th, r * 1.1, yaw_deg),
            (px, py + th + 0.45 + 0.35, pz, r * 1.3, 0.7, r * 1.3, yaw_deg),
            (px, py + th + 2.2, pz, r * 0.5, 2.6, r * 0.5, yaw_deg),
        ]))
        face_y = py + th - r * 0.55
        for ai in range(4):
            ang = yaw_deg + ai * 90.0
            ox, oz = _rot_xz(r * 0.58, 0.0, ang)
            flat_x = r * 0.42 if ai % 2 else 0.10
            flat_z = 0.10 if ai % 2 else r * 0.42
            c_chunks.append(gb.sphere_to_mesh_data(px + ox, face_y, pz + oz, flat_x, r * 0.42, flat_z, segs=12, rings=6))
        c_chunks.append(gb.cylinder_to_mesh_data(px, py + th + 3.4, py + th + 4.6, pz, 0.06, 0.06, segs=4))
    elif style == "fountain":
        r = max(3.5, min(w, d) * 0.48)
        s_chunks.append(gb.cylinder_to_mesh_data(px, py, py + 0.42, pz, r * 1.04, r * 1.0, segs=16))
        w_chunks.append(gb.cylinder_to_mesh_data(px, py + 0.40, py + 0.56, pz, r * 0.86, r * 0.86, segs=16))
        s_chunks.append(gb.cylinder_to_mesh_data(px, py + 0.42, py + 1.3, pz, r * 0.30, r * 0.22, segs=12))
        s_chunks.append(gb.cylinder_to_mesh_data(px, py + 1.3, py + 1.55, pz, r * 0.42, r * 0.40, segs=12))
        w_chunks.append(gb.cylinder_to_mesh_data(px, py + 1.52, py + 1.62, pz, r * 0.36, r * 0.36, segs=12))
        s_chunks.append(gb.cylinder_to_mesh_data(px, py + 1.55, py + 2.6, pz, r * 0.12, r * 0.08, segs=8))
        for ji in range(8):
            jx, jz = _rot_xz(r * 0.56, 0.0, yaw_deg + ji * 45.0)
            w_chunks.append(gb.cylinder_to_mesh_data(px + jx, py + 0.5, py + 2.4 + (ji % 2) * 0.5, pz + jz, 0.09, 0.04, segs=5))
        w_chunks.append(gb.cylinder_to_mesh_data(px, py + 2.6, py + 4.2, pz, 0.14, 0.05, segs=6))
    else:
        r = max(4.5, min(w, d) * 0.48)
        th = max(16.0, float(h))
        # Circular 16-gon fountain terrace + shimmering circular water basin
        s_chunks.append(gb.cylinder_to_mesh_data(px, py, py + 0.42, pz, r * 1.06, r * 1.02, segs=16))
        w_chunks.append(gb.cylinder_to_mesh_data(px, py + 0.40, py + 0.56, pz, r * 0.86, r * 0.86, segs=16))
        s_chunks.append(gb.cylinder_to_mesh_data(px, py + 0.42, py + 1.05, pz, r * 0.48, r * 0.42, segs=12))
        # Parisian neoclassical ivory clock/light tower shaft with corner pilasters & glass lantern
        t_boxes = [
            (px, py + 2.2, pz, 4.6, 2.5, 4.6, yaw_deg),
            (px, py + 3.5 + (th - 6.5) * 0.5, pz, 3.1, th - 6.5, 3.1, yaw_deg),
            (px, py + th - 2.9, pz, 3.85, 0.45, 3.85, yaw_deg),
            (px, py + th - 0.5, pz, 3.4, 0.42, 3.4, yaw_deg),
            (px, py + th + 0.7, pz, 2.2, 2.0, 2.2, yaw_deg),
        ]
        for sx_p in (-1.45, 1.45):
            for sz_p in (-1.45, 1.45):
                ox, oz = _rot_xz(sx_p, sz_p, yaw_deg)
                t_boxes.append((px + ox, py + 3.5 + (th - 6.5) * 0.5, pz + oz, 0.55, th - 6.0, 0.55, yaw_deg))
        s_chunks.append(gb.boxes_to_mesh_data(t_boxes))
        w_chunks.append(gb.boxes_to_mesh_data([(px, py + th - 1.7, pz, 3.25, 2.1, 3.25, yaw_deg)]))
        s_chunks.append(gb.cylinder_to_mesh_data(px, py + th + 1.6, py + th + 3.6, pz, 1.15, 0.12, segs=8))
    return s_chunks, w_chunks, c_chunks


def _build_tree_layers(trees: list[dict]) -> tuple[list, list, list, list]:
    trunks, green_crowns, blossom_crowns, purple_crowns = [], [], [], []
    for t in trees:
        px, py, pz = t.get("position_m", [0.0, 0.0, 0.0])
        sc = float(t.get("scale", 1.0))
        species = str(t.get("species", "shade-broadleaf")).lower()
        if species == "coastal-palm":
            trunks.append((px, py + 2.6 * sc, pz, 0.35 * sc, 5.2 * sc, 0.35 * sc))
            for dx, dz in ((1.1, 0), (-1.1, 0), (0, 1.1), (0, -1.1)):
                green_crowns.append((px + dx * sc, py + 5.2 * sc, pz + dz * sc, 2.1 * sc, 0.45 * sc, 0.8 * sc))
        elif species == "mountain-conifer":
            trunks.append((px, py + 1.4 * sc, pz, 0.4 * sc, 2.8 * sc, 0.4 * sc))
            green_crowns.append((px, py + 2.9 * sc, pz, 2.6 * sc, 1.8 * sc, 2.6 * sc))
            green_crowns.append((px, py + 4.3 * sc, pz, 1.9 * sc, 1.6 * sc, 1.9 * sc))
            green_crowns.append((px, py + 5.4 * sc, pz, 1.1 * sc, 1.2 * sc, 1.1 * sc))
        elif species == "ornamental-hedge":
            green_crowns.append((px, py + 0.45 * sc, pz, 2.2 * sc, 0.9 * sc, 1.2 * sc))
        elif species in ("purple-blossom", "bang-lang", "lagerstroemia"):
            trunks.append((px, py + 1.3 * sc, pz, 0.40 * sc, 2.6 * sc, 0.40 * sc))
            for dx, dy, dz, sz in ((0, 3.5, 0, 2.4), (-0.85, 3.0, 0.45, 1.7), (0.85, 3.1, -0.4, 1.7), (0.15, 4.0, 0.4, 1.5)):
                purple_crowns.append((px + dx * sc, py + dy * sc, pz + dz * sc, sz * sc, sz * 0.82 * sc, sz * sc))
        elif species in ("flowering-tree", "flamboyant", "crimson-blossom", "blossom-tree"):
            trunks.append((px, py + 1.35 * sc, pz, 0.42 * sc, 2.7 * sc, 0.42 * sc))
            for dx, dy, dz, sz in ((0, 3.7, 0, 2.6), (-0.95, 3.2, 0.5, 1.8), (0.95, 3.3, -0.45, 1.8), (0.2, 4.2, 0.5, 1.6)):
                blossom_crowns.append((px + dx * sc, py + dy * sc, pz + dz * sc, sz * sc, sz * 0.80 * sc, sz * sc))
        else:  # shade-broadleaf
            trunks.append((px, py + 1.3 * sc, pz, 0.42 * sc, 2.6 * sc, 0.42 * sc))
            for dx, dy, dz, sz in ((0, 3.6, 0, 2.4), (-0.9, 3.1, 0.5, 1.7), (0.9, 3.2, -0.4, 1.7), (0.2, 4.1, 0.5, 1.5)):
                green_crowns.append((px + dx * sc, py + dy * sc, pz + dz * sc, sz * sc, sz * 0.85 * sc, sz * sc))
    return trunks, green_crowns, blossom_crowns, purple_crowns


def _build_tree_boxes(trees: list[dict]) -> tuple[list, list]:
    trunks, green_crowns, blossom_crowns, purple_crowns = _build_tree_layers(trees)
    return trunks, green_crowns + blossom_crowns + purple_crowns


def _build_floor_shell_boxes(cx: float, cz: float, w: float, d: float, base_m: float, height_m: float) -> tuple[list, list]:
    """Tạo (hộp mặt dựng ngoài + gờ viền, hộp sàn trên top_slab) cho FLOOR__."""
    wall_t = 0.28
    slab_top = base_m + height_m - 0.18
    slab_h = max(0.25, height_m - 0.18)
    slab_box = (cx, base_m + slab_h / 2.0, cz, w - wall_t * 2, slab_h, d - wall_t * 2)
    cy_full = base_m + height_m / 2.0
    rim_y = base_m + height_m - 0.09
    rim_over = 0.14
    facade_boxes = [
        # 4 tường mặt dựng ngoài tầng
        (cx, cy_full, cz - d / 2.0 + wall_t / 2.0, w, height_m, wall_t),
        (cx, cy_full, cz + d / 2.0 - wall_t / 2.0, w, height_m, wall_t),
        (cx - w / 2.0 + wall_t / 2.0, cy_full, cz, wall_t, height_m, d - wall_t * 2),
        (cx + w / 2.0 - wall_t / 2.0, cy_full, cz, wall_t, height_m, d - wall_t * 2),
        # Gờ viền bao cánh trên mép cắt tầng
        (cx, rim_y, cz - d / 2.0 - rim_over / 2.0, w + rim_over * 2, 0.18, rim_over),
        (cx, rim_y, cz + d / 2.0 + rim_over / 2.0, w + rim_over * 2, 0.18, rim_over),
        (cx - w / 2.0 - rim_over / 2.0, rim_y, cz, rim_over, 0.18, d),
        (cx + w / 2.0 + rim_over / 2.0, rim_y, cz, rim_over, 0.18, d),
    ]
    return facade_boxes, [slab_box]


def _default_behavior_skeleton(cfg: dict, with_preview_media: bool = False) -> dict:
    slug = cfg["slug"]
    origin = cfg["origin_geo"]
    typology = cfg["typology"]
    meta_kind = cfg.get("meta_kind", "production")
    bounds = cfg.get("bounds_m") or {"min_x": -160.0, "max_x": 160.0, "min_z": -140.0, "max_z": 140.0}
    lat, lng = float(origin["lat"]), float(origin["lng"])
    parcel_poly_m = cfg.get("parcel_polygon_m")
    if isinstance(parcel_poly_m, list) and len(parcel_poly_m) >= 3:
        p_xs = [float(p[0]) for p in parcel_poly_m]
        p_zs = [float(p[1]) for p in parcel_poly_m]
        parcel = cfg.get("parcel_polygon_lnglat") or [xz_to_lnglat(float(p[0]), float(p[1]), origin) for p in parcel_poly_m]
        g_min_x, g_max_x = min(p_xs), max(p_xs)
        g_min_z, g_max_z = min(p_zs), max(p_zs)
        default_cam_cx = round(sum(p_xs) / len(p_xs), 2)
        default_cam_cz = round(sum(p_zs) / len(p_zs), 2)
    else:
        parcel = cfg.get("parcel_polygon_lnglat") or [
            xz_to_lnglat(bounds["min_x"] * 0.75, bounds["max_z"] * 0.75, origin),
            xz_to_lnglat(bounds["max_x"] * 0.75, bounds["max_z"] * 0.75, origin),
            xz_to_lnglat(bounds["max_x"] * 0.75, bounds["min_z"] * 0.75, origin),
            xz_to_lnglat(bounds["min_x"] * 0.75, bounds["min_z"] * 0.75, origin),
        ]
        g_min_x, g_max_x = float(bounds["min_x"]), float(bounds["max_x"])
        g_min_z, g_max_z = float(bounds["min_z"]), float(bounds["max_z"])
        default_cam_cx, default_cam_cz = 0.0, 0.0
    ground_uv_corners_m = cfg.get("ground_uv_corners_m")
    if isinstance(ground_uv_corners_m, list) and len(ground_uv_corners_m) == 4:
        u_xs = [float(p[0]) for p in ground_uv_corners_m]
        u_zs = [float(p[1]) for p in ground_uv_corners_m]
        g_min_x, g_max_x = min(u_xs), max(u_xs)
        g_min_z, g_max_z = min(u_zs), max(u_zs)
    cam_center = cfg.get("camera_center_m") or [default_cam_cx, default_cam_cz]
    pcx, pcz = round(float(cam_center[0]), 2), round(float(cam_center[1]), 2)
    # Đảm bảo thứ tự NW, NE, SE, SW khớp corners_m của DECOR__ground
    ground_corners = [
        xz_to_lnglat(g_min_x, g_min_z, origin),
        xz_to_lnglat(g_max_x, g_min_z, origin),
        xz_to_lnglat(g_max_x, g_max_z, origin),
        xz_to_lnglat(g_min_x, g_max_z, origin),
    ]
    has_ctx = cfg.get("include_context", True)
    span_cfg = max(g_max_x - g_min_x, g_max_z - g_min_z, 220.0)
    cam_y = max(170.0, round(span_cfg * 0.52, 1))
    cam_z = max(250.0, round(span_cfg * 0.72, 1))
    cam_off = cfg.get("camera_initial_offset_m") or [0.0, cam_y, cam_z]
    max_dist_m = max(1800, int(round(max(float(bounds["max_x"]) - float(bounds["min_x"]), float(bounds["max_z"]) - float(bounds["min_z"])) * 5.0)))
    collapse_dist_m = max(1400, int(round(span_cfg * 3.8)))
    map_cam_ll = xz_to_lnglat(pcx, pcz, origin)
    behavior = {
        "schema_version": "1.1",
        "project_ref": {
            "slug": slug,
            "name": cfg.get("name") or slug,
            "developer": cfg.get("developer") or "PropTech",
        },
        "origin_geo": {
            "lat": lat,
            "lng": lng,
            "timezone": origin.get("timezone") or "Asia/Ho_Chi_Minh",
        },
        "assets": {
            "project": {"path": "project.glb", "sha256": "0" * 64, "bytes": 1, "triangles": 0},
            "context": {"path": "context.glb", "sha256": "0" * 64, "bytes": 1, "triangles": 0} if has_ctx else None,
            "ground": {"map": None, "satellite": None},
        },
        "camera": {
            "initial": _make_camera_pose([pcx + float(cam_off[0]), float(cam_off[1]), pcz + float(cam_off[2])], [pcx, 0.0, pcz], fov_deg=45.0, duration_ms=0),
            "constraints": {
                "min_pitch_deg": 10,
                "max_pitch_deg": 80,
                "min_distance_m": 25,
                "max_distance_m": max_dist_m,
                "bounds_m": bounds,
            },
            "north_bearing_deg": 0,
            "auto_rotate": {"enabled_default": False, "deg_per_s": 4, "center_m": [pcx, 20.0, pcz]},
            "collapse_distance_m": collapse_dist_m,
            "collapse_pin_m": [pcx, 40.0, pcz],
            "mode_2d_pitch_deg": 0,
        },
        "typology": typology,
        "units": [],
        "sun": {
            "modes": ["realtime", "day", "night"],
            "default_mode": "day",
            "playback_speed": 1.0,
            "season_presets": [
                {"key": "today", "label": "Hôm nay", "month": None, "day": None},
                {"key": "summer", "label": "Hè 21/6", "month": 6, "day": 21},
                {"key": "winter", "label": "Đông 21/12", "month": 12, "day": 21},
            ],
            "sun_arc": {"enabled_default": True, "hour_marks": [6, 9, 12, 15, 18]},
        },
        "amenities": {
            "camera": _make_camera_pose([pcx, 140.0, pcz + 140.0], [pcx, 0.0, pcz], fov_deg=45.0, duration_ms=900),
            "items": [],
        },
        "connectivity": {
            "camera": _make_camera_pose([pcx, 320.0, pcz + 320.0], [pcx, 0.0, pcz], fov_deg=50.0, duration_ms=900),
            "rings_km": [1, 3, 5, 10],
            "groups": cfg.get("connectivity_groups") or [
                {
                    "key": "transport",
                    "label": "Giao thông",
                    "points": [
                        {"key": "tr1", "label": "Trục kết nối trung tâm", "lat": round(lat + 0.005, 6), "lng": round(lng + 0.005, 6), "priority": 1}
                    ],
                }
            ],
            "travel_modes": ["car", "motorbike", "walk"],
            "tour": {"enabled": False, "order": []},
        },
        "quality_tiers": {
            "high": {"load_context": bool(has_ctx), "shadows": True, "max_pixel_ratio": 2.0, "antialias": True, "max_texture_px": 2048, "fallback_2d_when_no_gpu": False},
            "medium": {"load_context": bool(has_ctx), "shadows": True, "max_pixel_ratio": 1.5, "antialias": True, "max_texture_px": 1024, "fallback_2d_when_no_gpu": False},
            "low": {"load_context": False, "shadows": False, "max_pixel_ratio": 1.0, "antialias": False, "max_texture_px": 512, "fallback_2d_when_no_gpu": True},
        },
        "live_data": {
            "match_rule": "normalize_unit_code",
            "color_modes": ["available_only", "all_statuses"],
            "default_color_mode": "available_only",
            "refresh_s": 15,
            "unmatched_label": "Chưa mở bán",
        },
        "share": {"unit_query_param": "can"},
        "map_base": {
            "style_url": "https://tiles.openfreemap.org/styles/liberty",
            "parcel_polygon_lnglat": parcel,
            "ground_corners_lnglat": ground_corners,
            "map_camera": {
                "center_lnglat": map_cam_ll,
                "zoom": float(cfg.get("map_zoom", 16.4)),
                "pitch": 60,
                "bearing": float(cfg.get("map_bearing", -20)),
            },
        },
        "meta": {
            "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "generator": "proptech-3d-bundle/generate_bundle.py",
            "source_images": cfg.get("source_images") or [],
            "kind": meta_kind,
        },
    }
    if isinstance(cfg.get("render_style"), dict):
        behavior["render_style"] = dict(cfg["render_style"])

    if typology in ("highrise", "mixed"):
        b_out = []
        for bi, b in enumerate(cfg.get("buildings", [])):
            bkey = b["key"]
            bnode = f"BLDG__{safe_node_id(bkey)}"
            cx, cz = b.get("center_m", [(-40.0 + bi * 80.0), 0.0])
            tw_cfg = float(b.get("width_m", TOWER_W))
            td_cfg = float(b.get("depth_m", TOWER_D))
            raw_bldg_poly = b.get("footprint_xz_m") or b.get("polygon_m")
            bldg_footprint_world: list[list[float]] | None = None
            if isinstance(raw_bldg_poly, list) and len(raw_bldg_poly) >= 3:
                if b.get("footprint_xz_m"):
                    bldg_footprint_world = [[round(float(p[0]), 3), round(float(p[1]), 3)] for p in raw_bldg_poly]
                else:
                    bldg_footprint_world = [[round(cx + float(p[0]), 3), round(cz + float(p[1]), 3)] for p in raw_bldg_poly]
            floors_out = []
            for f in b.get("floors", []):
                fkey = f["key"]
                fl_entry = {
                    "key": fkey,
                    "label": f.get("label") or fkey,
                    "node": f"FLOOR__{safe_node_id(bkey)}__{safe_node_id(fkey)}",
                    "base_m": float(f["base_m"]),
                    "height_m": float(f["height_m"]),
                }
                if with_preview_media:
                    fl_entry["layout_image"] = f.get("layout_image") or f"layouts/{safe_node_id(bkey)}-{safe_node_id(fkey)}.png"
                floors_out.append(fl_entry)
            all_floor_keys = [fl["key"] for fl in floors_out]
            axes_raw = b.get("axes", [])
            n_axes = len(axes_raw)
            axes_out = []
            for ai, ax in enumerate(axes_raw):
                akey = ax["key"]
                poly_world_cfg = ax.get("footprint_xz_m")
                poly_rel = ax.get("polygon_m")
                if isinstance(poly_world_cfg, list) and len(poly_world_cfg) >= 3:
                    fp_world = [[round(float(p[0]), 3), round(float(p[1]), 3)] for p in poly_world_cfg]
                    ax_x = sum(p[0] for p in fp_world) / len(fp_world)
                    ax_z = sum(p[1] for p in fp_world) / len(fp_world)
                elif isinstance(poly_rel, list) and len(poly_rel) >= 3:
                    fp_world = [[round(cx + float(p[0]), 3), round(cz + float(p[1]), 3)] for p in poly_rel]
                    ax_x = sum(p[0] for p in fp_world) / len(fp_world)
                    ax_z = sum(p[1] for p in fp_world) / len(fp_world)
                elif n_axes <= 4:
                    qx, qz = QUADRANT[ai % 4]
                    ux = cx + qx * (tw_cfg / 2.0 - UNIT_W / 2.0 - 1.5)
                    uz = cz + qz * (td_cfg / 2.0 - UNIT_W / 2.0 - 1.5)
                    fp_world = [
                        [round(ux - UNIT_W / 2.0, 3), round(uz - UNIT_W / 2.0, 3)],
                        [round(ux + UNIT_W / 2.0, 3), round(uz - UNIT_W / 2.0, 3)],
                        [round(ux + UNIT_W / 2.0, 3), round(uz + UNIT_W / 2.0, 3)],
                        [round(ux - UNIT_W / 2.0, 3), round(uz + UNIT_W / 2.0, 3)],
                    ]
                    ax_x = cx + qx * (tw_cfg / 2 - 1.5)
                    ax_z = cz + qz * (td_cfg / 2 - 1.5)
                else:
                    cols_ax = max(1, math.ceil(n_axes / 2.0))
                    row_idx = 0 if ai < cols_ax else 1
                    col_idx = ai if row_idx == 0 else (ai - cols_ax)
                    usable_w = max(8.0, tw_cfg - 2.4)
                    cell_w = usable_w / cols_ax
                    half_cw = max(0.8, cell_w / 2.0 - 0.18)
                    corridor_half = 1.4
                    wing_d = max(3.0, td_cfg / 2.0 - corridor_half - 1.0)
                    ux = cx - usable_w / 2.0 + (col_idx + 0.5) * cell_w
                    uz = (cz - corridor_half - wing_d / 2.0) if row_idx == 0 else (cz + corridor_half + wing_d / 2.0)
                    half_cd = max(0.8, wing_d / 2.0 - 0.18)
                    fp_world = [
                        [round(ux - half_cw, 3), round(uz - half_cd, 3)],
                        [round(ux + half_cw, 3), round(uz - half_cd, 3)],
                        [round(ux + half_cw, 3), round(uz + half_cd, 3)],
                        [round(ux - half_cw, 3), round(uz + half_cd, 3)],
                    ]
                    ax_x = ux
                    ax_z = uz + (-half_cd if row_idx == 0 else half_cd)
                ax_floor_keys = [str(k) for k in ax["floor_keys"]] if isinstance(ax.get("floor_keys"), list) and ax["floor_keys"] else list(all_floor_keys)
                ax_entry = {
                    "key": akey,
                    "label": ax.get("label") or f"Trục {akey}",
                    "view_anchor": {
                        "anchor_xz_m": [round(ax_x, 3), round(ax_z, 3)],
                        "look_direction_deg": float(ax.get("look_direction_deg", (0.0 if ai < max(1, math.ceil(n_axes / 2.0)) else 180.0) if n_axes > 4 else ((ai * 90 + 45) % 360))),
                        "eye_height_m": 1.6,
                        "fov_deg": 70,
                        "pitch_range_deg": [-35, 25],
                    },
                    "footprint_xz_m": fp_world,
                    "floor_keys": ax_floor_keys,
                }
                axes_out.append(ax_entry)
            top_m = max((fl["base_m"] + fl["height_m"] for fl in floors_out), default=20.0)
            b_entry = {
                "key": bkey,
                "label": b.get("label") or bkey,
                "node": bnode,
                "floors": floors_out,
                "axes": axes_out,
                "focus_camera": b.get("focus_camera") or _make_camera_pose([cx, 90.0, cz + 140.0], [cx, top_m / 2.0, cz], fov_deg=45.0, duration_ms=1200),
                "label_anchor_m": [round(cx, 3), round(top_m + 3.0, 3), round(cz, 3)],
            }
            if bldg_footprint_world:
                b_entry["footprint_xz_m"] = bldg_footprint_world
            b_out.append(b_entry)
            explicit_b_units = b.get("units") if isinstance(b.get("units"), list) and b.get("units") else None
            fl_by_key = {fl["key"]: fl for fl in floors_out}
            if explicit_b_units:
                for u in explicit_b_units:
                    ucode = str(u["unit_code"]).strip().upper()
                    fl_k = str(u["floor"])
                    ax_k = str(u["axis"])
                    fl_obj = fl_by_key.get(fl_k)
                    unit_entry = {
                        "unit_code": ucode,
                        "node": f"UNIT__{safe_node_id(ucode)}",
                        "kind": "apartment",
                        "building": bkey,
                        "floor": fl_k,
                        "axis": ax_k,
                        "pick_aabb_m": [[0, 0, 0], [1, 1, 1]],
                        "vr360_path": None,
                    }
                    if with_preview_media and fl_obj and fl_obj.get("layout_image"):
                        unit_entry["layout"] = {"image": fl_obj["layout_image"], "bbox_norm": [0.1, 0.1, 0.35, 0.35]}
                    behavior["units"].append(unit_entry)
            else:
                for fl in floors_out:
                    for ax in axes_out:
                        if ax.get("floor_keys") and fl["key"] not in ax["floor_keys"]:
                            continue
                        ucode = f"{bkey}-{fl['key']}-{ax['key']}".upper()
                        unit_entry = {
                            "unit_code": ucode,
                            "node": f"UNIT__{safe_node_id(ucode)}",
                            "kind": "apartment",
                            "building": bkey,
                            "floor": fl["key"],
                            "axis": ax["key"],
                            "pick_aabb_m": [[0, 0, 0], [1, 1, 1]],
                            "vr360_path": None,
                        }
                        if with_preview_media and fl.get("layout_image"):
                            unit_entry["layout"] = {"image": fl["layout_image"], "bbox_norm": [0.1, 0.1, 0.35, 0.35]}
                        behavior["units"].append(unit_entry)
        behavior["buildings"] = b_out

    if typology in ("lowrise", "mixed"):
        z_out = []
        cam_c = cfg.get("camera_center_m") or [0.0, 0.0]
        pcx_z, pcz_z = float(cam_c[0]), float(cam_c[1])
        for zi, z in enumerate(cfg.get("zones", [])):
            zkey = z["key"]
            cx, cz = z.get("center_m", [(-50.0 + zi * 100.0), 0.0])
            limg = (z.get("layout_image") or f"layouts/{safe_node_id(zkey)}-grid.png") if with_preview_media else None
            vx_c, vz_c = pcx_z - float(cx), pcz_z - float(cz)
            vlen_c = math.hypot(vx_c, vz_c)
            if vlen_c > 5.0:
                cam_ex = round(float(cx) + (vx_c / vlen_c) * 46.0, 3)
                cam_ez = round(float(cz) + (vz_c / vlen_c) * 46.0, 3)
            else:
                cam_ex, cam_ez = round(float(cx), 3), round(float(cz) + 64.0, 3)
            max_z_h = max((float((u.get("size_m") or [0, 0, 12.0])[2]) for u in z.get("units", [])), default=12.0)
            z_entry = {
                "key": zkey,
                "label": z.get("label") or zkey,
                "node": f"ZONE__{safe_node_id(zkey)}",
                "focus_camera": _make_camera_pose([cam_ex, round(max(44.0, max_z_h + 30.0), 3), cam_ez], [round(float(cx), 3), round(max_z_h * 0.35, 3), round(float(cz), 3)], fov_deg=45.0, duration_ms=1100),
                "label_anchor_m": [round(float(cx), 3), round(max(14.0, max_z_h + 3.5), 3), round(float(cz), 3)],
            }
            if limg:
                z_entry["layout_image"] = limg
            z_out.append(z_entry)
            for u in z.get("units", []):
                ucode = str(u["unit_code"]).strip().upper()
                u_entry = {
                    "unit_code": ucode,
                    "node": f"UNIT__{safe_node_id(ucode)}",
                    "kind": u.get("kind") or "townhouse",
                    "zone": zkey,
                    "pick_aabb_m": [[0, 0, 0], [1, 1, 1]],
                    "vr360_path": None,
                }
                if limg:
                    u_entry["layout"] = {"image": limg, "bbox_norm": [0.1, 0.1, 0.25, 0.25]}
                behavior["units"].append(u_entry)
        behavior["zones"] = z_out

    valid_amenity_kinds = {"school-campus", "sport-courts", "kids-playground", "park-plaza", "resort-pool", "lobby", "clubhouse", "dome", "other"}
    for idx, am in enumerate(cfg.get("amenities", [])):
        akey = am["key"]
        pos = [round(float(v), 3) for v in am.get("position_m", [0.0, 0.0, 0.0])]
        am_entry = {
            "key": akey,
            "label": am.get("label") or akey,
            "position_m": pos,
            "order": int(am.get("order", idx + 1)),
            "priority": int(am.get("priority", 1)),
            "description": am.get("description") or am.get("label") or akey,
            "focus_camera": am.get("focus_camera") or _make_camera_pose(
                [pos[0] + 24.0, pos[1] + 28.0, pos[2] + 32.0],
                [pos[0], pos[1] + 1.5, pos[2]],
                fov_deg=45.0,
                duration_ms=900,
            ),
        }
        if am.get("icon"):
            am_entry["icon"] = str(am["icon"])
        if am.get("kind") in valid_amenity_kinds:
            am_entry["kind"] = am["kind"]
        am_aabb = _boxes_aabb(_build_amenity_boxes_for_item(am))
        if am_aabb:
            am_entry["pick_aabb_m"] = am_aabb
        if with_preview_media:
            am_entry["image"] = am.get("image") or f"amenities/{safe_node_id(akey)}.png"
        behavior["amenities"]["items"].append(am_entry)
    return behavior


def _build_project_from_behavior(behavior: dict, out_dir: str, cfg: dict | None = None) -> dict:
    gb = RichGlbBuilder()
    is_example = (behavior.get("meta") or {}).get("kind") == "example"
    tex_px = 128 if is_example else 512
    hf_global = _highrise_facade_cfg(cfg, {})
    fac_w, fac_h = (256, 128) if is_example else ((1024, 1024) if hf_global else (1024, 512))
    arch_style = (cfg or {}).get("architecture_style") if isinstance(cfg, dict) else None
    g_img_path = (cfg or {}).get("ground_plan_image") if isinstance(cfg, dict) else None
    ground_cut_by_alpha = False
    if isinstance(g_img_path, str) and os.path.isfile(g_img_path):
        with open(g_img_path, "rb") as gfh:
            g_bytes = gfh.read()
        ground_cut_by_alpha = _image_blob_has_transparency(g_bytes)
        t_ground = gb.image(*_opaque_image_blob(g_bytes))
    else:
        t_ground = gb.image(_rgba_png(make_clean_png(min(256, tex_px), min(256, tex_px), "ground")), "image/png")
    needs_facade = bool(behavior.get("buildings"))
    needs_atlas = bool(behavior.get("zones")) or bool(isinstance(cfg, dict) and (cfg.get("decor_houses_m") or cfg.get("decor_buildings_m")))
    t_facade = t_facade_mr = t_facade_nm = t_facade_em = None
    t_atlas = t_atlas_mr = t_atlas_nm = t_atlas_em = None
    if needs_facade:
        fac_tile_bays = max(1, int(hf_global.get("tile_bays") or 4)) if hf_global else 8
        fac_tile_floors = max(1, int(hf_global.get("tile_floors") or 4)) if hf_global else 8
        t_facade, t_facade_mr, t_facade_nm, t_facade_em = _pbr_texture_set(
            gb, make_clean_png(fac_w, fac_h, "facade", arch_style=arch_style, facade_bays=fac_tile_bays, facade_floors=fac_tile_floors), None,
        )
    if needs_atlas:
        t_atlas, t_atlas_mr, t_atlas_nm, t_atlas_em = _pbr_texture_set(gb, make_clean_png(tex_px, tex_px, "arch_atlas", arch_style=arch_style), ATLAS_REGION_RECIPES)
    fp_default_path = (cfg or {}).get("floor_plan_image") if isinstance(cfg, dict) else None
    fp_by_floor_cfg = (cfg or {}).get("floor_plan_by_floor") if isinstance(cfg, dict) and isinstance((cfg or {}).get("floor_plan_by_floor"), dict) else {}
    fp_uv_fn = _make_floor_plan_uv_fn((cfg or {}).get("floor_plan_uv") if isinstance(cfg, dict) else None)
    fp_tex_cache: dict[str, int] = {}
    if isinstance(fp_default_path, str) and os.path.isfile(fp_default_path):
        t_layout = gb.image(*_load_floor_plan_blob(fp_default_path))
        fp_tex_cache[os.path.abspath(fp_default_path)] = t_layout
    else:
        t_layout = gb.image(*_opaque_image_blob(make_clean_png(128, 128, "layout")))
    t_leaf = gb.image(material_recipes.encode_png(96, 96, material_recipes.leaf_card_rgba(96), 4), "image/png")

    m_ground = gb.material([1.0, 1.0, 1.0, 1.0], roughness=0.94, texture=t_ground, alpha_mask=ground_cut_by_alpha)
    m_sidewalk = gb.material([0.78, 0.76, 0.72, 1.0], roughness=0.88)
    m_road = gb.material([0.27, 0.29, 0.32, 1.0], roughness=0.9)
    m_shell = gb.material([0.98, 0.98, 1.0, 1.0], roughness=1.0, texture=t_facade, mr_texture=t_facade_mr, normal_texture=t_facade_nm, emissive_texture=t_facade_em) if needs_facade else None
    m_floor_ext = gb.material([0.92, 0.90, 0.86, 1.0], roughness=0.58, texture=t_facade) if needs_facade else None
    m_floor_slab = gb.material([1.0, 1.0, 1.0, 1.0], roughness=0.90, texture=t_layout)
    floor_slab_mats: dict[str, int] = {}
    fp_mat_cache: dict[int, int] = {t_layout: m_floor_slab}
    for fk_raw, fp_p in fp_by_floor_cfg.items():
        if not isinstance(fp_p, str) or not os.path.isfile(fp_p):
            continue
        abs_p = os.path.abspath(fp_p)
        t_fp = fp_tex_cache.get(abs_p)
        if t_fp is None:
            t_fp = gb.image(*_load_floor_plan_blob(abs_p))
            fp_tex_cache[abs_p] = t_fp
        m_fp = fp_mat_cache.get(t_fp)
        if m_fp is None:
            m_fp = gb.material([1.0, 1.0, 1.0, 1.0], roughness=0.90, texture=t_fp)
            fp_mat_cache[t_fp] = m_fp
        floor_slab_mats[str(fk_raw).strip().upper()] = m_fp
    m_unit = gb.material([0.20, 0.60, 0.95, 0.58], roughness=0.35, double_sided=True)
    m_house_atlas = gb.material([1.0, 1.0, 1.0, 1.0], roughness=1.0, texture=t_atlas, mr_texture=t_atlas_mr, normal_texture=t_atlas_nm, emissive_texture=t_atlas_em) if needs_atlas else None
    m_am_struct = gb.material([0.95, 0.94, 0.91, 1.0], roughness=0.56)
    m_am_water = gb.material([0.36, 0.72, 0.90, 0.78], roughness=0.14)
    m_am_accent = gb.material([0.30, 0.64, 0.42, 1.0], roughness=0.78)
    m_plaza = gb.material([0.89, 0.84, 0.75, 1.0], roughness=0.84)
    m_trunk = gb.material([0.42, 0.30, 0.20, 1.0], roughness=0.9)
    m_crown = gb.material([1.0, 1.0, 1.0, 1.0], roughness=0.85, texture=t_leaf, alpha_mask=True, double_sided=True)

    bounds = behavior["camera"]["constraints"]["bounds_m"]
    gw = bounds["max_x"] - bounds["min_x"]
    gd = bounds["max_z"] - bounds["min_z"]
    gcx = (bounds["min_x"] + bounds["max_x"]) / 2.0
    gcz = (bounds["min_z"] + bounds["max_z"]) / 2.0
    ground_uv_corners = cfg.get("ground_uv_corners_m") if isinstance(cfg, dict) else None
    parcel_poly_m = cfg.get("parcel_polygon_m") if isinstance(cfg, dict) else None
    if isinstance(ground_uv_corners, list) and len(ground_uv_corners) == 4:
        gb.node_raw_multi_prim(
            "DECOR__ground",
            [(gb.quad_plate_to_mesh_data([(float(p[0]), float(p[1])) for p in ground_uv_corners], -0.18, 0.02), m_ground)],
        )
    elif isinstance(parcel_poly_m, list) and len(parcel_poly_m) >= 3:
        gpoly = [(float(p[0]), float(p[1])) for p in parcel_poly_m]
        gb.node_raw_multi_prim(
            "DECOR__ground",
            [(gb.polygon_prism_to_mesh_data(gpoly, -0.18, -0.02, uv_scale=(6.0, 6.0)), m_ground)],
        )
    else:
        gb.node_boxes_uv("DECOR__ground", [(gcx, -0.1, gcz, gw, 0.2, gd)], m_ground, uv_scale=(6.0, 6.0))

    use_ground_plan_roads = bool((cfg or {}).get("use_ground_plan_roads", False))
    road_boxes: list[tuple] = []
    if not use_ground_plan_roads:
        if isinstance(cfg, dict) and isinstance(cfg.get("road_segments_m"), list):
            for seg in cfg["road_segments_m"]:
                if isinstance(seg, dict):
                    pts = seg.get("points_m") or []
                    rw = float(seg.get("width_m", 8.5))
                    for i in range(len(pts) - 1):
                        road_boxes.append(_road_segment_to_box(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], rw, y=0.028, h=0.036))
                elif isinstance(seg, (list, tuple)) and len(seg) >= 2:
                    p0, p1 = seg[0], seg[1]
                    rw = float(seg[2]) if len(seg) >= 3 else 8.5
                    road_boxes.append(_road_segment_to_box(p0[0], p0[1], p1[0], p1[1], rw, y=0.028, h=0.036))
        if isinstance(cfg, dict) and isinstance(cfg.get("road_boxes_m"), list) and cfg.get("road_boxes_m"):
            road_boxes.extend(tuple(float(v) for v in rb) for rb in cfg["road_boxes_m"])
        if not road_boxes and not (isinstance(cfg, dict) and cfg.get("ground_plan_image")):
            cross_cx, cross_cz, cross_w, cross_d = 0.0, 0.0, gw * 0.85, gd * 0.85
            if isinstance(ground_uv_corners, list) and len(ground_uv_corners) == 4:
                g_xs = [float(p[0]) for p in ground_uv_corners]
                g_zs = [float(p[1]) for p in ground_uv_corners]
                cross_cx, cross_cz = (min(g_xs) + max(g_xs)) / 2.0, (min(g_zs) + max(g_zs)) / 2.0
                cross_w, cross_d = (max(g_xs) - min(g_xs)) * 0.85, (max(g_zs) - min(g_zs)) * 0.85
            road_boxes = [
                (cross_cx, 0.028, cross_cz, cross_w, 0.036, 8.0),
                (cross_cx, 0.028, cross_cz, 8.0, 0.036, cross_d),
            ]
    sidewalk_boxes: list[tuple] = []
    for rb in road_boxes:
        rcx, _, rcz, rsx, _, rsz = float(rb[0]), float(rb[1]), float(rb[2]), float(rb[3]), float(rb[4]), float(rb[5])
        ryaw = float(rb[6]) if len(rb) >= 7 else 0.0
        sw_w = rsx + (0.6 if rsx >= rsz else 2.8)
        sw_d = rsz + (2.8 if rsx >= rsz else 0.6)
        sidewalk_boxes.append((rcx, 0.012, rcz, sw_w, 0.024, sw_d, ryaw) if abs(ryaw) > 1e-6 else (rcx, 0.012, rcz, sw_w, 0.024, sw_d))
    plaza_boxes: list[tuple] = []
    if isinstance(cfg, dict) and isinstance(cfg.get("plaza_paving_m"), list):
        for pp in cfg["plaza_paving_m"]:
            if not isinstance(pp, dict):
                continue
            if pp.get("points_m"):
                pts = pp["points_m"]
                pw = float(pp.get("width_m", 10.0))
                for i in range(len(pts) - 1):
                    plaza_boxes.append(_road_segment_to_box(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], pw, y=0.056, h=0.032))
            elif pp.get("circle_m") and len(pp["circle_m"]) >= 3:
                ccx, ccz, crad = float(pp["circle_m"][0]), float(pp["circle_m"][1]), float(pp["circle_m"][2])
                side_c = crad * 1.82
                for ang_c in (0.0, 30.0, 60.0):
                    plaza_boxes.append((ccx, 0.068, ccz, side_c, 0.036, side_c * 0.54, ang_c))
                    plaza_boxes.append((ccx, 0.068, ccz, side_c * 0.54, 0.036, side_c, ang_c))
            elif pp.get("center_m") and pp.get("size_m"):
                ccx, ccz = float(pp["center_m"][0]), float(pp["center_m"][1])
                csx, csz = float(pp["size_m"][0]), float(pp["size_m"][1])
                cyaw = float(pp.get("yaw_deg", 0.0))
                plaza_boxes.append((ccx, 0.058, ccz, csx, 0.034, csz, cyaw) if abs(cyaw) > 1e-6 else (ccx, 0.058, ccz, csx, 0.034, csz))
    road_parts = []
    if sidewalk_boxes:
        road_parts.append((sidewalk_boxes, m_sidewalk, (1, 1), None))
    if road_boxes:
        road_parts.append((road_boxes, m_road, (1, 1), None))
    if plaza_boxes:
        road_parts.append((plaza_boxes, m_plaza, (1, 1), None))
    if road_parts:
        gb.node_multi_prim("DECOR__internal_road", road_parts)

    contiguous_all = bool((cfg or {}).get("contiguous_rows", False))
    slate_cap_all = bool((arch_style or {}).get("mansard_slate_cap", False))
    decor_chunks: list[tuple[list, list, list, list]] = []
    if isinstance(cfg, dict) and isinstance(cfg.get("decor_houses_m"), list):
        for dh in cfg["decor_houses_m"]:
            if not isinstance(dh, dict) or not dh.get("center_m") or not dh.get("size_m"):
                continue
            dhx, dhz = float(dh["center_m"][0]), float(dh["center_m"][1])
            dlw, dld, dlh = [float(v) for v in dh["size_m"]]
            dyaw = float(dh.get("yaw_deg", 0.0))
            dk = str(dh.get("kind") or "shophouse")
            decor_chunks.extend(_build_detailed_house_mesh(
                gb, dhx, dhz, dlw, dld, dlh, dyaw, dk,
                contiguous=bool(dh.get("contiguous", contiguous_all)),
                corner=bool(dh.get("corner", False)),
                slate_cap=slate_cap_all,
            ))
    if isinstance(cfg, dict) and isinstance(cfg.get("decor_buildings_m"), list) and cfg["decor_buildings_m"]:
        for db in cfg["decor_buildings_m"]:
            dcx, dcy, dcz, dsx, dsy, dsz = float(db[0]), float(db[1]), float(db[2]), float(db[3]), float(db[4]), float(db[5])
            dyaw = float(db[6]) if len(db) >= 7 else 0.0
            if dsy <= 4.5:
                decor_chunks.append(gb.boxes_uv_rect_to_mesh_data([(dcx, dcy, dcz, dsx, dsy, dsz, dyaw)], UV_STONE_TRIM))
                decor_chunks.append(gb.boxes_uv_rect_to_mesh_data([(dcx, dsy + 0.35, dcz, dsx * 0.55, 0.7, dsz * 0.55, dyaw)], UV_STONE_TRIM))
            else:
                long_x = dsx >= dsz
                bar_len = dsx if long_x else dsz
                bar_dep = dsz if long_x else dsx
                eff_yaw = dyaw if long_x else (dyaw + 90.0)
                n_sub = max(1, int(round(bar_len / 6.8)))
                sub_gap = 0.0 if contiguous_all else 0.45
                sub_w = (bar_len - max(0, n_sub - 1) * sub_gap) / float(n_sub)
                rad_e = math.radians(eff_yaw)
                tx_d, tz_d = math.cos(rad_e), math.sin(rad_e)
                nx_d, nz_d = -tz_d, tx_d
                dk = "shophouse" if dsy >= 14.0 else "townhouse"
                if bar_dep >= 24.0:
                    row_dep = (bar_dep - 2.4) / 2.0
                    for row_s in (-0.5, 0.5):
                        r_off = row_s * (row_dep + 2.4)
                        for si in range(n_sub):
                            off = -bar_len / 2.0 + sub_w / 2.0 + si * (sub_w + sub_gap)
                            decor_chunks.extend(_build_detailed_house_mesh(
                                gb, dcx + off * tx_d + r_off * nx_d, dcz + off * tz_d + r_off * nz_d,
                                sub_w, row_dep + 0.4, dsy, eff_yaw, dk, contiguous=contiguous_all, slate_cap=slate_cap_all,
                            ))
                else:
                    for si in range(n_sub):
                        off = -bar_len / 2.0 + sub_w / 2.0 + si * (sub_w + sub_gap)
                        decor_chunks.extend(_build_detailed_house_mesh(
                            gb, dcx + off * tx_d, dcz + off * tz_d, sub_w, bar_dep + 0.4, dsy, eff_yaw, dk, contiguous=contiguous_all, slate_cap=slate_cap_all,
                        ))
    if decor_chunks:
        gb.node_raw_multi_prim("DECOR__site_mass", [(gb.merge_mesh_data(decor_chunks), m_house_atlas)], extras={"layer": "site_mass"})

    podium_blocks = (cfg or {}).get("podium_blocks_m") if isinstance(cfg, dict) and isinstance(cfg.get("podium_blocks_m"), list) else []
    if podium_blocks:
        pod_glass, pod_stone, pod_bronze, pod_ghost = _build_podium_block_parts(gb, podium_blocks)
        pod_parts = []
        if pod_stone:
            pod_parts.append((gb.merge_mesh_data(pod_stone), gb.material([0.92, 0.88, 0.81, 1.0], roughness=0.72)))
        if pod_bronze:
            pod_parts.append((gb.merge_mesh_data(pod_bronze), gb.material([0.49, 0.35, 0.23, 1.0], metallic=0.52, roughness=0.40)))
        if pod_glass:
            pod_parts.append((gb.merge_mesh_data(pod_glass), gb.material([0.70, 0.80, 0.88, 0.50], metallic=0.25, roughness=0.10, double_sided=True)))
        if pod_ghost:
            t_ghost = gb.image(_make_ghost_glass_png(256), "image/png")
            pod_parts.append((gb.merge_mesh_data(pod_ghost), gb.material([1.0, 1.0, 1.0, 0.88], metallic=0.12, roughness=0.24, texture=t_ghost, double_sided=True)))
        if pod_parts:
            gb.node_raw_multi_prim(
                "DECOR__podium_base",
                pod_parts,
                extras={"layer": "podium", "labels": [str(b.get("label") or b.get("key") or "") for b in podium_blocks if isinstance(b, dict)]},
            )

    core_cross = (hf_global or {}).get("core_cross_m") if isinstance(hf_global, dict) else None
    if isinstance(core_cross, dict) and isinstance(core_cross.get("center_xz_m"), list) and len(core_cross["center_xz_m"]) >= 2:
        ccx, ccz = float(core_cross["center_xz_m"][0]), float(core_cross["center_xz_m"][1])
        arm_l = float(core_cross.get("arm_len_m") or 24.0)
        arm_w = float(core_cross.get("arm_w_m") or 9.6)
        core_h = float(core_cross.get("height_m") or 120.0)
        cyaw = float(core_cross.get("yaw_deg", 45.0))
        core_stone_boxes = [
            (ccx, core_h / 2.0, ccz, arm_l, core_h, arm_w, cyaw),
            (ccx, core_h / 2.0, ccz, arm_w, core_h, arm_l, cyaw),
            (ccx, core_h + 1.35, ccz, 6.8, 2.7, 6.8, cyaw),
        ]
        core_bronze_boxes = [
            (ccx, core_h + 2.85, ccz, 7.5, 0.35, 7.5, cyaw),
            (ccx, core_h + 0.08, ccz, arm_l * 0.90, 0.14, 2.2, cyaw),
            (ccx, core_h + 0.08, ccz, 2.2, 0.14, arm_l * 0.90, cyaw),
        ]
        core_parts = [
            (gb.boxes_to_mesh_data(core_stone_boxes), gb.material([0.92, 0.89, 0.84, 1.0], roughness=0.76)),
            (gb.boxes_to_mesh_data(core_bronze_boxes), gb.material([0.49, 0.35, 0.23, 1.0], metallic=0.52, roughness=0.40)),
        ]
        mast_h = float(core_cross.get("mast_m") or 0.0)
        if mast_h > 0.0:
            core_parts.append((
                gb.cylinder_to_mesh_data(ccx, core_h + 3.0, core_h + 3.0 + mast_h, ccz, 0.24, 0.10, segs=8),
                gb.material([0.49, 0.35, 0.23, 1.0], metallic=0.52, roughness=0.40),
            ))
        gb.node_raw_multi_prim("DECOR__tower_core", core_parts, extras={"layer": "core"})

    amenity_src = (cfg or {}).get("amenities") or (behavior.get("amenities") or {}).get("items") or []
    land_water = (cfg or {}).get("landscape_water_m") if isinstance(cfg, dict) and isinstance(cfg.get("landscape_water_m"), list) else []
    if amenity_src or land_water:
        am_s_all, am_w_all, am_c_all = [], [], []
        am_s_raw, am_w_raw, am_c_raw = [], [], []
        life_s_all, life_c_all = [], []
        amenity_keys: list[str] = []
        for a_it in amenity_src:
            if a_it.get("kind") in LIFE_STATIC_KINDS:
                ls_b, lc_b = _build_life_static_boxes(a_it)
                life_s_all.extend(ls_b)
                life_c_all.extend(lc_b)
                continue
            if a_it.get("key"):
                amenity_keys.append(str(a_it["key"]))
            curved = _build_amenity_curved_meshes(gb, a_it)
            if curved is not None:
                cs, cw, cc = curved
                am_s_raw.extend(cs)
                am_w_raw.extend(cw)
                am_c_raw.extend(cc)
            else:
                sb_l, wb_l, cb_l = _build_amenity_layers_for_item(a_it)
                am_s_all.extend(sb_l)
                am_w_all.extend(wb_l)
                am_c_all.extend(cb_l)
        for lw_it in land_water:
            if not isinstance(lw_it, dict):
                continue
            if lw_it.get("points_m"):
                pts = lw_it["points_m"]
                ww = float(lw_it.get("width_m", 4.5))
                for i in range(len(pts) - 1):
                    am_s_all.append(_road_segment_to_box(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], ww + 1.4, y=0.09, h=0.10))
                    am_w_all.append(_road_segment_to_box(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], ww, y=0.14, h=0.09))
            elif lw_it.get("fountain_m") and len(lw_it["fountain_m"]) >= 3:
                fcx, fcz, fr = float(lw_it["fountain_m"][0]), float(lw_it["fountain_m"][1]), float(lw_it["fountain_m"][2])
                am_s_raw.append(gb.cylinder_to_mesh_data(fcx, 0.0, 0.44, fcz, fr * 1.05, fr * 1.0, segs=16))
                am_w_raw.append(gb.cylinder_to_mesh_data(fcx, 0.40, 0.56, fcz, fr * 0.88, fr * 0.88, segs=16))
                am_s_raw.append(gb.cylinder_to_mesh_data(fcx, 0.44, 1.55, fcz, fr * 0.34, fr * 0.24, segs=12))
                am_s_raw.append(gb.cylinder_to_mesh_data(fcx, 1.55, 3.20, fcz, fr * 0.14, fr * 0.08, segs=10))
        if am_s_all:
            am_s_raw.append(gb.boxes_to_mesh_data(am_s_all))
        if am_w_all:
            am_w_raw.append(gb.boxes_to_mesh_data(am_w_all))
        if am_c_all:
            am_c_raw.append(gb.boxes_to_mesh_data(am_c_all))
        am_parts = []
        if am_s_raw:
            am_parts.append((gb.merge_mesh_data(am_s_raw), m_am_struct))
        if am_w_raw:
            am_parts.append((gb.merge_mesh_data(am_w_raw), m_am_water))
        if am_c_raw:
            am_parts.append((gb.merge_mesh_data(am_c_raw), m_am_accent))
        if am_parts:
            gb.node_raw_multi_prim("DECOR__amenities", am_parts, extras={"amenity_keys": amenity_keys})
        life_parts = []
        if life_s_all:
            life_parts.append((gb.boxes_to_mesh_data(life_s_all), m_am_struct))
        if life_c_all:
            life_parts.append((gb.boxes_to_mesh_data(life_c_all), m_am_accent))
        if life_parts:
            gb.node_raw_multi_prim("DECOR__life_static", life_parts)
        if amenity_src:
            am_aabbs = _build_amenity_pick_aabbs(amenity_src)
            for item in (behavior.get("amenities") or {}).get("items") or []:
                k = item.get("key")
                if k in am_aabbs and not item.get("pick_aabb_m"):
                    item["pick_aabb_m"] = am_aabbs[k]
    if cfg and cfg.get("trees"):
        t_trunks, t_crowns = _build_tree_meshes(gb, cfg["trees"])
        tree_parts = []
        if t_trunks:
            tree_parts.append((gb.merge_mesh_data(t_trunks), m_trunk))
        if t_crowns:
            crown_data, crown_colors = gb.merge_mesh_data_with_tints(t_crowns)
            tree_parts.append((crown_data, m_crown, crown_colors))
        if tree_parts:
            gb.node_raw_multi_prim("DECOR__trees", tree_parts)

    cfg_buildings = {b["key"]: b for b in (cfg or {}).get("buildings", []) if isinstance(b, dict)}
    cfg_zones = {z["key"]: z for z in (cfg or {}).get("zones", []) if isinstance(z, dict)}

    units_by_bf: dict[tuple, list] = {}
    units_by_zone: dict[str, list] = {}
    for u in behavior["units"]:
        if u.get("building"):
            units_by_bf.setdefault((u["building"], u["floor"]), []).append(u)
        elif u.get("zone"):
            units_by_zone.setdefault(u["zone"], []).append(u)

    hf_mat_cache: dict[tuple, int] = {}
    tower_podium_by_mat: dict[int, list] = {}
    for bl in behavior.get("buildings", []):
        cx, _, cz = bl["label_anchor_m"]
        cb = cfg_buildings.get(bl["key"], {})
        tw = float(cb.get("width_m", TOWER_W))
        td = float(cb.get("depth_m", TOWER_D))
        floors = bl["floors"]
        top = max(f["base_m"] + f["height_m"] for f in floors)
        axes_cfg = {a["key"]: a for a in cb.get("axes", [])}
        axes_beh = {a["key"]: a for a in bl.get("axes", [])}
        axes_order = [a["key"] for a in bl["axes"]]

        raw_fp = bl.get("footprint_xz_m") or cb.get("footprint_xz_m")
        if not raw_fp and cb.get("polygon_m"):
            raw_fp = [[cx + float(p[0]), cz + float(p[1])] for p in cb["polygon_m"]]
        bldg_poly = _ensure_ccw_xz([(float(p[0]), float(p[1])) for p in raw_fp]) if isinstance(raw_fp, list) and len(raw_fp) >= 3 else None

        grp = gb.node(bl["node"])
        hf = None
        floor_u_per_m: float | None = None
        floor_v_per_m: float | None = None
        m_bldg_ribbon: int | None = None
        m_bldg_ledge: int | None = None
        if bldg_poly:
            rim_poly = _offset_polygon_outward(bldg_poly, 0.24)
            podium_poly = _offset_polygon_outward(bldg_poly, 1.4)
            crown_poly = _offset_polygon_outward(bldg_poly, -2.2)
            pod_h = min(6.6, top * 0.22)
            shell_chunks = [
                gb.polygon_prism_to_mesh_data(podium_poly, 0.0, pod_h, uv_scale=(2.0, 1.0)),
                gb.polygon_prism_to_mesh_data(bldg_poly, 0.0, top, uv_scale=(3.0, max(1.0, top / 8.0))),
                gb.polygon_prism_to_mesh_data(rim_poly, 0.0, 0.34, uv_scale=(1.0, 1.0)),
                gb.polygon_prism_to_mesh_data(rim_poly, max(0.0, top - 0.38), top + 0.12, uv_scale=(1.0, 1.0)),
            ]
            hf = _highrise_facade_cfg(cfg, cb)
            if hf is None:
                if len(crown_poly) >= 3 and top >= 12.0:
                    shell_chunks.append(gb.polygon_prism_to_mesh_data(crown_poly, top, top + 2.6, uv_scale=(1.5, 0.5)))
                for f in floors[::max(1, min(3, len(floors)))]:
                    belt_y = float(f["base_m"]) + float(f["height_m"]) - 0.14
                    if 0.6 < belt_y < top - 0.6:
                        shell_chunks.append(gb.polygon_prism_to_mesh_data(_offset_polygon_outward(bldg_poly, 0.16), belt_y, belt_y + 0.18))
                gb.node_raw_multi_prim(bl["node"] + "__SHELL", [(gb.merge_mesh_data(shell_chunks), m_shell)], parent=grp)
            else:
                floor_hs = sorted(float(f["height_m"]) for f in floors) or [3.3]
                tile_floor_h = floor_hs[len(floor_hs) // 2]
                tile_w_m = max(1, int(hf.get("tile_bays") or 4)) * float(hf.get("bay_w_m") or 3.9)
                tile_h_m = max(1, int(hf.get("tile_floors") or 4)) * tile_floor_h
                texel_min = float(vb.TEXEL_DENSITY_MIN_PX_PER_M)
                first_floor_base = min((float(f["base_m"]) for f in floors), default=0.0)
                separate_podium = bool(first_floor_base > 0.5 and first_floor_base < top - 0.5)
                if separate_podium:
                    pod_h = first_floor_base
                tile_align_y = max(0.0, first_floor_base - tile_h_m * math.floor(first_floor_base / tile_h_m))
                floor_u_per_m = max(1.0 / tile_w_m, texel_min / float(fac_w))
                floor_v_per_m = max(1.0 / tile_h_m, texel_min / float(fac_h))
                podium_prism = gb.polygon_prism_to_mesh_data(
                    podium_poly, 0.0, pod_h,
                    uv_scale=(1.0, max(0.25, pod_h * floor_v_per_m)),
                    u_per_m=floor_u_per_m,
                )
                if separate_podium:
                    tower_podium_by_mat.setdefault(m_shell, []).append(podium_prism)
                    shell_chunks = [
                        gb.polygon_prism_to_mesh_data(
                            bldg_poly, pod_h, top,
                            uv_scale=(1.0, max(1.0, (top - pod_h) * floor_v_per_m)),
                            u_per_m=floor_u_per_m,
                        ),
                    ]
                else:
                    shell_chunks = [
                        podium_prism,
                        gb.polygon_prism_to_mesh_data(
                            bldg_poly, tile_align_y, top,
                            uv_scale=(1.0, max(1.0, (top - tile_align_y) * floor_v_per_m)),
                            u_per_m=floor_u_per_m,
                        ),
                    ]
                    if tile_align_y > 0.05:
                        shell_chunks.append(gb.polygon_prism_to_mesh_data(
                            bldg_poly, 0.0, tile_align_y,
                            uv_scale=(1.0, max(0.05, tile_align_y * floor_v_per_m)),
                            u_per_m=floor_u_per_m,
                        ))
                ribbon_chunks, ledge_chunks, glass_chunks, pent_top, pent_poly = _build_highrise_facade_chunks(gb, bldg_poly, floors, top, pod_h, hf)
                ribbon_rgb = _rgb(hf, "ribbon_rgb", (200, 134, 75))
                ledge_rgb = _rgb(hf, "ledge_rgb", (239, 232, 218))
                rk = ("ribbon", ribbon_rgb)
                if rk not in hf_mat_cache:
                    hf_mat_cache[rk] = gb.material([c / 255.0 for c in ribbon_rgb] + [1.0], metallic=0.52, roughness=0.38)
                m_bldg_ribbon = hf_mat_cache[rk]
                lk = ("ledge", ledge_rgb)
                if lk not in hf_mat_cache:
                    hf_mat_cache[lk] = gb.material([c / 255.0 for c in ledge_rgb] + [1.0], roughness=0.74)
                m_bldg_ledge = hf_mat_cache[lk]
                gk = ("bglass",)
                if gk not in hf_mat_cache:
                    hf_mat_cache[gk] = gb.material([0.49, 0.66, 0.75, 0.42], metallic=0.22, roughness=0.08, double_sided=True)
                m_bldg_glass = hf_mat_cache[gk]
                shell_parts = [(gb.merge_mesh_data(shell_chunks), m_shell)]
                if hf.get("podium_canopy"):
                    canopy_poly = _offset_polygon_outward(bldg_poly, 1.95)
                    canopy_mesh = gb.ring_strip_to_mesh_data(canopy_poly, bldg_poly, pod_h * 0.56, pod_h * 0.64)
                    if separate_podium:
                        tower_podium_by_mat.setdefault(m_bldg_ribbon, []).append(canopy_mesh)
                    elif ribbon_chunks:
                        ribbon_chunks.append(canopy_mesh)
                if ribbon_chunks:
                    shell_parts.append((gb.merge_mesh_data(ribbon_chunks), m_bldg_ribbon))
                if ledge_chunks:
                    shell_parts.append((gb.merge_mesh_data(ledge_chunks), m_bldg_ledge))
                if hf.get("podium_greenery"):
                    ivy_poly = _offset_polygon_outward(bldg_poly, 1.55)
                    ivy_in = _offset_polygon_outward(bldg_poly, 0.30)
                    pk = ("podium_ivy",)
                    if pk not in hf_mat_cache:
                        hf_mat_cache[pk] = gb.material([0.24, 0.48, 0.20, 1.0], roughness=0.88)
                    ivy_mesh = gb.ring_strip_to_mesh_data(ivy_poly, ivy_in, pod_h - 0.10, pod_h + 0.68)
                    if separate_podium:
                        tower_podium_by_mat.setdefault(hf_mat_cache[pk], []).append(ivy_mesh)
                    else:
                        shell_parts.append((ivy_mesh, hf_mat_cache[pk]))
                if glass_chunks:
                    shell_parts.append((gb.merge_mesh_data(glass_chunks), m_bldg_glass))
                gb.node_raw_multi_prim(bl["node"] + "__SHELL", shell_parts, parent=grp)
                rooftop = _rooftop_cfg(hf, cb)
                if rooftop:
                    roof_parts = _build_rooftop_parts(gb, bldg_poly, top, pent_top, pent_poly, rooftop)
                    roof_mats = {
                        "lawn": ([0.30, 0.55, 0.25, 1.0], 0.0, 0.90),
                        "wood": ([0.42, 0.27, 0.16, 1.0], 0.0, 0.80),
                        "solar": ([0.13, 0.20, 0.36, 1.0], 0.72, 0.14),
                        "water": ([0.36, 0.72, 0.90, 1.0], 0.0, 0.12),
                        "trunk": ([0.40, 0.28, 0.18, 1.0], 0.0, 0.90),
                        "canopy": ([0.27, 0.52, 0.28, 1.0], 0.0, 0.85),
                    }
                    node_parts = []
                    for part_key, chunks in roof_parts.items():
                        if chunks:
                            rgba_c, met, rough = roof_mats[part_key]
                            mk = ("roof", part_key)
                            if mk not in hf_mat_cache:
                                hf_mat_cache[mk] = gb.material(rgba_c, metallic=met, roughness=rough)
                            node_parts.append((gb.merge_mesh_data(chunks), hf_mat_cache[mk]))
                    if node_parts:
                        gb.node_raw_multi_prim(
                            "DECOR__rooftop_" + bl["key"],
                            node_parts,
                            parent=grp,
                            extras={"layer": "tower_rooftop", "building": bl["key"]},
                        )
            fp_xs = [p[0] for p in bldg_poly]
            fp_zs = [p[1] for p in bldg_poly]
            poly_top_uv = (min(fp_xs), min(fp_zs), max(1e-6, max(fp_xs) - min(fp_xs)), max(1e-6, max(fp_zs) - min(fp_zs)))
            inner_poly = _offset_polygon_outward(bldg_poly, -0.08)
            floor_rim_poly = _offset_polygon_outward(bldg_poly, float(hf["ledge_out_m"]) if hf else 0.14)
            floor_ribbon_poly = _offset_polygon_outward(bldg_poly, float(hf["ribbon_out_m"])) if hf else None
        else:
            rim_w, rim_d = tw + 0.44, td + 0.44
            pod_h = min(6.8, top * 0.22)
            shell_boxes = [
                (cx, pod_h / 2.0, cz, tw + 3.2, pod_h, td + 3.2),
                (cx, min(4.0, pod_h * 0.68), cz + td / 2.0 + 2.4, tw * 0.38, 0.42, 3.2),
                (cx, top / 2.0, cz, tw, top, td),
                (cx, top / 2.0, cz, tw * 0.72, top + 0.2, td + 0.9),
                (cx, 0.18, cz, rim_w + 3.2, 0.36, rim_d + 3.2),
                (cx, top - 0.16, cz, rim_w, 0.42, rim_d),
                (cx, top + 1.3, cz, tw * 0.62, 2.6, td * 0.62),
                (cx, top + 3.2, cz, tw * 0.32, 1.4, td * 0.32),
            ]
            for f in floors[::3]:
                by = float(f["base_m"]) + float(f["height_m"]) - 0.10
                if pod_h < by < top - 0.8:
                    shell_boxes.append((cx, by, cz, tw + 0.56, 0.20, td + 1.1))
            gb.node_boxes_uv(
                bl["node"] + "__SHELL",
                shell_boxes,
                m_shell,
                uv_scale=(3.0, max(1.0, top / 8.0)),
                parent=grp,
            )
            poly_top_uv = (cx - tw / 2.0, cz - td / 2.0, tw, td)
            inner_poly = None
            floor_rim_poly = None
            floor_ribbon_poly = None

        floor_mesh_cache: dict[tuple, int] = {}
        ribbon_every = max(1, int(hf.get("ribbon_every_floors") or 4)) if hf else 0
        for fi, f in enumerate(floors):
            f_base = float(f["base_m"])
            f_h = float(f["height_m"])
            fl_key_u = str(f.get("key") or "").strip().upper()
            fl_slab_mat = floor_slab_mats.get(fl_key_u, m_floor_slab)
            is_ribbon_fl = bool(hf and ribbon_every > 0 and (fi % ribbon_every == 0))
            use_poly = bool(bldg_poly and inner_poly and floor_rim_poly)
            if use_poly:
                cache_key = (
                    "poly",
                    tuple((round(float(p[0]), 3), round(float(p[1]), 3)) for p in bldg_poly),
                    round(f_h, 3),
                    fl_slab_mat,
                    is_ribbon_fl if hf else None,
                )
            else:
                cache_key = ("box", round(cx, 3), round(cz, 3), round(tw, 3), round(td, 3), round(f_h, 3), fl_slab_mat)
            shared_mesh = floor_mesh_cache.get(cache_key)
            if shared_mesh is not None:
                fn = gb._attach_node(f["node"], shared_mesh, visible=False, parent=grp)
            elif use_poly:
                slab_h = max(0.25, f_h - 0.16)
                fl_v = (slab_h * floor_v_per_m) if floor_v_per_m else (1.0 / 8.0)
                ext_data = gb.polygon_prism_to_mesh_data(
                    bldg_poly, 0.0, slab_h,
                    uv_scale=(2.0, fl_v),
                    u_per_m=floor_u_per_m,
                    include_top=False,
                    include_bottom=False,
                )
                slab_data = gb.polygon_prism_to_mesh_data(
                    inner_poly, max(0.0, slab_h - 0.12), slab_h,
                    uv_scale=(1.0, 1.0),
                    top_uv_bounds=poly_top_uv,
                    include_top=True,
                    include_bottom=False,
                    include_sides=False,
                    top_uv_fn=fp_uv_fn,
                )
                fl_parts = [(ext_data, m_floor_ext), (slab_data, fl_slab_mat)]
                if hf and m_bldg_ribbon is not None and m_bldg_ledge is not None:
                    rim_outer = floor_ribbon_poly if (is_ribbon_fl and floor_ribbon_poly) else floor_rim_poly
                    rim_mat = m_bldg_ribbon if is_ribbon_fl else m_bldg_ledge
                    rim_y0 = max(0.0, slab_h - (0.34 if is_ribbon_fl else 0.24))
                    fl_parts.append((gb.ring_strip_to_mesh_data(rim_outer, bldg_poly, rim_y0, slab_h), rim_mat))
                fn = gb.node_raw_multi_prim(
                    f["node"],
                    fl_parts,
                    visible=False,
                    parent=grp,
                )
                floor_mesh_cache[cache_key] = gb.nodes[fn]["mesh"]
            else:
                f_boxes_ext, f_boxes_slab = _build_floor_shell_boxes(cx, cz, tw, td, 0.0, f_h)
                fn = gb.node_multi_prim(
                    f["node"],
                    [(f_boxes_ext, m_floor_ext, (2.0, 0.25), None), (f_boxes_slab, fl_slab_mat, (1.0, 1.0), poly_top_uv)],
                    visible=False,
                    parent=grp,
                )
                floor_mesh_cache[cache_key] = gb.nodes[fn]["mesh"]
            if abs(f_base) > 1e-9:
                gb.nodes[fn]["translation"] = [0.0, round(f_base, 4), 0.0]
            y_top_slab = f_base + f_h - 0.15
            for u in units_by_bf.get((bl["key"], f["key"]), []):
                ax_info = axes_cfg.get(u["axis"], {})
                ax_b = axes_beh.get(u["axis"], {})
                poly_rel = ax_info.get("polygon_m")
                poly_world_beh = ax_b.get("footprint_xz_m")
                if poly_rel and len(poly_rel) >= 3:
                    poly_world = [(cx + float(p[0]), cz + float(p[1])) for p in poly_rel]
                    gb.node_flat_polygon(u["node"], poly_world, y_top_slab - f_base, m_unit, visible=False, parent=fn)
                elif isinstance(poly_world_beh, list) and len(poly_world_beh) >= 3:
                    poly_world = [(float(p[0]), float(p[1])) for p in poly_world_beh]
                    gb.node_flat_polygon(u["node"], poly_world, y_top_slab - f_base, m_unit, visible=False, parent=fn)
                else:
                    qx, qz = QUADRANT[axes_order.index(u["axis"]) % 4]
                    ux = cx + qx * (tw / 2.0 - UNIT_W / 2.0 - 1.5)
                    uz = cz + qz * (td / 2.0 - UNIT_W / 2.0 - 1.5)
                    quad = [
                        (ux - UNIT_W / 2.0, uz - UNIT_W / 2.0),
                        (ux + UNIT_W / 2.0, uz - UNIT_W / 2.0),
                        (ux + UNIT_W / 2.0, uz + UNIT_W / 2.0),
                        (ux - UNIT_W / 2.0, uz + UNIT_W / 2.0),
                    ]
                    gb.node_flat_polygon(u["node"], quad, y_top_slab - f_base, m_unit, visible=False, parent=fn)

    if tower_podium_by_mat:
        podium_parts = [(gb.merge_mesh_data(chunks), mat_idx) for mat_idx, chunks in tower_podium_by_mat.items() if chunks]
        if podium_parts:
            gb.node_raw_multi_prim("DECOR__tower_podiums", podium_parts, extras={"layer": "tower_podium"})

    cam_c_proj = (cfg or {}).get("camera_center_m") or [gcx, gcz]
    pcx_proj, pcz_proj = float(cam_c_proj[0]), float(cam_c_proj[1])
    for z in behavior.get("zones", []):
        cx, _, cz = z.get("label_anchor_m", [0.0, 0.0, 0.0])
        lots = units_by_zone.get(z["key"], [])
        cz_cfg = cfg_zones.get(z["key"], {})
        z_yaw = float(cz_cfg.get("yaw_deg", 0.0))
        cfg_units = {str(u["unit_code"]).strip().upper(): u for u in cz_cfg.get("units", [])}
        grp = gb.node(z["node"])
        house_chunks: list[tuple[list, list, list, list]] = []
        shells = []
        cols = max(1, min(len(lots), 4))
        z_lbl_low = str(z.get("label") or z.get("key") or "").lower()
        for i, u in enumerate(lots):
            cu = cfg_units.get(u["unit_code"], {})
            u_yaw = float(cu.get("yaw_deg", z_yaw))
            if cu.get("center_m") and cu.get("size_m"):
                hx, hz = float(cu["center_m"][0]), float(cu["center_m"][1])
                lw, ld, lh = [float(v) for v in cu["size_m"]]
            else:
                r, c = divmod(i, cols)
                dx = (c - (cols - 1) / 2.0) * (LOT_W + 2.0)
                dz = (r - 0.5) * (LOT_D + 4.0)
                rx, rz = _rot_xz(dx, dz, u_yaw)
                hx, hz = cx + rx, cz + rz
                lw, ld, lh = LOT_W, LOT_D, LOT_H
            ukind = str(u.get("kind") or "")
            if ukind != "villa" and ("shophouse" in z_lbl_low or lh >= 13.9):
                ukind = "shophouse"
            elif "biệt thự" in z_lbl_low or str(z.get("key") or "").upper().startswith("BT"):
                ukind = "villa"
            house_chunks.extend(_build_detailed_house_mesh(
                gb, hx, hz, lw, ld, lh, u_yaw, ukind,
                contiguous=bool(cu.get("contiguous", contiguous_all)),
                corner=bool(cu.get("corner", False)),
            ))
            roof_extra = (2.85 if cu.get("corner") else (2.45 if contiguous_all else 2.2)) if ukind in ("shophouse", "villa") else 1.9
            tot_h = lh + roof_extra
            f_sign = float(cu.get("front_sign", 0.0))
            if abs(f_sign) > 0.1:
                fx_u, fz_u = _rot_xz(0.0, 1.0 if f_sign > 0 else -1.0, u_yaw)
            else:
                fx_p, fz_p = _rot_xz(0.0, 1.0, u_yaw)
                dot_in = fx_p * (pcx_proj - hx) + fz_p * (pcz_proj - hz)
                fx_u, fz_u = (fx_p, fz_p) if dot_in >= 0.0 else (-fx_p, -fz_p)
            tx_u, tz_u = _rot_xz(1.0, 0.0, u_yaw)
            look_deg_u = round(math.degrees(math.atan2(fx_u, -fz_u)) % 360.0, 2)
            u["focus_camera"] = _make_camera_pose(
                [round(hx + fx_u * 26.0 + tx_u * 8.0, 3), round(max(20.0, tot_h + 9.0), 3), round(hz + fz_u * 26.0 + tz_u * 8.0, 3)],
                [round(hx, 3), round(tot_h * 0.42, 3), round(hz, 3)],
                fov_deg=45.0,
                duration_ms=1000,
            )
            u["view_override"] = {
                "eye_m": [
                    round(hx + fx_u * (ld * 0.56), 3),
                    round(min(7.2, max(4.2, lh * 0.44)), 3),
                    round(hz + fz_u * (ld * 0.56), 3),
                ],
                "look_direction_deg": look_deg_u,
                "fov_deg": 70.0,
            }
            is_contig_u = bool(cu.get("contiguous", contiguous_all))
            if is_contig_u and ukind == "shophouse":
                bw_u = max(2.2, lw)
                bd_u = max(4.0, ld - 0.35)
                shells.append((u["node"], ("mansard", (hx, hz, bw_u, bd_u, lh, roof_extra, u_yaw, 0.72))))
            elif abs(u_yaw) > 1e-6:
                shells.append((u["node"], ("box", (hx, tot_h / 2.0, hz, lw, tot_h, ld, u_yaw))))
            else:
                shells.append((u["node"], ("box", (hx, tot_h / 2.0, hz, lw, tot_h, ld))))
        if house_chunks:
            gb.node_raw_multi_prim(z["node"] + "__MASS", [(gb.merge_mesh_data(house_chunks), m_house_atlas)], parent=grp)
        for uname, spec_sh in shells:
            sh_kind, sh_args = spec_sh
            if sh_kind == "mansard":
                m_mesh = gb.mansard_unit_shell_to_mesh_data(*sh_args)
                gb.node_raw_multi_prim(uname, [(m_mesh, m_unit)], visible=False, parent=grp)
            else:
                gb.node_boxes_uv(uname, [sh_args], m_unit, visible=False, parent=grp)

    proj_path = os.path.join(out_dir, behavior["assets"]["project"]["path"])
    ao_strength = float(((cfg or {}).get("render_style") or {}).get("ao_strength", DEFAULT_AO_STRENGTH)) if isinstance(cfg, dict) else DEFAULT_AO_STRENGTH
    reserved_decor = set(re.findall(r"DECOR__[A-Za-z0-9_-]+", json.dumps(behavior)))
    batched_gltf, batched_bin, batch_stats = batch_draws.batch_node_primitives(
        gb.gltf(generator="proptech-3d-bundle/generate_bundle.py"), bytes(gb.binary), reserved_decor)
    proj_gltf, proj_bin, _ = vertex_ao.apply_vertex_ao(batched_gltf, batched_bin, strength=ao_strength)
    vb.write_glb(proj_path, proj_gltf, proj_bin)

    pa = vb.analyze_glb(*vb.read_glb(proj_path))
    picks: dict[str, list] = {}
    for u in behavior["units"]:
        info = pa["nodes"].get(u["node"])
        if info and info.get("world_aabb"):
            picks[u["unit_code"]] = info["world_aabb"]
    return {"picks": picks, "batch_draws": batch_stats}


def _poly_overlaps_parcel(poly: list[tuple[float, float]], parcel_xz: list[tuple[float, float]]) -> bool:
    if not parcel_xz or not poly:
        return False
    cx = sum(p[0] for p in poly) / len(poly)
    cz = sum(p[1] for p in poly) / len(poly)
    if vb.point_in_polygon((cx, cz), parcel_xz):
        return True
    return any(vb.point_in_polygon(p, parcel_xz) for p in poly)


def _dist_pt_to_poly_edges(pt: tuple[float, float], poly: list[tuple[float, float]]) -> float:
    if not poly:
        return float("inf")
    n = len(poly)
    return min(_closest_point_on_seg_xz(pt[0], pt[1], poly[i][0], poly[i][1], poly[(i + 1) % n][0], poly[(i + 1) % n][1])[2] for i in range(n))


CONTEXT_ROOF_TINTS = ((184, 92, 77), (140, 140, 148), (204, 184, 148), (102, 128, 107))
DISSOLVE_LIMIT_DEG = 6.0


def _context_roof_tint(cx: float, cz: float) -> tuple[int, int, int]:
    return CONTEXT_ROOF_TINTS[int(round(abs(cx * 7.0 + cz * 13.0))) % len(CONTEXT_ROOF_TINTS)]


def _dissolve_collinear_xz(poly: list[tuple[float, float]], limit_deg: float = DISSOLVE_LIMIT_DEG) -> list[tuple[float, float]]:
    pts = list(poly)
    changed = True
    while changed and len(pts) > 3:
        changed = False
        for i in range(len(pts)):
            x0, z0 = pts[i - 1]
            x1, z1 = pts[i]
            x2, z2 = pts[(i + 1) % len(pts)]
            a0 = math.atan2(z1 - z0, x1 - x0)
            a1 = math.atan2(z2 - z1, x2 - x1)
            turn = abs((math.degrees(a1 - a0) + 180.0) % 360.0 - 180.0)
            if turn < limit_deg or math.hypot(x1 - x0, z1 - z0) < 0.05:
                pts.pop(i)
                changed = True
                break
    return pts


def _build_context_from_behavior(behavior: dict, out_dir: str, osm_ctx: dict | None = None) -> dict | None:
    if not behavior["assets"].get("context"):
        return None
    gb = RichGlbBuilder()
    m_bld = gb.material([0.84, 0.85, 0.88, 1.0], roughness=0.88)
    m_roof = gb.material([1.0, 1.0, 1.0, 1.0], roughness=0.84)
    m_road = gb.material([0.45, 0.47, 0.51, 1.0], roughness=0.95)
    m_rail = gb.material([0.38, 0.36, 0.35, 1.0], roughness=0.85)
    m_water = gb.material([0.32, 0.63, 0.86, 1.0], roughness=0.22)
    m_park = gb.material([0.50, 0.72, 0.43, 1.0], roughness=0.95)
    m_trunk = gb.material([0.43, 0.31, 0.21, 1.0], roughness=0.9)
    m_crown = gb.material([0.28, 0.59, 0.33, 1.0], roughness=0.85)

    bounds = behavior["camera"]["constraints"]["bounds_m"]
    span = max(bounds["max_x"] - bounds["min_x"], bounds["max_z"] - bounds["min_z"])
    origin = behavior["origin_geo"]
    parcel_lnglat = (behavior.get("map_base") or {}).get("parcel_polygon_lnglat") or []
    parcel_xz = [vb.lnglat_to_xz(p[0], p[1], origin) for p in parcel_lnglat] if len(parcel_lnglat) >= 3 else []
    pcx = sum(p[0] for p in parcel_xz) / len(parcel_xz) if parcel_xz else 0.0
    pcz = sum(p[1] for p in parcel_xz) / len(parcel_xz) if parcel_xz else 0.0
    max_ctx_r = max(560.0, span * 1.65)

    bld_wall_chunks: list[tuple[list, list, list, list]] = []
    bld_roof_chunks: list[tuple[list, list, list, list]] = []
    road_boxes: list[tuple] = []
    rail_boxes: list[tuple] = []
    water_chunks: list[tuple[list, list, list, list]] = []
    park_chunks: list[tuple[list, list, list, list]] = []
    ctx_trees: list[dict] = []

    CELL = 3.0
    occ: set[tuple[int, int]] = set()

    def mark_disc(x: float, z: float, rad: float) -> None:
        r_cells = max(1, int(math.ceil(rad / CELL)))
        r2 = rad * rad
        gx0, gz0 = int(round(x / CELL)), int(round(z / CELL))
        for dx_i in range(-r_cells, r_cells + 1):
            for dz_i in range(-r_cells, r_cells + 1):
                if (dx_i * dx_i + dz_i * dz_i) * (CELL * CELL) <= r2:
                    occ.add((gx0 + dx_i, gz0 + dz_i))

    def is_free(x: float, z: float, rad: float = 4.5) -> bool:
        if parcel_xz and (vb.point_in_polygon((x, z), parcel_xz) or _dist_pt_to_poly_edges((x, z), parcel_xz) < 14.0):
            return False
        r_cells = max(1, int(math.ceil(rad / CELL)))
        r2 = rad * rad
        gx0, gz0 = int(round(x / CELL)), int(round(z / CELL))
        for dx_i in range(-r_cells, r_cells + 1):
            for dz_i in range(-r_cells, r_cells + 1):
                if (dx_i * dx_i + dz_i * dz_i) * (CELL * CELL) <= r2 and (gx0 + dx_i, gz0 + dz_i) in occ:
                    return False
        return True

    real_bld_count = 0
    if isinstance(osm_ctx, dict) and any(osm_ctx.get(k) for k in ("buildings", "roads", "water", "park", "rails")):
        raw_road_segs: list[tuple[float, float, float, float, float, float, bool]] = []
        for r_item in osm_ctx.get("roads", []):
            pts = r_item.get("points_m") or []
            w = float(r_item.get("width_m", 8.0))
            hw = str(r_item.get("highway") or "")
            is_major = hw in ("motorway", "trunk", "primary", "secondary", "tertiary")
            for i in range(len(pts) - 1):
                x0, z0 = float(pts[i][0]), float(pts[i][1])
                x1, z1 = float(pts[i + 1][0]), float(pts[i + 1][1])
                mx, mz = (x0 + x1) / 2.0, (z0 + z1) / 2.0
                d_center = math.hypot(mx - pcx, mz - pcz)
                if d_center > max_ctx_r:
                    continue
                slen = math.hypot(x1 - x0, z1 - z0)
                steps = max(1, int(math.ceil(slen / 4.0)))
                for si in range(steps + 1):
                    t = si / float(steps)
                    mark_disc(x0 + t * (x1 - x0), z0 + t * (z1 - z0), w * 0.5 + 1.6)
                if not is_major and parcel_xz:
                    if vb.point_in_polygon((mx, mz), parcel_xz) and vb.point_in_polygon((x0, z0), parcel_xz) and vb.point_in_polygon((x1, z1), parcel_xz):
                        continue
                raw_road_segs.append((0.0 if is_major else 1.0, d_center, x0, z0, x1, z1, w))
        raw_road_segs.sort(key=lambda it: (it[0], it[1]))
        for _, _, x0, z0, x1, z1, w in raw_road_segs[:520]:
            road_boxes.append(_road_segment_to_box(x0, z0, x1, z1, w, y=0.008, h=0.016))

        for rl in osm_ctx.get("rails", []):
            pts = rl.get("points_m") or []
            rw = float(rl.get("width_m", 4.2))
            for i in range(len(pts) - 1):
                x0, z0 = float(pts[i][0]), float(pts[i][1])
                x1, z1 = float(pts[i + 1][0]), float(pts[i + 1][1])
                if math.hypot((x0 + x1) / 2.0 - pcx, (z0 + z1) / 2.0 - pcz) <= max_ctx_r:
                    rail_boxes.append(_road_segment_to_box(x0, z0, x1, z1, rw, y=0.012, h=0.025))
                    mark_disc((x0 + x1) / 2.0, (z0 + z1) / 2.0, rw + 4.0)

        for wt in osm_ctx.get("water", []):
            if wt.get("polygon_m"):
                poly = [(float(p[0]), float(p[1])) for p in wt["polygon_m"]]
                if len(poly) >= 3 and not _poly_overlaps_parcel(poly, parcel_xz):
                    cx_w = sum(p[0] for p in poly) / len(poly)
                    cz_w = sum(p[1] for p in poly) / len(poly)
                    if math.hypot(cx_w - pcx, cz_w - pcz) <= max_ctx_r * 1.15:
                        water_chunks.append(gb.polygon_prism_to_mesh_data(poly, 0.005, 0.024))
                        for p in poly[::max(1, len(poly) // 12)]:
                            mark_disc(p[0], p[1], 8.0)
            elif wt.get("points_m"):
                pts = wt["points_m"]
                ww = float(wt.get("width_m", 5.0))
                w_boxes = []
                for i in range(len(pts) - 1):
                    x0, z0 = float(pts[i][0]), float(pts[i][1])
                    x1, z1 = float(pts[i + 1][0]), float(pts[i + 1][1])
                    mx, mz = (x0 + x1) / 2.0, (z0 + z1) / 2.0
                    if math.hypot(mx - pcx, mz - pcz) > max_ctx_r:
                        continue
                    if parcel_xz and (vb.point_in_polygon((mx, mz), parcel_xz) or vb.point_in_polygon((x0, z0), parcel_xz) or vb.point_in_polygon((x1, z1), parcel_xz)):
                        continue
                    w_boxes.append(_road_segment_to_box(x0, z0, x1, z1, ww, y=0.006, h=0.018))
                    mark_disc(mx, mz, ww * 0.5 + 4.0)
                if w_boxes:
                    water_chunks.append(gb.boxes_to_mesh_data(w_boxes))
            elif wt.get("center_m") and wt.get("size_m"):
                cx_w, cz_w = float(wt["center_m"][0]), float(wt["center_m"][1])
                sx_w, sz_w = float(wt["size_m"][0]), float(wt["size_m"][1])
                if not (parcel_xz and vb.point_in_polygon((cx_w, cz_w), parcel_xz)):
                    water_chunks.append(gb.boxes_to_mesh_data([(cx_w, 0.006, cz_w, sx_w, 0.016, sz_w)]))
                    mark_disc(cx_w, cz_w, max(sx_w, sz_w) * 0.5)

        for pk in osm_ctx.get("park", []):
            if pk.get("polygon_m"):
                poly = [(float(p[0]), float(p[1])) for p in pk["polygon_m"]]
                if len(poly) >= 3 and not _poly_overlaps_parcel(poly, parcel_xz):
                    cx_p = sum(p[0] for p in poly) / len(poly)
                    cz_p = sum(p[1] for p in poly) / len(poly)
                    if math.hypot(cx_p - pcx, cz_p - pcz) <= max_ctx_r:
                        park_chunks.append(gb.polygon_prism_to_mesh_data(poly, 0.004, 0.020))
                        mark_disc(cx_p, cz_p, 8.0)
                        if len(ctx_trees) < 190:
                            ctx_trees.append({"species": "shade-broadleaf", "position_m": [round(cx_p, 2), 0.0, round(cz_p, 2)], "scale": 1.15})
                            for p_v in poly[::max(2, len(poly) // 4)]:
                                tx_p, tz_p = (cx_p + p_v[0]) * 0.5, (cz_p + p_v[1]) * 0.5
                                if len(ctx_trees) < 190 and not (parcel_xz and vb.point_in_polygon((tx_p, tz_p), parcel_xz)):
                                    ctx_trees.append({"species": "shade-broadleaf", "position_m": [round(tx_p, 2), 0.0, round(tz_p, 2)], "scale": 1.0})
            elif pk.get("center_m") and pk.get("size_m"):
                cx_p, cz_p = float(pk["center_m"][0]), float(pk["center_m"][1])
                sx_p, sz_p = float(pk["size_m"][0]), float(pk["size_m"][1])
                if not (parcel_xz and vb.point_in_polygon((cx_p, cz_p), parcel_xz)):
                    park_chunks.append(gb.boxes_to_mesh_data([(cx_p, 0.005, cz_p, sx_p, 0.015, sz_p)]))
                    mark_disc(cx_p, cz_p, max(sx_p, sz_p) * 0.5)

        cand_blds = []
        for b in osm_ctx.get("buildings", []):
            poly = [(float(p[0]), float(p[1])) for p in (b.get("polygon_m") or [])]
            if len(poly) < 3 or _poly_overlaps_parcel(poly, parcel_xz):
                continue
            bcx = sum(p[0] for p in poly) / len(poly)
            bcz = sum(p[1] for p in poly) / len(poly)
            d_b = math.hypot(bcx - pcx, bcz - pcz)
            if d_b <= max_ctx_r:
                cand_blds.append((d_b, bcx, bcz, poly, float(b.get("height_m", 11.5))))
        cand_blds.sort(key=lambda it: it[0])
        for _, bcx, bcz, poly, h in cand_blds[:180]:
            ccw_poly = _ensure_ccw_xz(_dissolve_collinear_xz(poly)[:16])
            bld_wall_chunks.append(gb.polygon_prism_to_mesh_data(ccw_poly, 0.0, h))
            cap_poly = _offset_polygon_outward(ccw_poly, -0.35 if h > 16.0 else 0.25)
            if len(cap_poly) >= 3:
                bld_roof_chunks.append((gb.polygon_prism_to_mesh_data(cap_poly, h, h + (0.55 if h > 16.0 else 0.85)), _context_roof_tint(bcx, bcz)))
            xs_b = [p[0] for p in poly]
            zs_b = [p[1] for p in poly]
            mark_disc(bcx, bcz, max(6.0, max(max(xs_b) - min(xs_b), max(zs_b) - min(zs_b)) * 0.52))
            real_bld_count += 1

        # Smart suburban street-side neighbor infill + avenue trees along real OSM streets outside parcel
        infill_walls: list[tuple] = []
        infill_count = 0
        want_infill = real_bld_count < 140
        for r_item in osm_ctx.get("roads", []):
            hw = str(r_item.get("highway") or "")
            if hw not in ("residential", "tertiary", "secondary", "primary", "trunk", "living_street", "unclassified"):
                continue
            pts = r_item.get("points_m") or []
            rw = float(r_item.get("width_m", 8.0))
            can_house = want_infill and hw in ("residential", "tertiary", "secondary", "primary", "trunk", "living_street", "unclassified")
            for i in range(len(pts) - 1):
                x0, z0 = float(pts[i][0]), float(pts[i][1])
                x1, z1 = float(pts[i + 1][0]), float(pts[i + 1][1])
                slen = math.hypot(x1 - x0, z1 - z0)
                if slen < 18.0 or math.hypot((x0 + x1) * 0.5 - pcx, (z0 + z1) * 0.5 - pcz) > min(500.0, max_ctx_r * 0.88):
                    continue
                tx_r, tz_r = (x1 - x0) / slen, (z1 - z0) / slen
                nx_r, nz_r = -tz_r, tx_r
                yaw_r = round(math.degrees(math.atan2(tz_r, tx_r)), 2)

                # Curbside street trees every 28m
                if len(ctx_trees) < 200:
                    t_cur = 12.0
                    while t_cur < slen - 10.0 and len(ctx_trees) < 200:
                        for side in (-1.0, 1.0):
                            trx = x0 + tx_r * t_cur + nx_r * side * (rw * 0.5 + 2.2)
                            trz = z0 + tz_r * t_cur + nz_r * side * (rw * 0.5 + 2.2)
                            if not (parcel_xz and (vb.point_in_polygon((trx, trz), parcel_xz) or _dist_pt_to_poly_edges((trx, trz), parcel_xz) < 10.0)):
                                ctx_trees.append({"species": "shade-broadleaf", "position_m": [round(trx, 2), 0.0, round(trz, 2)], "scale": 0.95})
                        t_cur += 28.0

                if can_house and infill_count < 175:
                    step_house = 24.0 if hw in ("trunk", "primary") else 16.5
                    setback_h = (rw * 0.5 + 11.5) if hw in ("trunk", "primary") else (rw * 0.5 + 9.2)
                    s_cur = 12.0
                    while s_cur < slen - 11.0 and infill_count < 175:
                        for side in (-1.0, 1.0):
                            if infill_count >= 175:
                                break
                            hx = x0 + tx_r * s_cur + nx_r * side * setback_h
                            hz = z0 + tz_r * s_cur + nz_r * side * setback_h
                            if not is_free(hx, hz, rad=4.6):
                                continue
                            seed = abs(int(round(hx * 7.0 + hz * 13.0))) % 17
                            hw_lot = 5.4 + (seed % 4) * 0.7
                            hd_lot = 10.6 + (seed % 3) * 1.1
                            hh_lot = 7.4 + (seed % 4) * 1.8
                            infill_walls.append((round(hx, 2), round(hh_lot * 0.5, 2), round(hz, 2), hw_lot, hh_lot, hd_lot, yaw_r))
                            bld_roof_chunks.append((gb.pitched_roof_to_mesh_data(
                                round(hx, 2), hh_lot, round(hz, 2), hw_lot + 0.35, 1.55, hd_lot + 0.35,
                                yaw_deg=yaw_r, ridge_x_ratio=0.78 if (seed % 2 == 0) else 0.45, ridge_z_ratio=0.10,
                            ), _context_roof_tint(hx, hz)))
                            mark_disc(hx, hz, 6.2)
                            infill_count += 1
                        s_cur += step_house
        if infill_walls:
            bld_wall_chunks.append(gb.boxes_to_mesh_data(infill_walls))

    if not bld_wall_chunks and not road_boxes:
        # Offline fallback when no OSM data was supplied (e.g. unit test / offline sample):
        # render compact neighbor houses & perimeter avenues WITHOUT any giant synthetic park/water squares.
        r = max(140.0, span * 0.68)
        fb_walls = []
        for i in range(20):
            ang = i / 20.0 * 6.283185
            hx = round(pcx + math.cos(ang) * r, 2)
            hz = round(pcz + math.sin(ang) * r, 2)
            hh = 8.0 + (i % 4) * 2.4
            yaw_f = round(math.degrees(ang) + 90.0, 2)
            fb_walls.append((hx, hh * 0.5, hz, 7.5, hh, 12.0, yaw_f))
            bld_roof_chunks.append((gb.pitched_roof_to_mesh_data(hx, hh, hz, 7.9, 1.7, 12.4, yaw_deg=yaw_f), CONTEXT_ROOF_TINTS[i % len(CONTEXT_ROOF_TINTS)]))
            ctx_trees.append({"species": "shade-broadleaf", "position_m": [round(pcx + math.cos(ang) * (r - 12.0), 2), 0.0, round(pcz + math.sin(ang) * (r - 12.0), 2)], "scale": 1.0})
        bld_wall_chunks.append(gb.boxes_to_mesh_data(fb_walls))
        road_boxes = [
            (pcx, 0.008, pcz - r * 0.82, span * 1.8, 0.016, 10.0),
            (pcx + r * 0.82, 0.008, pcz, 10.0, 0.016, span * 1.8),
        ]

    if bld_wall_chunks:
        parts_bld = [(gb.merge_mesh_data(bld_wall_chunks), m_bld)]
        if bld_roof_chunks:
            roof_data, roof_colors = gb.merge_mesh_data_with_tints(bld_roof_chunks)
            parts_bld.append((roof_data, m_roof, roof_colors))
        gb.node_raw_multi_prim("CONTEXT__buildings", parts_bld, extras={"layer": "surrounding_buildings"})
    if road_boxes:
        gb.node_boxes_uv("CONTEXT__roads", road_boxes, m_road)
    if rail_boxes:
        gb.node_boxes_uv("CONTEXT__rails", rail_boxes[:160], m_rail)
    if water_chunks:
        gb.node_raw_multi_prim("CONTEXT__water", [(gb.merge_mesh_data(water_chunks), m_water)])
    if park_chunks:
        gb.node_raw_multi_prim("CONTEXT__park", [(gb.merge_mesh_data(park_chunks), m_park)])
    if ctx_trees:
        tree_cap = 115 if real_bld_count >= 140 else 175
        trunks_c, crowns_c = _build_tree_boxes(ctx_trees[:tree_cap])
        if trunks_c or crowns_c:
            gb.node_multi_prim("CONTEXT__trees", [(trunks_c, m_trunk, (1, 1), None), (crowns_c, m_crown, (1, 1), None)])
    ctx_gltf, ctx_bin, ctx_stats = batch_draws.batch_node_primitives(
        gb.gltf(generator="proptech-3d-bundle/generate_bundle.py"), bytes(gb.binary), set())
    vb.write_glb(os.path.join(out_dir, behavior["assets"]["context"]["path"]), ctx_gltf, ctx_bin)
    return ctx_stats


def _ensure_supporting_images(behavior: dict, out_dir: str) -> list[str]:
    written: list[str] = []
    os.makedirs(os.path.join(out_dir, "layouts"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "amenities"), exist_ok=True)
    for _p, key, val in vb.walk(behavior):
        if key in ("image", "layout_image") and isinstance(val, str):
            full = os.path.join(out_dir, val)
            if not os.path.isfile(full):
                pat = "amenity" if val.startswith("amenities/") else "layout"
                _atomic_write_bytes(full, make_clean_png(64, 64, pat))
                written.append(val)
    return written


def _strip_preview_media_refs(behavior: dict) -> dict:
    for b in behavior.get("buildings") or []:
        for fl in b.get("floors") or []:
            fl.pop("layout_image", None)
    for z in behavior.get("zones") or []:
        z.pop("layout_image", None)
    for u in behavior.get("units") or []:
        u.pop("layout", None)
    am = behavior.get("amenities")
    if isinstance(am, dict):
        for item in am.get("items") or []:
            item.pop("image", None)
    return behavior


def finalize_bundle(
    behavior: dict,
    out_dir: str,
    cfg: dict | None = None,
    osm_ctx: dict | None = None,
    with_preview_media: bool = False,
) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    if not with_preview_media:
        _strip_preview_media_refs(behavior)
    project_build = _build_project_from_behavior(behavior, out_dir, cfg=cfg)
    picks = project_build["picks"]
    batch_context = _build_context_from_behavior(behavior, out_dir, osm_ctx=osm_ctx)

    for u in behavior["units"]:
        if u["unit_code"] in picks:
            u["pick_aabb_m"] = picks[u["unit_code"]]

    created_imgs = _ensure_supporting_images(behavior, out_dir) if with_preview_media else []
    bp = os.path.join(out_dir, "behavior.json")
    _atomic_write_json(bp, behavior)
    behavior = vb._refresh_assets(out_dir)

    rep = vb.validate_bundle(bp)
    ok = (len(rep.errors) == 0 and len(rep.warnings) == 0)
    validation_payload = {
        "ok": ok,
        "errors": rep.errors,
        "warnings": rep.warnings,
        "measurements": rep.measurements,
    }
    _atomic_write_json(os.path.join(out_dir, "validation-report.json"), validation_payload)

    slug = (behavior.get("project_ref") or {}).get("slug") or os.path.basename(out_dir)
    zip_res = package_cms_zip.package_bundle_zip(
        out_dir,
        os.path.join(out_dir, f"{slug}-bundle.zip"),
        with_preview_media=with_preview_media,
    )

    with open(VIEWER_SOURCE, "rb") as fh:
        _atomic_write_bytes(os.path.join(out_dir, VIEWER_FILE), fh.read())

    build_report = {
        "slug": slug,
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "with_preview_media": bool(with_preview_media),
        "unit_count": len(behavior.get("units", [])),
        "building_count": len(behavior.get("buildings", [])),
        "zone_count": len(behavior.get("zones", [])),
        "created_images": created_imgs,
        "blender_version": None,
        "batch_draws": project_build["batch_draws"],
        "batch_draws_context": batch_context,
        "measurements": rep.measurements,
        "zip_file": f"{slug}-bundle.zip",
        "zip_files": zip_res.get("files", []),
        "zip_bytes": zip_res.get("zip_bytes", 0),
        "viewer_file": VIEWER_FILE,
        "validation_ok": ok and zip_res.get("ok", False),
    }
    _atomic_write_json(os.path.join(out_dir, "build-report.json"), build_report)
    return {
        "ok": build_report["validation_ok"],
        "out_dir": out_dir,
        "zip_path": os.path.join(out_dir, f"{slug}-bundle.zip"),
        "build_report": build_report,
        "validation_report": validation_payload,
    }


def _layout_aliases(raw, key: str) -> set[str]:
    out = {str(key)}
    if isinstance(raw, (list, tuple)):
        out.update(str(v) for v in raw)
    elif raw is not None:
        out.add(str(raw))
    return out


def _apply_buildings_layout(cfg: dict, site_plan: dict) -> None:
    layout = site_plan.get("buildings_layout")
    if not isinstance(layout, dict):
        return
    for b in cfg.get("buildings") or []:
        spec = layout.get(str(b.get("key")))
        if not isinstance(spec, dict):
            continue
        if spec.get("label"):
            b["label"] = str(spec["label"])
        if isinstance(spec.get("center_m"), list) and len(spec["center_m"]) == 2:
            b["center_m"] = [float(spec["center_m"][0]), float(spec["center_m"][1])]
        if isinstance(spec.get("footprint_xz_m"), list) and len(spec["footprint_xz_m"]) >= 3:
            fp = [[float(pt[0]), float(pt[1])] for pt in spec["footprint_xz_m"]]
            xs = [pt[0] for pt in fp]
            zs = [pt[1] for pt in fp]
            b["footprint_xz_m"] = fp
            b["width_m"] = round(max(xs) - min(xs), 3)
            b["depth_m"] = round(max(zs) - min(zs), 3)
            if not (isinstance(spec.get("center_m"), list) and len(spec["center_m"]) == 2):
                b["center_m"] = [round((max(xs) + min(xs)) / 2.0, 3), round((max(zs) + min(zs)) / 2.0, 3)]
        if isinstance(spec.get("focus_camera"), dict):
            b["focus_camera"] = spec["focus_camera"]
        for detail_key in ("rooftop", "facade"):
            if spec.get(detail_key) is not None:
                b[detail_key] = spec[detail_key]
        floor_alias: dict[str, str] = {}
        if isinstance(spec.get("floors"), list) and spec["floors"]:
            floors = []
            for f in spec["floors"]:
                entry = {"key": str(f["key"]), "label": str(f.get("label") or f["key"]), "base_m": float(f["base_m"]), "height_m": float(f.get("height_m", 3.3))}
                if f.get("layout_image"):
                    entry["layout_image"] = str(f["layout_image"])
                floors.append(entry)
                for alias in _layout_aliases(f.get("unit_floor"), entry["key"]):
                    floor_alias[alias] = entry["key"]
            b["floors"] = floors
        axis_alias: dict[str, str] = {}
        if isinstance(spec.get("axes"), list) and spec["axes"]:
            axes = []
            for a in spec["axes"]:
                entry = {"key": str(a["key"]), "label": str(a.get("label") or a["key"])}
                for extra in ("footprint_xz_m", "polygon_m", "floor_keys", "look_direction_deg", "view_anchor"):
                    if a.get(extra) is not None:
                        entry[extra] = a[extra]
                axes.append(entry)
                for alias in _layout_aliases(a.get("unit_axis"), entry["key"]):
                    axis_alias[alias] = entry["key"]
            b["axes"] = axes
        for u in b.get("units") or []:
            u["floor"] = floor_alias.get(str(u.get("floor")), str(u.get("floor")))
            u["axis"] = axis_alias.get(str(u.get("axis")), str(u.get("axis")))


def _apply_site_plan_common(cfg: dict, site_plan: dict, intake_dir: str, amenities_cfg: list) -> list:
    _apply_buildings_layout(cfg, site_plan)
    if isinstance(site_plan.get("architecture_style"), dict):
        cfg["architecture_style"] = site_plan["architecture_style"]
    if site_plan.get("contiguous_rows") is not None:
        cfg["contiguous_rows"] = bool(site_plan["contiguous_rows"])
    if site_plan.get("use_ground_plan_roads") is not None:
        cfg["use_ground_plan_roads"] = bool(site_plan["use_ground_plan_roads"])
    if isinstance(site_plan.get("ground_plan_image"), str) and site_plan["ground_plan_image"].strip():
        g_rel = site_plan["ground_plan_image"].strip()
        cfg["ground_plan_image"] = g_rel if os.path.isabs(g_rel) else os.path.join(intake_dir, g_rel)
    if isinstance(site_plan.get("floor_plan_image"), str) and site_plan["floor_plan_image"].strip():
        fp_rel = site_plan["floor_plan_image"].strip()
        cfg["floor_plan_image"] = fp_rel if os.path.isabs(fp_rel) else os.path.join(intake_dir, fp_rel)
    if isinstance(site_plan.get("floor_plan_by_floor"), dict):
        fp_map = {}
        for fk, fval in site_plan["floor_plan_by_floor"].items():
            if isinstance(fval, str) and fval.strip():
                fp_rel = fval.strip()
                fp_map[str(fk).strip().upper()] = fp_rel if os.path.isabs(fp_rel) else os.path.join(intake_dir, fp_rel)
        if fp_map:
            cfg["floor_plan_by_floor"] = fp_map
    if isinstance(site_plan.get("floor_plan_uv"), dict):
        cfg["floor_plan_uv"] = site_plan["floor_plan_uv"]
    if isinstance(site_plan.get("ground_uv_corners_m"), list) and len(site_plan["ground_uv_corners_m"]) == 4:
        cfg["ground_uv_corners_m"] = site_plan["ground_uv_corners_m"]
    if isinstance(site_plan.get("decor_houses_m"), list):
        cfg["decor_houses_m"] = site_plan["decor_houses_m"]
    if isinstance(site_plan.get("highrise_facade"), dict):
        cfg["highrise_facade"] = site_plan["highrise_facade"]
    if isinstance(site_plan.get("podium_blocks_m"), list):
        cfg["podium_blocks_m"] = site_plan["podium_blocks_m"]
    if isinstance(site_plan.get("parcel_polygon_m"), list) and len(site_plan["parcel_polygon_m"]) >= 3:
        cfg["parcel_polygon_m"] = site_plan["parcel_polygon_m"]
    if isinstance(site_plan.get("camera_center_m"), list) and len(site_plan["camera_center_m"]) == 2:
        cfg["camera_center_m"] = site_plan["camera_center_m"]
    if isinstance(site_plan.get("camera_initial_offset_m"), list) and len(site_plan["camera_initial_offset_m"]) == 3:
        cfg["camera_initial_offset_m"] = site_plan["camera_initial_offset_m"]
    if site_plan.get("map_zoom") is not None:
        cfg["map_zoom"] = float(site_plan["map_zoom"])
    if site_plan.get("map_bearing") is not None:
        cfg["map_bearing"] = float(site_plan["map_bearing"])
    if isinstance(site_plan.get("road_segments_m"), list):
        cfg["road_segments_m"] = site_plan["road_segments_m"]
    if isinstance(site_plan.get("road_boxes_m"), list):
        cfg["road_boxes_m"] = site_plan["road_boxes_m"]
    if isinstance(site_plan.get("plaza_paving_m"), list):
        cfg["plaza_paving_m"] = site_plan["plaza_paving_m"]
    if isinstance(site_plan.get("landscape_water_m"), list):
        cfg["landscape_water_m"] = site_plan["landscape_water_m"]
    if isinstance(site_plan.get("decor_buildings_m"), list):
        cfg["decor_buildings_m"] = site_plan["decor_buildings_m"]
    if isinstance(site_plan.get("trees"), list):
        cfg["trees"] = site_plan["trees"]
    if isinstance(site_plan.get("amenities"), list) and site_plan["amenities"]:
        sp_am = []
        for ai, am in enumerate(site_plan["amenities"]):
            if not isinstance(am, dict):
                continue
            alabel = str(am.get("label") or am.get("name") or f"Amenity {ai + 1}").strip()
            akey = safe_node_id(am.get("key") or f"am-{ai + 1}").lower()
            sp_item = {
                "key": akey,
                "label": alabel,
                "kind": str(am.get("kind") or _infer_amenity_kind(alabel)),
                "position_m": [float(v) for v in (am.get("position_m") or [0.0, 0.0, 0.0])],
                "size_m": [float(v) for v in (am.get("size_m") or [16.0, 12.0, 2.5])],
                "order": int(am.get("order", ai + 1)),
                "priority": int(am.get("priority", 1 if ai < 3 else 2)),
            }
            if am.get("yaw_deg") is not None:
                sp_item["yaw_deg"] = float(am["yaw_deg"])
            if am.get("style"):
                sp_item["style"] = str(am["style"])
            if am.get("description"):
                sp_item["description"] = str(am["description"])
            sp_am.append(sp_item)
        if sp_am:
            cfg["amenities"] = sp_am
            amenities_cfg = sp_am
    am_layout = site_plan.get("amenities_layout")
    if isinstance(am_layout, list) and amenities_cfg:
        for ai, am_item in enumerate(amenities_cfg):
            if ai < len(am_layout) and isinstance(am_layout[ai], dict):
                ov = am_layout[ai]
                if isinstance(ov.get("position_m"), list):
                    am_item["position_m"] = [float(v) for v in ov["position_m"]]
                if isinstance(ov.get("size_m"), list):
                    am_item["size_m"] = [float(v) for v in ov["size_m"]]
                if ov.get("yaw_deg") is not None:
                    am_item["yaw_deg"] = float(ov["yaw_deg"])
                if ov.get("kind"):
                    am_item["kind"] = str(ov["kind"])
    return amenities_cfg


def _infer_amenity_kind(label: str) -> str:
    low = label.lower()
    if any(w in low for w in ("bể bơi", "be boi", "pool", "swim")):
        return "resort-pool"
    if any(w in low for w in ("club", "hội quán", "sảnh", "lobby")):
        return "clubhouse"
    if any(w in low for w in ("pickle", "tennis", "thể thao", "sân", "sport", "court")):
        return "sport-courts"
    if any(w in low for w in ("trường", "mầm non", "school", "campus")):
        return "school-campus"
    if any(w in low for w in ("trẻ em", "kids", "playground")):
        return "kids-playground"
    return "park-plaza"


def _natural_sort_key(raw_key: str):
    m_num = re.fullmatch(r"([A-Za-z_-]*?)(\d+)", str(raw_key).strip())
    return (0, m_num.group(1), int(m_num.group(2))) if m_num else (1, str(raw_key), 0)


def _closest_point_on_seg_xz(px: float, pz: float, x0: float, z0: float, x1: float, z1: float) -> tuple[float, float, float]:
    dx, dz = x1 - x0, z1 - z0
    l2 = dx * dx + dz * dz
    if l2 <= 1e-9:
        return x0, z0, math.hypot(px - x0, pz - z0)
    t = max(0.0, min(1.0, ((px - x0) * dx + (pz - z0) * dz) / l2))
    cx, cz = x0 + t * dx, z0 + t * dz
    return cx, cz, math.hypot(px - cx, pz - cz)


def _layout_zone_strip(zk: str, zu: list[dict], spec: dict) -> dict:
    p0 = spec["start_m"]
    p1 = spec["end_m"]
    x0, z0 = float(p0[0]), float(p0[1])
    x1, z1 = float(p1[0]), float(p1[1])
    dx, dz = x1 - x0, z1 - z0
    strip_len = max(6.0, math.hypot(dx, dz))
    tx, tz = (dx / strip_len, dz / strip_len) if math.hypot(dx, dz) > 1e-6 else (1.0, 0.0)
    nx, nz = -tz, tx
    yaw_deg = round(math.degrees(math.atan2(tz, tx)), 2)

    u_rows = max(1, int(spec.get("rows", 1)))
    u_cols = max(1, math.ceil(len(zu) / float(u_rows)))
    is_villa = zk.startswith("BT") or any(u.get("kind") == "villa" for u in zu)
    is_shop = zk.startswith("SH") or any(u.get("kind") == "shophouse" for u in zu)
    gap_x = float(spec.get("gap_m", 2.0 if is_villa else 0.7))
    row_gap = float(spec.get("row_gap_m", 3.2))
    max_lw = float(spec.get("max_lot_w_m", 11.5 if is_villa else 7.2))
    raw_lw = (strip_len - max(0, u_cols - 1) * gap_x) / float(u_cols)
    lw = round(max(3.6, min(max_lw, raw_lw)), 2)
    ld = float(spec.get("lot_depth_m", 14.0 if is_villa else (14.5 if is_shop else 13.0)))
    lh = float(spec.get("lot_height_m", 10.5 if is_villa else (14.5 if is_shop else 12.2)))

    used_len = u_cols * lw + max(0, u_cols - 1) * gap_x
    mx, mz = (x0 + x1) / 2.0, (z0 + z1) / 2.0
    placed_units = []
    for ui, u in enumerate(zu):
        ur, uc = divmod(ui, u_cols)
        along = -used_len / 2.0 + lw / 2.0 + uc * (lw + gap_x)
        across = (ur - (u_rows - 1) / 2.0) * (ld + row_gap)
        ux = round(mx + along * tx + across * nx, 2)
        uz = round(mz + along * tz + across * nz, 2)
        u_copy = dict(u)
        u_copy["center_m"] = [ux, uz]
        u_copy["size_m"] = [lw, ld, lh]
        u_copy["yaw_deg"] = yaw_deg
        if u_rows >= 2:
            u_copy["front_sign"] = -1.0 if ur == 0 else 1.0
        placed_units.append(u_copy)

    default_lbl = f"Khu Biệt thự {zk}" if zk.startswith("BT") else (f"Khu Shophouse {zk}" if zk.startswith("SH") else f"Phân khu {zk}")
    return {
        "key": zk,
        "label": spec.get("label") or default_lbl,
        "center_m": [round(mx, 2), round(mz, 2)],
        "yaw_deg": yaw_deg,
        "units": placed_units,
    }


def _auto_georef_lowrise_from_osm(osm: dict, total_w: float, total_d: float) -> tuple[float, float, float, list[list[float]] | None]:
    roads = osm.get("roads") if isinstance(osm, dict) else None
    if not isinstance(roads, list) or not roads:
        return 0.0, 0.0, 0.0, None

    best_major = None
    for r in roads:
        hw = str(r.get("highway") or "")
        if hw not in ("motorway", "trunk", "primary"):
            continue
        pts = r.get("points_m") or []
        rw = float(r.get("width_m", 12.0))
        for i in range(len(pts) - 1):
            x0, z0 = float(pts[i][0]), float(pts[i][1])
            x1, z1 = float(pts[i + 1][0]), float(pts[i + 1][1])
            if math.hypot(x1 - x0, z1 - z0) < 6.0:
                continue
            cx, cz, dist = _closest_point_on_seg_xz(0.0, 0.0, x0, z0, x1, z1)
            if best_major is None or dist < best_major[0]:
                best_major = (dist, cx, cz, x0, z0, x1, z1, rw)

    half_span = max(total_w, total_d) * 0.5 + 24.0
    if best_major is not None and best_major[0] < half_span:
        dist, cpx, cpz, x0, z0, x1, z1, rw = best_major
        seg_len = math.hypot(x1 - x0, z1 - z0)
        rtx, rtz = (x1 - x0) / seg_len, (z1 - z0) / seg_len
        n1 = (-rtz, rtx)
        n2 = (rtz, -rtx)
        if dist >= 1.5:
            inx, inz = n1 if (n1[0] * (-cpx) + n1[1] * (-cpz)) >= 0.0 else n2
        else:
            score1 = score2 = 0
            for r in roads:
                if str(r.get("highway") or "") in ("motorway", "trunk", "primary"):
                    continue
                for p in (r.get("points_m") or [])[:6]:
                    vx, vz = float(p[0]) - cpx, float(p[1]) - cpz
                    if math.hypot(vx, vz) < 380.0:
                        if vx * n1[0] + vz * n1[1] > 8.0:
                            score1 += 1
                        elif vx * n2[0] + vz * n2[1] > 8.0:
                            score2 += 1
            inx, inz = n1 if score1 >= score2 else n2
        tx, tz = inz, -inx
        yaw_deg = round(math.degrees(math.atan2(tz, tx)), 2)
        s_road = cpx * inx + cpz * inz
        clearance = rw / 2.0 + 5.0
        front_s = max(s_road + clearance, -6.0)
        pad_w = total_w / 2.0 + 22.0
        depth_d = total_d + 44.0
        sc_s = front_s + depth_d / 2.0
        scx, scz = round(inx * sc_s, 2), round(inz * sc_s, 2)
        s0 = min(-3.0, front_s)
        s1 = front_s + depth_d
        poly = [
            [round(-pad_w * tx + s0 * inx, 2), round(-pad_w * tz + s0 * inz, 2)],
            [round(pad_w * tx + s0 * inx, 2), round(pad_w * tz + s0 * inz, 2)],
            [round(pad_w * tx + s1 * inx, 2), round(pad_w * tz + s1 * inz, 2)],
            [round(-pad_w * tx + s1 * inx, 2), round(-pad_w * tz + s1 * inz, 2)],
        ]
        return scx, scz, yaw_deg, poly

    best_local = None
    for r in roads:
        hw = str(r.get("highway") or "")
        if hw not in ("secondary", "tertiary", "residential"):
            continue
        pts = r.get("points_m") or []
        for i in range(len(pts) - 1):
            x0, z0 = float(pts[i][0]), float(pts[i][1])
            x1, z1 = float(pts[i + 1][0]), float(pts[i + 1][1])
            slen = math.hypot(x1 - x0, z1 - z0)
            if slen < 35.0:
                continue
            _, _, dist = _closest_point_on_seg_xz(0.0, 0.0, x0, z0, x1, z1)
            if dist <= 165.0 and (best_local is None or dist < best_local[0]):
                best_local = (dist, x1 - x0, z1 - z0)
    if best_local is not None:
        _, dx, dz = best_local
        yaw_deg = round(math.degrees(math.atan2(dz, dx)), 2)
        pw, pd = total_w / 2.0 + 18.0, total_d / 2.0 + 18.0
        poly = []
        for lx, lz in ((-pw, -pd), (pw, -pd), (pw, pd), (-pw, pd)):
            rx, rz = _rot_xz(lx, lz, yaw_deg)
            poly.append([round(rx, 2), round(rz, 2)])
        return 0.0, 0.0, yaw_deg, poly
    return 0.0, 0.0, 0.0, None


def _cfg_from_intake_dir(intake_dir: str) -> dict:
    def _load(fn: str, default):
        p = os.path.join(intake_dir, fn)
        if not os.path.isfile(p):
            return default
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)

    project = _load("project.json", {})
    units = _load("units.json", [])
    b_raw = _load("buildings.json", {})
    map_data = _load("map.json", {})
    osm = _load("osm_context.json", {})
    manifest = _load("intake-manifest.json", {})
    site_plan = _load("site_plan.json", None)

    slug = project.get("slug") or manifest.get("slug") or os.path.basename(intake_dir)
    typology = manifest.get("typology") or ("lowrise" if any(u.get("zone") for u in units) else "highrise")
    lat = float(project.get("latitude") or (manifest.get("origin_geo") or {}).get("lat"))
    lng = float(project.get("longitude") or (manifest.get("origin_geo") or {}).get("lng"))

    b_meta: dict[str, dict] = {}
    for b_item in (b_raw.get("buildings") if isinstance(b_raw, dict) else []) or project.get("buildings") or []:
        if isinstance(b_item, dict):
            bk = str(b_item.get("code") or b_item.get("slug") or b_item.get("name") or "").strip()
            if bk:
                b_meta[bk] = b_item

    cfg: dict = {
        "slug": slug,
        "name": project.get("display_name") or project.get("name") or slug,
        "developer": project.get("investor_name") or project.get("developer_name") or "PropTech",
        "typology": typology,
        "meta_kind": "production",
        "origin_geo": {"lat": lat, "lng": lng, "timezone": "Asia/Ho_Chi_Minh"},
        "osm_context": osm,
    }

    raw_amenities = project.get("amenities") if isinstance(project.get("amenities"), list) else []
    amenities_cfg = []
    n_am = len(raw_amenities)
    for ai, am in enumerate(raw_amenities):
        if not isinstance(am, dict):
            continue
        alabel = str(am.get("name") or am.get("label") or f"Amenity {ai + 1}").strip()
        akey = safe_node_id(f"am-{ai + 1}-{am.get('id') or (ai + 1)}").lower()
        kind = _infer_amenity_kind(alabel)
        ax_pos = round((ai - (n_am - 1) / 2.0) * 34.0, 2)
        amenities_cfg.append({
            "key": akey,
            "label": alabel,
            "kind": kind,
            "position_m": [ax_pos, 0.0, 0.0],
            "size_m": [20.0, 14.0, 3.2] if kind in ("clubhouse", "school-campus") else [18.0, 12.0, 1.8],
            "order": ai + 1,
            "priority": 1 if ai < 2 else 2,
        })
    if amenities_cfg:
        cfg["amenities"] = amenities_cfg

    max_extent_x = 160.0
    max_extent_z = 140.0

    if typology in ("highrise", "mixed"):
        by_b: dict[str, list[dict]] = {}
        for u in units:
            if u.get("building"):
                by_b.setdefault(str(u["building"]), []).append(u)
        buildings_cfg = []
        nb = max(1, len(by_b))
        for idx, (bkey, bl_units) in enumerate(sorted(by_b.items(), key=lambda kv: _natural_sort_key(kv[0]))):
            floors_seen = sorted({str(u["floor"]) for u in bl_units}, key=_natural_sort_key)
            axes_seen = sorted({str(u["axis"]) for u in bl_units}, key=_natural_sort_key)
            floors = [{"key": fk, "label": f"Tầng {fk}", "base_m": round(fi * 3.3, 2), "height_m": 3.3} for fi, fk in enumerate(floors_seen)]
            axes = [{"key": ak, "label": f"Trục {ak}"} for ak in axes_seen]
            cols_ax = max(2, math.ceil(len(axes_seen) / 2.0))
            tw = max(30.0, min(68.0, cols_ax * 7.2 + 4.0))
            td = 28.0
            bx = round((idx - (nb - 1) / 2.0) * (tw + 26.0), 2)
            bz = -42.0 if amenities_cfg else 0.0
            meta_b = b_meta.get(bkey, {})
            blabel = meta_b.get("display_name") or meta_b.get("name") or f"Tòa {bkey}"
            buildings_cfg.append({
                "key": bkey,
                "label": blabel,
                "center_m": [bx, bz],
                "width_m": tw,
                "depth_m": td,
                "floors": floors,
                "axes": axes,
                "units": bl_units,
            })
            max_extent_x = max(max_extent_x, abs(bx) + tw / 2.0 + 45.0)
            max_extent_z = max(max_extent_z, abs(bz) + td / 2.0 + 55.0)
        cfg["buildings"] = buildings_cfg
        if isinstance(site_plan, dict):
            amenities_cfg = _apply_site_plan_common(cfg, site_plan, intake_dir, amenities_cfg)
            for b_cfg in buildings_cfg:
                bx, bz = b_cfg["center_m"]
                max_extent_x = max(max_extent_x, abs(float(bx)) + float(b_cfg["width_m"]) / 2.0 + 45.0)
                max_extent_z = max(max_extent_z, abs(float(bz)) + float(b_cfg["depth_m"]) / 2.0 + 55.0)
            for pt in cfg.get("parcel_polygon_m") or []:
                max_extent_x = max(max_extent_x, abs(float(pt[0])) + 45.0)
                max_extent_z = max(max_extent_z, abs(float(pt[1])) + 45.0)

    if typology in ("lowrise", "mixed"):
        by_z: dict[str, list[dict]] = {}
        for u in units:
            if u.get("zone"):
                by_z.setdefault(str(u["zone"]), []).append(u)

        zones_layout_plan = site_plan.get("zones_layout") if isinstance(site_plan, dict) and isinstance(site_plan.get("zones_layout"), dict) else None
        units_placement_plan = site_plan.get("units_placement_m") if isinstance(site_plan, dict) and isinstance(site_plan.get("units_placement_m"), dict) else None
        if zones_layout_plan or units_placement_plan:
            zones_cfg = []
            for zk in sorted(by_z.keys(), key=_natural_sort_key):
                zu = sorted(by_z[zk], key=lambda u: _natural_sort_key(u["unit_code"]))
                if units_placement_plan and any(u["unit_code"].upper() in units_placement_plan for u in zu):
                    placed_u = []
                    for u in zu:
                        up = units_placement_plan.get(u["unit_code"].upper()) or {}
                        u_copy = dict(u)
                        if up.get("center_m"):
                            u_copy["center_m"] = [float(up["center_m"][0]), float(up["center_m"][1])]
                        if up.get("size_m"):
                            u_copy["size_m"] = [float(v) for v in up["size_m"]]
                        if up.get("yaw_deg") is not None:
                            u_copy["yaw_deg"] = float(up["yaw_deg"])
                        if up.get("front_sign") is not None:
                            u_copy["front_sign"] = float(up["front_sign"])
                        if up.get("kind"):
                            u_copy["kind"] = str(up["kind"])
                        if up.get("contiguous") is not None:
                            u_copy["contiguous"] = bool(up["contiguous"])
                        if up.get("corner") is not None:
                            u_copy["corner"] = bool(up["corner"])
                        placed_u.append(u_copy)
                    z_spec = (zones_layout_plan or {}).get(zk) or {}
                    cx_z = sum(u["center_m"][0] for u in placed_u if u.get("center_m")) / max(1, len(placed_u))
                    cz_z = sum(u["center_m"][1] for u in placed_u if u.get("center_m")) / max(1, len(placed_u))
                    if isinstance(z_spec.get("center_m"), list) and len(z_spec["center_m"]) == 2:
                        cx_z, cz_z = float(z_spec["center_m"][0]), float(z_spec["center_m"][1])
                    z_obj = {
                        "key": zk,
                        "label": z_spec.get("label") or f"Shophouse {zk}",
                        "center_m": [round(cx_z, 2), round(cz_z, 2)],
                        "yaw_deg": float(z_spec.get("yaw_deg", placed_u[0].get("yaw_deg", 0.0) if placed_u else 0.0)),
                        "units": placed_u,
                    }
                elif zones_layout_plan and zk in zones_layout_plan:
                    z_obj = _layout_zone_strip(zk, zu, zones_layout_plan[zk])
                else:
                    z_obj = _layout_zone_strip(zk, zu, {"start_m": [-30.0, 0.0], "end_m": [30.0, 0.0], "rows": 1})
                zones_cfg.append(z_obj)
            cfg["zones"] = zones_cfg
            amenities_cfg = _apply_site_plan_common(cfg, site_plan, intake_dir, amenities_cfg)
            all_pts = list(cfg.get("parcel_polygon_m") or [])
            for z_obj in zones_cfg:
                all_pts.append(z_obj["center_m"])
            if all_pts:
                xs_all = [float(p[0]) for p in all_pts] + [0.0]
                zs_all = [float(p[1]) for p in all_pts] + [0.0]
                cfg["bounds_m"] = {
                    "min_x": round(min(xs_all) - 45.0, 1),
                    "max_x": round(max(xs_all) + 45.0, 1),
                    "min_z": round(min(zs_all) - 45.0, 1),
                    "max_z": round(max(zs_all) + 45.0, 1),
                }
                return cfg

        pin_xy: dict[str, tuple[float, float]] = {}
        if isinstance(map_data, dict):
            for layer in map_data.get("layers") or []:
                if not isinstance(layer, dict):
                    continue
                for pin in layer.get("unit_pins") or []:
                    if not isinstance(pin, dict):
                        continue
                    pcode = re.sub(r"\s+", "", str(pin.get("unit_number") or pin.get("unitCode") or "")).upper()
                    if pcode and pin.get("x") is not None and pin.get("y") is not None:
                        pin_xy[pcode] = (float(pin["x"]), float(pin["y"]))
        zone_keys = sorted(by_z.keys(), key=_natural_sort_key)
        if pin_xy:
            def _zone_order(zk: str):
                pts = [pin_xy[u["unit_code"]] for u in by_z[zk] if u["unit_code"] in pin_xy]
                if pts:
                    avg_y = sum(p[1] for p in pts) / len(pts)
                    avg_x = sum(p[0] for p in pts) / len(pts)
                    return (0, round(avg_y / 20.0), avg_x, _natural_sort_key(zk))
                return (1, 0, 0.0, _natural_sort_key(zk))
            zone_keys = sorted(by_z.keys(), key=_zone_order)

        nz = max(1, len(zone_keys))
        z_cols = max(1, min(5, math.ceil(math.sqrt(nz * 1.25))))
        z_rows = max(1, math.ceil(nz / z_cols))

        block_specs = []
        for zk in zone_keys:
            zu = sorted(by_z[zk], key=lambda u: _natural_sort_key(u["unit_code"]))
            u_cols = max(1, min(len(zu), 6))
            u_rows = max(1, math.ceil(len(zu) / u_cols))
            is_villa = zk.startswith("BT") or any(u.get("kind") == "villa" for u in zu)
            is_shop = zk.startswith("SH") or any(u.get("kind") == "shophouse" for u in zu)
            lw = 10.0 if is_villa else (6.5 if is_shop else 6.0)
            ld = 14.0 if is_villa else (15.0 if is_shop else 13.5)
            lh = 10.2 if is_villa else (14.2 if is_shop else 10.8)
            gap_x = 2.4 if is_villa else 0.8
            gap_z = 4.5
            bw = u_cols * lw + max(0, u_cols - 1) * gap_x
            bd = u_rows * ld + max(0, u_rows - 1) * gap_z
            block_specs.append((zk, zu, u_cols, u_rows, lw, ld, lh, gap_x, gap_z, bw, bd))

        col_widths = [0.0] * z_cols
        row_depths = [0.0] * z_rows
        for idx, spec in enumerate(block_specs):
            r_i, c_i = divmod(idx, z_cols)
            col_widths[c_i] = max(col_widths[c_i], spec[9])
            row_depths[r_i] = max(row_depths[r_i], spec[10])

        avenue_w = 14.0
        plaza_gap = 34.0 if amenities_cfg else 0.0
        total_w = sum(col_widths) + max(0, z_cols - 1) * avenue_w
        half_row = z_rows // 2
        total_d = sum(row_depths) + max(0, z_rows - 1) * avenue_w + (plaza_gap if z_rows > 1 else 28.0)
        scx, scz, site_yaw, auto_poly = _auto_georef_lowrise_from_osm(osm, total_w, total_d)
        if auto_poly:
            cfg["parcel_polygon_m"] = auto_poly
            cfg["camera_center_m"] = [scx, scz]

        def _to_world_xz(lx: float, lz: float) -> tuple[float, float]:
            rx, rz = _rot_xz(lx, lz, site_yaw)
            return round(scx + rx, 2), round(scz + rz, 2)

        if amenities_cfg and (abs(scx) > 1e-3 or abs(scz) > 1e-3 or abs(site_yaw) > 1e-3):
            for ai, am_item in enumerate(amenities_cfg):
                ax_local = (ai - (len(amenities_cfg) - 1) / 2.0) * 34.0
                wx, wz = _to_world_xz(ax_local, 0.0)
                am_item["position_m"] = [wx, 0.0, wz]
                if abs(site_yaw) > 1e-3:
                    am_item["yaw_deg"] = site_yaw

        col_centers = []
        cur_x = -total_w / 2.0
        for cw in col_widths:
            col_centers.append(cur_x + cw / 2.0)
            cur_x += cw + avenue_w

        row_centers = []
        if z_rows == 1:
            row_centers.append(36.0 if amenities_cfg else 0.0)
        else:
            north_d = sum(row_depths[:half_row]) + max(0, half_row - 1) * avenue_w
            cur_z = -(plaza_gap / 2.0 + avenue_w / 2.0 + north_d)
            for r_i in range(z_rows):
                if r_i == half_row:
                    cur_z = plaza_gap / 2.0 + avenue_w / 2.0
                rd = row_depths[r_i]
                row_centers.append(cur_z + rd / 2.0)
                cur_z += rd + avenue_w

        zones_cfg = []
        wx0, wz0 = _to_world_xz(0.0, 0.0)
        road_boxes: list[tuple] = [(wx0, 0.02, wz0, total_w + 36.0, 0.04, 10.0, site_yaw) if abs(site_yaw) > 1e-3 else (wx0, 0.02, wz0, total_w + 36.0, 0.04, 10.0)]
        tree_items = []
        for tx_l in range(int(-total_w // 2), int(total_w // 2) + 1, 22):
            tx1, tz1 = _to_world_xz(float(tx_l), -11.0)
            tx2, tz2 = _to_world_xz(float(tx_l), 11.0)
            tree_items.append({"species": "shade-broadleaf", "position_m": [tx1, 0.0, tz1], "scale": 1.05})
            tree_items.append({"species": "shade-broadleaf", "position_m": [tx2, 0.0, tz2], "scale": 1.05})

        for c_i in range(z_cols - 1):
            rx = (col_centers[c_i] + col_widths[c_i] / 2.0 + col_centers[c_i + 1] - col_widths[c_i + 1] / 2.0) / 2.0
            rwx, rwz = _to_world_xz(rx, 0.0)
            road_boxes.append((rwx, 0.02, rwz, 8.5, 0.04, total_d + 36.0, site_yaw) if abs(site_yaw) > 1e-3 else (rwx, 0.02, rwz, 8.5, 0.04, total_d + 36.0))
        for r_i in range(z_rows):
            rz_edge = row_centers[r_i] + row_depths[r_i] / 2.0 + avenue_w / 2.0
            rwx, rwz = _to_world_xz(0.0, rz_edge)
            road_boxes.append((rwx, 0.02, rwz, total_w + 36.0, 0.04, 8.0, site_yaw) if abs(site_yaw) > 1e-3 else (rwx, 0.02, rwz, total_w + 36.0, 0.04, 8.0))

        all_world_pts: list[tuple[float, float]] = [(0.0, 0.0)]
        if auto_poly:
            all_world_pts.extend((float(p[0]), float(p[1])) for p in auto_poly)
        for idx, (zk, zu, u_cols, u_rows, lw, ld, lh, gap_x, gap_z, bw, bd) in enumerate(block_specs):
            r_i, c_i = divmod(idx, z_cols)
            l_zcx = col_centers[c_i]
            l_zcz = row_centers[r_i]
            zcx, zcz = _to_world_xz(l_zcx, l_zcz)
            placed_units = []
            for ui, u in enumerate(zu):
                ur, uc = divmod(ui, u_cols)
                l_ux = l_zcx - bw / 2.0 + lw / 2.0 + uc * (lw + gap_x)
                l_uz = l_zcz - bd / 2.0 + ld / 2.0 + ur * (ld + gap_z)
                ux, uz = _to_world_xz(l_ux, l_uz)
                u_copy = dict(u)
                u_copy["center_m"] = [ux, uz]
                u_copy["size_m"] = [lw, ld, lh]
                if abs(site_yaw) > 1e-3:
                    u_copy["yaw_deg"] = site_yaw
                placed_units.append(u_copy)
                all_world_pts.append((ux, uz))
            zlabel = f"Khu Biệt thự {zk}" if zk.startswith("BT") else (f"Khu Shophouse {zk}" if zk.startswith("SH") else f"Phân khu {zk}")
            z_item: dict = {
                "key": zk,
                "label": zlabel,
                "center_m": [zcx, zcz],
                "units": placed_units,
            }
            if abs(site_yaw) > 1e-3:
                z_item["yaw_deg"] = site_yaw
            zones_cfg.append(z_item)
            max_extent_x = max(max_extent_x, abs(zcx) + bw / 2.0 + 40.0)
            max_extent_z = max(max_extent_z, abs(zcz) + bd / 2.0 + 40.0)

        cfg["zones"] = zones_cfg
        cfg["road_boxes_m"] = road_boxes
        if tree_items:
            cfg["trees"] = tree_items[:60]
        if auto_poly:
            xs_w = [p[0] for p in all_world_pts]
            zs_w = [p[1] for p in all_world_pts]
            cfg["bounds_m"] = {
                "min_x": round(min(xs_w) - 45.0, 1),
                "max_x": round(max(xs_w) + 45.0, 1),
                "min_z": round(min(zs_w) - 45.0, 1),
                "max_z": round(max(zs_w) + 45.0, 1),
            }
            return cfg

    cfg["bounds_m"] = {
        "min_x": round(-max_extent_x, 1),
        "max_x": round(max_extent_x, 1),
        "min_z": round(-max_extent_z, 1),
        "max_z": round(max_extent_z, 1),
    }
    return cfg


def generate_from_config(config_or_intake_path: str, out_dir: str, with_preview_media: bool = False, lint_input: bool = True) -> dict:
    if lint_input:
        rep = lint_io.lint_input(config_or_intake_path)
        if rep.errors:
            raise lint_io.InputLintError(rep)
    if os.path.isdir(config_or_intake_path):
        cfg = _cfg_from_intake_dir(config_or_intake_path)
    else:
        with open(config_or_intake_path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    behavior = _default_behavior_skeleton(cfg, with_preview_media=with_preview_media)
    return finalize_bundle(behavior, out_dir, cfg=cfg, osm_ctx=cfg.get("osm_context"), with_preview_media=with_preview_media)


def rebuild_from_behavior_dir(bundle_dir: str, with_preview_media: bool = False) -> dict:
    bp = os.path.join(bundle_dir, "behavior.json")
    with open(bp, encoding="utf-8") as fh:
        behavior = json.load(fh)
    return finalize_bundle(behavior, bundle_dir, with_preview_media=with_preview_media)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", help="Đường dẫn file config JSON hoặc thư mục intake (từ fetch_project_inputs.py)")
    ap.add_argument("--out", required=True, help="Thư mục xuất gói 3D chuẩn")
    ap.add_argument("--with-preview-media", action="store_true", help="Sinh kèm ảnh xem trước 2D rời (layouts/, amenities/) cho bản demo không có CMS")
    ap.add_argument("--json", action="store_true", help="In JSON kết quả")
    ap.add_argument("--skip-input-lint", action="store_true", help="Bỏ qua cổng lint_input (mặc định bật: chặn đầu vào thiếu/sai trước khi dựng)")
    args = ap.parse_args(argv)

    try:
        res = generate_from_config(args.source, os.path.abspath(args.out), with_preview_media=args.with_preview_media, lint_input=not args.skip_input_lint)
    except lint_io.InputLintError as exc:
        if args.json:
            print(json.dumps(exc.report.to_dict("input", args.source, False), ensure_ascii=False, indent=2))
        else:
            lint_io.print_report(exc.report, "input", args.source, False)
            print("Dừng: sửa đầu vào (hoặc hỏi người dùng theo ASK USER) rồi chạy lại; chỉ dùng --skip-input-lint khi đã hiểu rủi ro.", file=sys.stderr)
        return 3
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        m = res["validation_report"]["measurements"]
        print("Sinh gói %s -> ok=%s, project=%s tris, draw_calls=%s, zip=%s (%d bytes)" % (
            res["out_dir"], res["ok"],
            m.get("project", {}).get("triangles"),
            m.get("total", {}).get("draw_calls_visible"),
            os.path.basename(res["zip_path"]),
            res["build_report"]["zip_bytes"],
        ))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
