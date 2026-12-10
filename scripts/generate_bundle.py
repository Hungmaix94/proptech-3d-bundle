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

import lint_io  # noqa: E402
import package_cms_zip  # noqa: E402
import validate_bundle as vb  # noqa: E402

QUADRANT = [(1, -1), (1, 1), (-1, 1), (-1, -1)]
LOT_W, LOT_D, LOT_H = 8.0, 12.0, 7.5
TOWER_W, TOWER_D = 30.0, 30.0
UNIT_W = 12.0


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


def make_clean_png(width: int, height: int, pattern: str = "ground") -> bytes:
    """Sinh PNG 8-bit RGB sạch viền (< 2% điểm trắng ở viền 8px) bằng stdlib."""
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            if pattern == "facade":
                wx = (x % 16) in range(3, 13)
                wy = (y % 16) in range(3, 12)
                if y < 6 or y >= height - 6:
                    rgb = (210, 205, 195)
                elif wx and wy:
                    rgb = (78, 118, 152)
                elif (y % 16) in (0, 1):
                    rgb = (224, 218, 206)
                else:
                    rgb = (196, 188, 174)
            elif pattern == "layout":
                border = x < 6 or x >= width - 6 or y < 6 or y >= height - 6
                grid = (x % 24 == 0) or (y % 24 == 0)
                if border:
                    rgb = (74, 88, 102)
                elif grid:
                    rgb = (176, 188, 198)
                else:
                    rgb = (216, 222, 226)
            elif pattern == "amenity":
                border = x < 6 or x >= width - 6 or y < 6 or y >= height - 6
                if border:
                    rgb = (68, 116, 94)
                elif (x + y) % 18 < 9:
                    rgb = (104, 168, 146)
                else:
                    rgb = (86, 148, 128)
            else:  # ground
                border = x < 10 or x >= width - 10 or y < 10 or y >= height - 10
                road = abs(x - width // 2) < 6 or abs(y - height // 2) < 6
                if border:
                    rgb = (96, 122, 86)
                elif road:
                    rgb = (130, 134, 138)
                else:
                    rgb = (118, 146, 102)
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


class RichGlbBuilder(vb.GlbBuilder):
    """Mở rộng GlbBuilder với NORMAL, TEXCOORD_0 và đa giác phẳng."""

    def material(self, rgba, metallic=0.0, roughness=0.8, texture: int | None = None, double_sided: bool = False) -> int:
        pbr = {"baseColorFactor": list(rgba), "metallicFactor": metallic, "roughnessFactor": roughness}
        if texture is not None:
            pbr["baseColorTexture"] = {"index": texture}
        mat: dict = {"name": "mat_%d" % len(self.materials), "pbrMetallicRoughness": pbr}
        if len(rgba) >= 4 and rgba[3] < 0.999:
            mat["alphaMode"] = "BLEND"
        if double_sided:
            mat["doubleSided"] = True
        self.materials.append(mat)
        return len(self.materials) - 1

    def _add_mesh_buffers(
        self,
        positions: list[tuple[float, float, float]],
        normals: list[tuple[float, float, float]],
        uvs: list[tuple[float, float]],
        indices: list[int],
        material: int,
    ) -> int:
        pos_blob = b"".join(struct.pack("<fff", *p) for p in positions)
        nrm_blob = b"".join(struct.pack("<fff", *n) for n in normals)
        uv_blob = b"".join(struct.pack("<ff", *u) for u in uvs)
        use32 = len(positions) > 65535
        idx_blob = b"".join(struct.pack("<I" if use32 else "<H", i) for i in indices)

        xs, ys, zs = zip(*positions)
        pos_bv = self._buffer_view(pos_blob, 34962)
        nrm_bv = self._buffer_view(nrm_blob, 34962)
        uv_bv = self._buffer_view(uv_blob, 34962)
        idx_bv = self._buffer_view(idx_blob, 34963)

        self.accessors.append({
            "bufferView": pos_bv, "componentType": 5126, "count": len(positions), "type": "VEC3",
            "min": [min(xs), min(ys), min(zs)], "max": [max(xs), max(ys), max(zs)],
        })
        pos_acc = len(self.accessors) - 1
        self.accessors.append({"bufferView": nrm_bv, "componentType": 5126, "count": len(normals), "type": "VEC3"})
        nrm_acc = len(self.accessors) - 1
        self.accessors.append({"bufferView": uv_bv, "componentType": 5126, "count": len(uvs), "type": "VEC2"})
        uv_acc = len(self.accessors) - 1
        self.accessors.append({"bufferView": idx_bv, "componentType": 5125 if use32 else 5123, "count": len(indices), "type": "SCALAR"})
        idx_acc = len(self.accessors) - 1

        self.meshes.append({
            "name": "mesh_%d" % len(self.meshes),
            "primitives": [{
                "attributes": {"POSITION": pos_acc, "NORMAL": nrm_acc, "TEXCOORD_0": uv_acc},
                "indices": idx_acc,
                "material": material,
                "mode": 4,
            }],
        })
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
            prims.append({"attributes": {"POSITION": pa, "NORMAL": na, "TEXCOORD_0": ua}, "indices": ia, "material": mat, "mode": 4})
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
        for i in range(n):
            x0, z0 = pts[i]
            x1, z1 = pts[(i + 1) % n]
            ex, ez = x1 - x0, z1 - z0
            elen = math.hypot(ex, ez)
            if elen < 1e-6:
                continue
            # Outward normal for CCW polygon in (x, z)
            nx, nz = ez / elen, -ex / elen
            u0 = perim / max(1.0, bw) * uv_scale[0]
            perim += elen
            u1 = perim / max(1.0, bw) * uv_scale[0]
            base = len(positions)
            positions.extend([(x0, y0, z0), (x1, y0, z1), (x1, y1, z1), (x0, y1, z0)])
            normals.extend([(nx, 0.0, nz)] * 4)
            uvs.extend([(u0, 0.0), (u1, 0.0), (u1, uv_scale[1]), (u0, uv_scale[1])])
            indices.extend([base, base + 1, base + 2, base, base + 2, base + 3])
        tris = _triangulate_polygon_2d(pts)
        if include_top and tris:
            base = len(positions)
            for x, z in pts:
                positions.append((x, y1, z))
                normals.append((0.0, 1.0, 0.0))
                uvs.append(((x - bx0) / max(1e-6, bw), (z - bz0) / max(1e-6, bd)))
            for ia, ib, ic in tris:
                indices.extend([base + ia, base + ic, base + ib])
        if include_bottom and tris:
            base = len(positions)
            for x, z in pts:
                positions.append((x, y0, z))
                normals.append((0.0, -1.0, 0.0))
                uvs.append(((x - bx0) / max(1e-6, bw), (z - bz0) / max(1e-6, bd)))
            for ia, ib, ic in tris:
                indices.extend([base + ia, base + ib, base + ic])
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

    def node_raw_multi_prim(
        self,
        name: str,
        parts: list[tuple[tuple[list, list, list, list], int]],
        visible: bool = True,
        parent: int | None = None,
        extras: dict | None = None,
    ) -> int:
        prims = []
        for (pos, nrm, uvs, idx), mat in parts:
            if not pos or not idx:
                continue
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
            prims.append({"attributes": {"POSITION": pa, "NORMAL": na, "TEXCOORD_0": ua}, "indices": ia, "material": mat, "mode": 4})
        self.meshes.append({"name": "mesh_%d" % len(self.meshes), "primitives": prims})
        return self._attach_node(name, len(self.meshes) - 1, visible=visible, parent=parent, extras=extras)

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


def _build_amenity_boxes_for_item(a: dict) -> list[tuple]:
    raw_boxes: list[tuple[float, float, float, float, float, float]] = []
    px, py, pz = a.get("position_m", [0.0, 0.0, 0.0])
    w, d, h = a.get("size_m", [18.0, 12.0, 3.0])
    yaw_deg = float(a.get("yaw_deg", 0.0))
    kind = a.get("kind", "park-plaza")
    # Lớp 1: Đế / vỉa bao
    raw_boxes.append((0.0, 0.05, 0.0, w, 0.10, d))
    if kind == "school-campus":
        raw_boxes.append((0.0, h / 2, -d * 0.30, w * 0.86, h, d * 0.28))
        raw_boxes.append((-w * 0.32, h * 0.44, d * 0.08, w * 0.22, h * 0.88, d * 0.52))
        raw_boxes.append((w * 0.32, h * 0.44, d * 0.08, w * 0.22, h * 0.88, d * 0.52))
        raw_boxes.append((0.0, h * 0.42, d * 0.14, 0.18, h * 0.85, 0.18))
    elif kind == "resort-pool":
        raw_boxes.append((0.0, 0.22, 0.0, w * 0.78, 0.28, d * 0.68))
        raw_boxes.append((-w * 0.42, 0.28, 0.0, w * 0.14, 0.36, d * 0.86))
        raw_boxes.append((w * 0.38, 1.50, 0.0, w * 0.22, 2.8, d * 0.45))
    elif kind == "sport-courts":
        raw_boxes.append((0.0, 0.14, 0.0, w * 0.82, 0.08, d * 0.78))
        raw_boxes.append((0.0, 0.55, 0.0, w * 0.80, 0.90, 0.12))
        for sx_m in (-1, 1):
            for sz_m in (-1, 1):
                raw_boxes.append((sx_m * w * 0.44, 4.5, sz_m * d * 0.42, 0.25, 9.0, 0.25))
    elif kind == "kids-playground":
        raw_boxes.append((0.0, 0.12, 0.0, w * 0.72, 0.10, d * 0.72))
        raw_boxes.append((-w * 0.12, 1.9, 0.0, 2.4, 3.8, 2.4))
        raw_boxes.append((w * 0.18, 1.3, 0.0, 4.2, 2.6, 0.4))
        raw_boxes.append((0.0, 4.2, 0.0, w * 0.45, 0.12, d * 0.40))
    else:  # park-plaza / lobby / clubhouse / dome / other
        raw_boxes.append((0.0, 0.25, 0.0, w * 0.42, 0.35, d * 0.42))
        raw_boxes.append((0.0, 2.2, 0.0, 4.5, 0.25, 4.5))
        for sx_m in (-1, 1):
            for sz_m in (-1, 1):
                raw_boxes.append((sx_m * 1.9, 1.1, sz_m * 1.9, 0.22, 2.2, 0.22))
    out: list[tuple] = []
    for dx, dy, dz, sx, sy, sz in raw_boxes:
        rx, rz = _rot_xz(dx, dz, yaw_deg)
        if abs(yaw_deg) > 1e-6:
            out.append((px + rx, py + dy, pz + rz, sx, sy, sz, yaw_deg))
        else:
            out.append((px + rx, py + dy, pz + rz, sx, sy, sz))
    return out


def _build_amenity_boxes(amenities: list[dict]) -> list[tuple[float, float, float, float, float, float]]:
    boxes: list[tuple[float, float, float, float, float, float]] = []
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


def _build_tree_boxes(trees: list[dict]) -> tuple[list, list]:
    trunks, crowns = [], []
    for t in trees:
        px, py, pz = t.get("position_m", [0.0, 0.0, 0.0])
        sc = float(t.get("scale", 1.0))
        species = t.get("species", "shade-broadleaf")
        if species == "coastal-palm":
            trunks.append((px, py + 2.6 * sc, pz, 0.35 * sc, 5.2 * sc, 0.35 * sc))
            for dx, dz in ((1.1, 0), (-1.1, 0), (0, 1.1), (0, -1.1)):
                crowns.append((px + dx * sc, py + 5.2 * sc, pz + dz * sc, 2.1 * sc, 0.45 * sc, 0.8 * sc))
        elif species == "mountain-conifer":
            trunks.append((px, py + 1.4 * sc, pz, 0.4 * sc, 2.8 * sc, 0.4 * sc))
            crowns.append((px, py + 2.9 * sc, pz, 2.6 * sc, 1.8 * sc, 2.6 * sc))
            crowns.append((px, py + 4.3 * sc, pz, 1.9 * sc, 1.6 * sc, 1.9 * sc))
            crowns.append((px, py + 5.4 * sc, pz, 1.1 * sc, 1.2 * sc, 1.1 * sc))
        elif species == "ornamental-hedge":
            crowns.append((px, py + 0.45 * sc, pz, 2.2 * sc, 0.9 * sc, 1.2 * sc))
        else:  # shade-broadleaf / flowering-tree
            trunks.append((px, py + 1.3 * sc, pz, 0.42 * sc, 2.6 * sc, 0.42 * sc))
            for dx, dy, dz, sz in ((0, 3.6, 0, 2.4), (-0.9, 3.1, 0.5, 1.7), (0.9, 3.2, -0.4, 1.7), (0.2, 4.1, 0.5, 1.5)):
                crowns.append((px + dx * sc, py + dy * sc, pz + dz * sc, sz * sc, sz * 0.85 * sc, sz * sc))
    return trunks, crowns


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
        for zi, z in enumerate(cfg.get("zones", [])):
            zkey = z["key"]
            cx, cz = z.get("center_m", [(-50.0 + zi * 100.0), 0.0])
            limg = (z.get("layout_image") or f"layouts/{safe_node_id(zkey)}-grid.png") if with_preview_media else None
            z_entry = {
                "key": zkey,
                "label": z.get("label") or zkey,
                "node": f"ZONE__{safe_node_id(zkey)}",
                "focus_camera": _make_camera_pose([cx, 70.0, cz + 100.0], [cx, 0.0, cz], fov_deg=45.0, duration_ms=1200),
                "label_anchor_m": [round(cx, 3), 14.0, round(cz, 3)],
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


def _build_project_from_behavior(behavior: dict, out_dir: str, cfg: dict | None = None) -> dict[str, list]:
    gb = RichGlbBuilder()
    t_ground = gb.image(make_clean_png(128, 128, "ground"))
    t_facade = gb.image(make_clean_png(128, 128, "facade"))
    t_layout = gb.image(make_clean_png(128, 128, "layout"))

    m_ground = gb.material([1.0, 1.0, 1.0, 1.0], roughness=0.95, texture=t_ground)
    m_road = gb.material([0.36, 0.37, 0.39, 1.0], roughness=0.9)
    m_shell = gb.material([0.96, 0.96, 0.98, 1.0], roughness=0.55, texture=t_facade)
    m_floor_ext = gb.material([0.92, 0.90, 0.86, 1.0], roughness=0.6, texture=t_facade)
    m_floor_slab = gb.material([1.0, 1.0, 1.0, 1.0], roughness=0.75, texture=t_layout)
    m_unit = gb.material([0.20, 0.60, 0.95, 0.58], roughness=0.35, double_sided=True)
    m_house = gb.material([0.95, 0.91, 0.85, 1.0], roughness=0.65, texture=t_facade)
    m_amenity = gb.material([0.32, 0.68, 0.74, 1.0], roughness=0.65)
    m_trunk = gb.material([0.42, 0.30, 0.20, 1.0], roughness=0.9)
    m_crown = gb.material([0.24, 0.58, 0.30, 1.0], roughness=0.85)

    bounds = behavior["camera"]["constraints"]["bounds_m"]
    gw = bounds["max_x"] - bounds["min_x"]
    gd = bounds["max_z"] - bounds["min_z"]
    gcx = (bounds["min_x"] + bounds["max_x"]) / 2.0
    gcz = (bounds["min_z"] + bounds["max_z"]) / 2.0
    parcel_poly_m = cfg.get("parcel_polygon_m") if isinstance(cfg, dict) else None
    if isinstance(parcel_poly_m, list) and len(parcel_poly_m) >= 3:
        gpoly = [(float(p[0]), float(p[1])) for p in parcel_poly_m]
        gb.node_raw_multi_prim(
            "DECOR__ground",
            [(gb.polygon_prism_to_mesh_data(gpoly, -0.18, -0.02, uv_scale=(4.0, 4.0)), m_ground)],
        )
    else:
        gb.node_boxes_uv("DECOR__ground", [(gcx, -0.1, gcz, gw, 0.2, gd)], m_ground)

    road_boxes: list[tuple] = []
    if isinstance(cfg, dict) and isinstance(cfg.get("road_segments_m"), list):
        for seg in cfg["road_segments_m"]:
            if isinstance(seg, dict):
                pts = seg.get("points_m") or []
                rw = float(seg.get("width_m", 8.5))
                for i in range(len(pts) - 1):
                    road_boxes.append(_road_segment_to_box(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], rw))
            elif isinstance(seg, (list, tuple)) and len(seg) >= 2:
                p0, p1 = seg[0], seg[1]
                rw = float(seg[2]) if len(seg) >= 3 else 8.5
                road_boxes.append(_road_segment_to_box(p0[0], p0[1], p1[0], p1[1], rw))
    if isinstance(cfg, dict) and isinstance(cfg.get("road_boxes_m"), list) and cfg.get("road_boxes_m"):
        road_boxes.extend(tuple(float(v) for v in rb) for rb in cfg["road_boxes_m"])
    if not road_boxes:
        road_boxes = [
            (0.0, 0.02, 0.0, gw * 0.85, 0.04, 8.0),
            (0.0, 0.02, 0.0, 8.0, 0.04, gd * 0.85),
        ]
    gb.node_boxes_uv("DECOR__internal_road", road_boxes, m_road)

    if isinstance(cfg, dict) and isinstance(cfg.get("decor_buildings_m"), list) and cfg["decor_buildings_m"]:
        decor_boxes = [tuple(float(v) for v in db) for db in cfg["decor_buildings_m"]]
        gb.node_boxes_uv("DECOR__site_mass", decor_boxes, m_house)

    amenity_src = (cfg or {}).get("amenities") or (behavior.get("amenities") or {}).get("items") or []
    if amenity_src:
        am_boxes = _build_amenity_boxes(amenity_src)
        if am_boxes:
            gb.node_boxes_uv("DECOR__amenities", am_boxes, m_amenity)
        am_aabbs = _build_amenity_pick_aabbs(amenity_src)
        for item in (behavior.get("amenities") or {}).get("items") or []:
            k = item.get("key")
            if k in am_aabbs and not item.get("pick_aabb_m"):
                item["pick_aabb_m"] = am_aabbs[k]
    if cfg and cfg.get("trees"):
        trunks, crowns = _build_tree_boxes(cfg["trees"])
        if trunks or crowns:
            gb.node_multi_prim("DECOR__trees", [(trunks, m_trunk, (1, 1), None), (crowns, m_crown, (1, 1), None)])

    cfg_buildings = {b["key"]: b for b in (cfg or {}).get("buildings", []) if isinstance(b, dict)}
    cfg_zones = {z["key"]: z for z in (cfg or {}).get("zones", []) if isinstance(z, dict)}

    units_by_bf: dict[tuple, list] = {}
    units_by_zone: dict[str, list] = {}
    for u in behavior["units"]:
        if u.get("building"):
            units_by_bf.setdefault((u["building"], u["floor"]), []).append(u)
        elif u.get("zone"):
            units_by_zone.setdefault(u["zone"], []).append(u)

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
        if bldg_poly:
            rim_poly = _offset_polygon_outward(bldg_poly, 0.22)
            shell_chunks = [
                gb.polygon_prism_to_mesh_data(bldg_poly, 0.0, top, uv_scale=(2.0, max(1.0, top / 6.0))),
                gb.polygon_prism_to_mesh_data(rim_poly, 0.0, 0.32, uv_scale=(1.0, 1.0)),
                gb.polygon_prism_to_mesh_data(rim_poly, max(0.0, top - 0.36), top + 0.08, uv_scale=(1.0, 1.0)),
            ]
            for f in floors[::max(1, len(floors) // 3)]:
                belt_y = float(f["base_m"]) + float(f["height_m"]) - 0.14
                if 0.6 < belt_y < top - 0.6:
                    shell_chunks.append(gb.polygon_prism_to_mesh_data(_offset_polygon_outward(bldg_poly, 0.14), belt_y, belt_y + 0.18))
            gb.node_raw_multi_prim(bl["node"] + "__SHELL", [(gb.merge_mesh_data(shell_chunks), m_shell)], parent=grp)
            fp_xs = [p[0] for p in bldg_poly]
            fp_zs = [p[1] for p in bldg_poly]
            poly_top_uv = (min(fp_xs), min(fp_zs), max(1e-6, max(fp_xs) - min(fp_xs)), max(1e-6, max(fp_zs) - min(fp_zs)))
            inner_poly = _offset_polygon_outward(bldg_poly, -0.24)
            floor_rim_poly = _offset_polygon_outward(bldg_poly, 0.14)
        else:
            rim_w, rim_d = tw + 0.36, td + 0.36
            shell_boxes = [
                (cx, top / 2.0, cz, tw, top, td),
                (cx, 0.16, cz, rim_w, 0.32, rim_d),
                (cx, top - 0.14, cz, rim_w, 0.36, rim_d),
                (cx, top + 0.6, cz, tw * 0.5, 1.2, td * 0.5),
            ]
            gb.node_boxes_uv(
                bl["node"] + "__SHELL",
                shell_boxes,
                m_shell,
                uv_scale=(2.0, max(1.0, top / 6.0)),
                parent=grp,
            )
            poly_top_uv = (cx - tw / 2.0, cz - td / 2.0, tw, td)
            inner_poly = None
            floor_rim_poly = None

        for f in floors:
            f_base = float(f["base_m"])
            f_h = float(f["height_m"])
            if bldg_poly and inner_poly and floor_rim_poly:
                ext_chunks = [
                    gb.polygon_prism_to_mesh_data(bldg_poly, f_base, f_base + f_h, uv_scale=(2.0, 1.0), include_top=False, include_bottom=False),
                    gb.polygon_prism_to_mesh_data(floor_rim_poly, f_base + f_h - 0.18, f_base + f_h, uv_scale=(1.0, 1.0)),
                ]
                slab_h = max(0.25, f_h - 0.18)
                slab_data = gb.polygon_prism_to_mesh_data(inner_poly, f_base, f_base + slab_h, uv_scale=(1.0, 1.0), top_uv_bounds=poly_top_uv)
                fn = gb.node_raw_multi_prim(
                    f["node"],
                    [(gb.merge_mesh_data(ext_chunks), m_floor_ext), (slab_data, m_floor_slab)],
                    visible=False,
                    parent=grp,
                )
            else:
                f_boxes_ext, f_boxes_slab = _build_floor_shell_boxes(cx, cz, tw, td, f_base, f_h)
                fn = gb.node_multi_prim(
                    f["node"],
                    [(f_boxes_ext, m_floor_ext, (2.0, 1.0), None), (f_boxes_slab, m_floor_slab, (1.0, 1.0), poly_top_uv)],
                    visible=False,
                    parent=grp,
                )
            y_top_slab = f_base + f_h - 0.18
            for u in units_by_bf.get((bl["key"], f["key"]), []):
                ax_info = axes_cfg.get(u["axis"], {})
                ax_b = axes_beh.get(u["axis"], {})
                poly_rel = ax_info.get("polygon_m")
                poly_world_beh = ax_b.get("footprint_xz_m")
                if poly_rel and len(poly_rel) >= 3:
                    poly_world = [(cx + float(p[0]), cz + float(p[1])) for p in poly_rel]
                    gb.node_flat_polygon(u["node"], poly_world, y_top_slab, m_unit, visible=False, parent=fn)
                elif isinstance(poly_world_beh, list) and len(poly_world_beh) >= 3:
                    poly_world = [(float(p[0]), float(p[1])) for p in poly_world_beh]
                    gb.node_flat_polygon(u["node"], poly_world, y_top_slab, m_unit, visible=False, parent=fn)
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
                    gb.node_flat_polygon(u["node"], quad, y_top_slab, m_unit, visible=False, parent=fn)

    for z in behavior.get("zones", []):
        cx, _, cz = z.get("label_anchor_m", [0.0, 0.0, 0.0])
        lots = units_by_zone.get(z["key"], [])
        cz_cfg = cfg_zones.get(z["key"], {})
        z_yaw = float(cz_cfg.get("yaw_deg", 0.0))
        cfg_units = {str(u["unit_code"]).strip().upper(): u for u in cz_cfg.get("units", [])}
        grp = gb.node(z["node"])
        houses, shells = [], []
        cols = max(1, min(len(lots), 4))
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
            if abs(u_yaw) > 1e-6:
                houses.append((hx, lh / 2.0, hz, max(1.0, lw - 0.7), lh, max(1.0, ld - 1.6), u_yaw))
                houses.append((hx, lh + 0.6, hz, max(0.8, lw - 1.6), 1.2, max(0.8, ld - 3.4), u_yaw))
                shells.append((u["node"], (hx, lh / 2.0 + 0.1, hz, lw, lh + 0.2, ld, u_yaw)))
            else:
                houses.append((hx, lh / 2.0, hz, max(1.0, lw - 1.0), lh, max(1.0, ld - 2.0)))
                houses.append((hx, lh + 0.6, hz, max(0.8, lw - 2.0), 1.2, max(0.8, ld - 4.0)))
                shells.append((u["node"], (hx, lh / 2.0 + 0.1, hz, lw, lh + 0.2, ld)))
        if houses:
            gb.node_boxes_uv(z["node"] + "__MASS", houses, m_house, parent=grp)
        for uname, box in shells:
            gb.node_boxes_uv(uname, [box], m_unit, visible=False, parent=grp)

    proj_path = os.path.join(out_dir, behavior["assets"]["project"]["path"])
    gb.write(proj_path)

    pa = vb.analyze_glb(*vb.read_glb(proj_path))
    picks: dict[str, list] = {}
    for u in behavior["units"]:
        info = pa["nodes"].get(u["node"])
        if info and info.get("world_aabb"):
            picks[u["unit_code"]] = info["world_aabb"]
    return picks


def _build_context_from_behavior(behavior: dict, out_dir: str, osm_ctx: dict | None = None) -> None:
    if not behavior["assets"].get("context"):
        return
    gb = RichGlbBuilder()
    m_bld = gb.material([0.72, 0.72, 0.74, 0.35], roughness=0.9)
    m_road = gb.material([0.35, 0.36, 0.38, 1.0], roughness=0.95)
    m_water = gb.material([0.35, 0.60, 0.85, 1.0], roughness=0.2)
    m_park = gb.material([0.45, 0.65, 0.35, 1.0], roughness=0.95)

    bounds = behavior["camera"]["constraints"]["bounds_m"]
    span = max(bounds["max_x"] - bounds["min_x"], bounds["max_z"] - bounds["min_z"])
    origin = behavior["origin_geo"]
    parcel_lnglat = (behavior.get("map_base") or {}).get("parcel_polygon_lnglat") or []
    parcel_xz = [vb.lnglat_to_xz(p[0], p[1], origin) for p in parcel_lnglat] if len(parcel_lnglat) >= 3 else []

    blds, roads, water, park = [], [], [], []
    if osm_ctx:
        for b in osm_ctx.get("buildings", []):
            poly = b.get("polygon_m") or []
            if not poly:
                continue
            xs = [float(p[0]) for p in poly]
            zs = [float(p[1]) for p in poly]
            bcx, bcz = (min(xs) + max(xs)) / 2.0, (min(zs) + max(zs)) / 2.0
            if parcel_xz and (
                vb.point_in_polygon((bcx, bcz), parcel_xz)
                or any(vb.point_in_polygon((float(p[0]), float(p[1])), parcel_xz) for p in poly)
            ):
                continue
            h = float(b.get("height_m", 14.0))
            blds.append((bcx, h / 2.0, bcz, max(4.0, max(xs) - min(xs)), h, max(4.0, max(zs) - min(zs))))
        for r_item in osm_ctx.get("roads", []):
            pts = r_item.get("points_m") or []
            w = float(r_item.get("width_m", 8.0))
            hw = str(r_item.get("highway") or "")
            is_major = hw in ("motorway", "trunk", "primary", "secondary", "tertiary")
            for i in range(len(pts) - 1):
                x0, z0 = float(pts[i][0]), float(pts[i][1])
                x1, z1 = float(pts[i + 1][0]), float(pts[i + 1][1])
                if not is_major and parcel_xz:
                    mx, mz = (x0 + x1) / 2.0, (z0 + z1) / 2.0
                    if vb.point_in_polygon((mx, mz), parcel_xz) and vb.point_in_polygon((x0, z0), parcel_xz) and vb.point_in_polygon((x1, z1), parcel_xz):
                        continue
                roads.append(_road_segment_to_box(x0, z0, x1, z1, w, y=0.01, h=0.02))
        for wt in osm_ctx.get("water", []):
            cx, cz = wt.get("center_m", [0.0, 0.0])
            sx, sz = wt.get("size_m", [40.0, 20.0])
            water.append((float(cx), 0.005, float(cz), float(sx), 0.01, float(sz)))
        for pk in osm_ctx.get("park", []):
            cx, cz = pk.get("center_m", [0.0, 0.0])
            sx, sz = pk.get("size_m", [40.0, 40.0])
            park.append((float(cx), 0.01, float(cz), float(sx), 0.02, float(sz)))

    if not blds:
        r = span * 0.8
        for i in range(24):
            ang = i / 24.0 * 6.283185
            blds.append((math.cos(ang) * r, 6.0 + (i % 5) * 2.0, math.sin(ang) * r, 14.0, 12.0 + (i % 5) * 4.0, 14.0))
    if not roads:
        r = span * 0.8
        roads = [(0.0, 0.01, -r * 0.65, span * 2.2, 0.02, 12.0), (r * 0.65, 0.01, 0.0, 12.0, 0.02, span * 2.2)]
    if not water:
        r = span * 0.8
        water = [(-r * 0.7, 0.005, r * 0.7, span * 0.5, 0.01, span * 0.35)]
    if not park:
        r = span * 0.8
        park = [(r * 0.7, 0.01, r * 0.7, span * 0.4, 0.02, span * 0.4)]

    gb.node_boxes_uv("CONTEXT__buildings", blds, m_bld, extras={"layer": "surrounding_buildings"})
    gb.node_boxes_uv("CONTEXT__roads", roads, m_road)
    gb.node_boxes_uv("CONTEXT__water", water, m_water)
    gb.node_boxes_uv("CONTEXT__park", park, m_park)
    gb.write(os.path.join(out_dir, behavior["assets"]["context"]["path"]))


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
    picks = _build_project_from_behavior(behavior, out_dir, cfg=cfg)
    _build_context_from_behavior(behavior, out_dir, osm_ctx=osm_ctx)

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

    build_report = {
        "slug": slug,
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "with_preview_media": bool(with_preview_media),
        "unit_count": len(behavior.get("units", [])),
        "building_count": len(behavior.get("buildings", [])),
        "zone_count": len(behavior.get("zones", [])),
        "created_images": created_imgs,
        "measurements": rep.measurements,
        "zip_file": f"{slug}-bundle.zip",
        "zip_files": zip_res.get("files", []),
        "zip_bytes": zip_res.get("zip_bytes", 0),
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

    if typology in ("lowrise", "mixed"):
        by_z: dict[str, list[dict]] = {}
        for u in units:
            if u.get("zone"):
                by_z.setdefault(str(u["zone"]), []).append(u)

        zones_layout_plan = site_plan.get("zones_layout") if isinstance(site_plan, dict) and isinstance(site_plan.get("zones_layout"), dict) else None
        if zones_layout_plan:
            zones_cfg = []
            for zk in sorted(by_z.keys(), key=_natural_sort_key):
                zu = sorted(by_z[zk], key=lambda u: _natural_sort_key(u["unit_code"]))
                if zk in zones_layout_plan:
                    z_obj = _layout_zone_strip(zk, zu, zones_layout_plan[zk])
                else:
                    z_obj = _layout_zone_strip(zk, zu, {"start_m": [-30.0, 0.0], "end_m": [30.0, 0.0], "rows": 1})
                zones_cfg.append(z_obj)
            cfg["zones"] = zones_cfg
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
            if isinstance(site_plan.get("decor_buildings_m"), list):
                cfg["decor_buildings_m"] = site_plan["decor_buildings_m"]
            if isinstance(site_plan.get("trees"), list):
                cfg["trees"] = site_plan["trees"]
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
