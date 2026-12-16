#!/usr/bin/env python3
"""validate_bundle.py — bộ tự kiểm gói 3D `project.glb + context.glb + behavior.json` (schema_version 1.x).

Chỉ dùng thư viện chuẩn Python 3.10+ (json, struct, hashlib, re, zlib). KHÔNG cài thêm gói.

Cách dùng:
  validate_bundle.py <thư-mục-gói | đường-dẫn/behavior.json> [--schema <behavior-schema.json>] [--json] [--strict]
  validate_bundle.py --selfcheck [--keep-dir <thư-mục>]      # chạy 2 ví dụ mẫu + 29 tệp hỏng sinh tại chỗ, so mã lỗi/cảnh báo mong đợi

Mã thoát: 0 = ĐẠT (không lỗi; cảnh báo chỉ chặn khi --strict), 1 = có lỗi, 2 = sai cách gọi.

Mỗi phát hiện có `code` ổn định để Gate/CI so khớp (xem references/validation-checklist.md):
  EC-1  GLB_MAGIC / GLB_VERSION / GLB_LENGTH / GLB_CHUNK_ORDER / GLB_CHUNK_OVERRUN / GLB_JSON_CHUNK / GLB_JSON_PARSE / GLB_ASSET_VERSION
  EC-2  BUDGET_TRIANGLES / BUDGET_BYTES / BUDGET_TOTAL_TRIANGLES / BUDGET_DRAW_CALLS / BUDGET_IMAGE_DIM / BUDGET_IMAGE_BYTES
        (lệnh vẽ: chỉ FLOOR__/UNIT__ được coi là ẩn; extras.visible=false ở tiền tố khác → NODE_HIDDEN_UNSUPPORTED và vẫn đếm)
  Chạm  UNIT_PICK_AABB_MISMATCH (units[].pick_aabb_m lệch hộp bao thật của UNIT__ > 0,05 m) · UNIT_PICK_AABB_MISSING (lỗi — D-4, in sẵn giá trị đúng để chép)
        FLOOR_BASE_MISMATCH (cảnh báo: floors[].base_m lệch đáy thật của FLOOR__ > 0,1 m)
  EC-3  UNIT_NODE_MISSING / UNIT_NODE_ORPHAN
  EC-4  UNIT_CODE_DUPLICATE / UNIT_NODE_REF_DUPLICATE / NODE_NAME_DUPLICATE
  EC-5  FORBIDDEN_LIVE_KEY
  EC-6  GLB_EXTENSION_REQUIRED / GLB_EXTENSION_USED / GLB_MATERIAL_EXTENSION / GLB_IMAGE_MIME / GLB_IMAGE_EXTERNAL / GLB_BUFFER_EXTERNAL / GLB_NORMAL_WITHOUT_TANGENT
  EC-7  SCHEMA_VERSION_FORMAT / SCHEMA_VERSION_UNSUPPORTED   (thiếu context.glb khi assets.context = null → ĐẠT)
  OQ-02 NODE_NAME_CHARSET · OQ-05 UNIT_NODE_VISIBLE / UNIT_NODE_TRIANGLES / UNIT_NODE_NO_MESH · OQ-06 FORBIDDEN_SLICE_KEY
  OQ-10 FORBIDDEN_ROUTE_KEY · OQ-12 ASSET_PATH_ABSOLUTE / ASSET_FILE_MISSING / ASSET_SHA256_MISMATCH / ASSET_BYTES_MISMATCH
  Khác  SCHEMA_INVALID / REF_* / BLDG_* / FLOOR_* / ZONE_* / CONTEXT_NODE_PREFIX / CAMERA_* / SUN_DEFAULT_MODE / TYPOLOGY_*
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import struct
import sys
import tempfile
import zlib

SUPPORTED_MAJOR = 1
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SCHEMA = os.path.normpath(os.path.join(HERE, "..", "references", "behavior-schema.json"))
EXAMPLES_DIR = os.path.normpath(os.path.join(HERE, "..", "references"))

# ---- ngân sách (Gate 2.5 OQ-04) --------------------------------------------------------------
BUDGET = {
    "project": {"triangles": 150_000, "bytes": 12 * 1024 * 1024},
    "context": {"triangles": 50_000, "bytes": 3 * 1024 * 1024},
    "total_triangles": 200_000,
    "draw_calls": 50,
    "image_max_px": 2048,
    "image_total_bytes": int(1.5 * 1024 * 1024),
    "unit_shell_triangles": 12,
}
ALLOWED_EXTENSIONS: set[str] = set()  # OQ-08: v1 không cho extension nào
ALLOWED_IMAGE_MIME = {"image/png", "image/jpeg"}
FORBIDDEN_LIVE_KEYS = {"price", "status", "available_count", "availability", "sold", "inventory", "unit_price", "price_vnd"}
FORBIDDEN_SLICE_KEYS = {"slice_y_m"}
FORBIDDEN_ROUTE_KEYS = {"polyline", "travel_minutes", "duration_min", "route", "route_geometry"}
PATH_KEYS = {"path", "image", "layout_image", "vr360_path", "url", "uri", "href"}
NODE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
CAMERA_TOLERANCE_DEG = 1.5
# Gate 3.5 F-01: app (GLTFLoader web / flutter_scene 0.24.6 Flutter GPU) KHÔNG đọc extras để ẩn; chỉ tự ẩn 2 nhóm này sau khi nạp.
HIDEABLE_PREFIXES = ("FLOOR__", "UNIT__")
GROUND_NODE_NAME = "DECOR__ground"  # nền dự án (ảnh TMB cắt sạch) — đối chiếu map_base.ground_corners_lnglat
# Gate 3.5 F-02 / D-3: units[].pick_aabb_m (Mobile chạm CPU) phải khớp hộp bao thật của vỏ UNIT__ (Web chạm theo hình).
PICK_AABB_TOLERANCE_M = 0.05
FLOOR_BASE_TOLERANCE_M = 0.1
HIGHRISE_UNIT_PARALLAX_WARN_M = 0.15
HIGHRISE_UNIT_PARALLAX_ERROR_M = 0.60


def _atomic_write_bytes(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def _atomic_write_json(path: str, obj: dict) -> None:
    payload = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _atomic_write_bytes(path, payload)


# =============================================================================================
# 1. Bộ kiểm JSON Schema tối giản (tập con Draft 2020-12 mà behavior-schema.json dùng)
# =============================================================================================
class MiniSchema:
    def __init__(self, schema: dict):
        self.root = schema

    def _resolve(self, ref: str) -> dict:
        if not ref.startswith("#/"):
            raise ValueError("chỉ hỗ trợ $ref nội bộ: %s" % ref)
        node = self.root
        for part in ref[2:].split("/"):
            node = node[part]
        return node

    @staticmethod
    def _type_ok(value, t: str) -> bool:
        if t == "object":
            return isinstance(value, dict)
        if t == "array":
            return isinstance(value, list)
        if t == "string":
            return isinstance(value, str)
        if t == "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        if t == "number":
            return isinstance(value, (int, float)) and not isinstance(value, bool)
        if t == "boolean":
            return isinstance(value, bool)
        if t == "null":
            return value is None
        return True

    def validate(self, value, schema=None, path="$") -> list[str]:
        schema = self.root if schema is None else schema
        errs: list[str] = []
        if schema is True:
            return errs
        if schema is False:
            return ["%s: không được phép" % path]
        if "$ref" in schema:
            errs += self.validate(value, self._resolve(schema["$ref"]), path)
        t = schema.get("type")
        if t is not None:
            types = t if isinstance(t, list) else [t]
            if not any(self._type_ok(value, x) for x in types):
                errs.append("%s: kiểu phải là %s" % (path, "/".join(types)))
                return errs
        if "const" in schema and value != schema["const"]:
            errs.append("%s: phải bằng %r" % (path, schema["const"]))
        if "enum" in schema and value not in schema["enum"]:
            errs.append("%s: phải thuộc %r" % (path, schema["enum"]))
        if isinstance(value, str):
            if "pattern" in schema and not re.search(schema["pattern"], value):
                errs.append("%s: %r không khớp mẫu %s" % (path, value, schema["pattern"]))
            if "minLength" in schema and len(value) < schema["minLength"]:
                errs.append("%s: ngắn hơn %d ký tự" % (path, schema["minLength"]))
            if "maxLength" in schema and len(value) > schema["maxLength"]:
                errs.append("%s: dài hơn %d ký tự" % (path, schema["maxLength"]))
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in schema and value < schema["minimum"]:
                errs.append("%s: %r < %r" % (path, value, schema["minimum"]))
            if "maximum" in schema and value > schema["maximum"]:
                errs.append("%s: %r > %r" % (path, value, schema["maximum"]))
            if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
                errs.append("%s: %r phải > %r" % (path, value, schema["exclusiveMinimum"]))
            if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
                errs.append("%s: %r phải < %r" % (path, value, schema["exclusiveMaximum"]))
        if isinstance(value, list):
            if "minItems" in schema and len(value) < schema["minItems"]:
                errs.append("%s: cần ≥ %d phần tử" % (path, schema["minItems"]))
            if "maxItems" in schema and len(value) > schema["maxItems"]:
                errs.append("%s: cần ≤ %d phần tử" % (path, schema["maxItems"]))
            if schema.get("uniqueItems"):
                seen = [json.dumps(v, sort_keys=True) for v in value]
                if len(seen) != len(set(seen)):
                    errs.append("%s: có phần tử trùng" % path)
            if "items" in schema:
                for i, item in enumerate(value):
                    errs += self.validate(item, schema["items"], "%s[%d]" % (path, i))
        if isinstance(value, dict):
            props = schema.get("properties", {})
            for req in schema.get("required", []):
                if req not in value:
                    errs.append("%s: thiếu trường bắt buộc '%s'" % (path, req))
            for k, v in value.items():
                if k in props:
                    errs += self.validate(v, props[k], "%s.%s" % (path, k))
                elif schema.get("additionalProperties") is False:
                    errs.append("%s: trường lạ '%s' (additionalProperties=false)" % (path, k))
        if "allOf" in schema:
            for sub in schema["allOf"]:
                errs += self.validate(value, sub, path)
        if "anyOf" in schema:
            if not any(not self.validate(value, sub, path) for sub in schema["anyOf"]):
                errs.append("%s: không khớp anyOf" % path)
        if "oneOf" in schema:
            hits = sum(1 for sub in schema["oneOf"] if not self.validate(value, sub, path))
            if hits != 1:
                errs.append("%s: phải khớp đúng 1 nhánh oneOf (khớp %d)" % (path, hits))
        if "not" in schema and not self.validate(value, schema["not"], path):
            errs.append("%s: vi phạm điều kiện 'not'" % path)
        return errs


# =============================================================================================
# 2. Đọc / ghi GLB (glTF 2.0 binary) — không phụ thuộc ngoài
# =============================================================================================
GLB_MAGIC = 0x46546C67
CHUNK_JSON = 0x4E4F534A
CHUNK_BIN = 0x004E4942


class GlbError(Exception):
    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code = code


def read_glb(path: str) -> tuple[dict, bytes, int]:
    with open(path, "rb") as fh:
        data = fh.read()
    if len(data) < 20:
        raise GlbError("GLB_LENGTH", "tệp quá ngắn (%d byte), không phải GLB" % len(data))
    magic, version, length = struct.unpack_from("<III", data, 0)
    if magic != GLB_MAGIC:
        raise GlbError("GLB_MAGIC", "magic bytes sai: %r (phải là b'glTF')" % data[:4])
    if version != 2:
        raise GlbError("GLB_VERSION", "phiên bản GLB %d (phải là 2)" % version)
    if length != len(data):
        raise GlbError("GLB_LENGTH", "độ dài khai báo %d ≠ dung lượng thật %d" % (length, len(data)))
    off = 12
    gltf, binary = None, b""
    chunk_no = 0
    while off + 8 <= len(data):
        clen, ctype = struct.unpack_from("<II", data, off)
        off += 8
        if off + clen > len(data):
            raise GlbError("GLB_CHUNK_OVERRUN", "chunk #%d khai %d byte nhưng tệp chỉ còn %d byte" % (chunk_no, clen, len(data) - off))
        if chunk_no == 0 and ctype != CHUNK_JSON:
            raise GlbError("GLB_CHUNK_ORDER", "chunk đầu tiên phải là JSON (0x4E4F534A), gặp 0x%08X" % ctype)
        chunk = data[off:off + clen]
        off += clen
        chunk_no += 1
        if ctype == CHUNK_JSON and gltf is None:
            try:
                gltf = json.loads(chunk.decode("utf-8"))
            except Exception as exc:  # noqa: BLE001
                raise GlbError("GLB_JSON_PARSE", "chunk JSON không đọc được: %s" % exc) from exc
        elif ctype == CHUNK_BIN and not binary:
            binary = chunk
    if gltf is None:
        raise GlbError("GLB_JSON_CHUNK", "không có chunk JSON (0x4E4F534A) đầu tiên")
    if str(gltf.get("asset", {}).get("version")) != "2.0":
        raise GlbError("GLB_ASSET_VERSION", "asset.version = %r (phải là '2.0')" % gltf.get("asset", {}).get("version"))
    return gltf, binary, len(data)


def _pad(b: bytes, align: int, fill: bytes) -> bytes:
    rem = len(b) % align
    return b + fill * ((align - rem) % align)


def write_glb(path: str, gltf: dict, binary: bytes) -> None:
    jb = _pad(json.dumps(gltf, separators=(",", ":")).encode("utf-8"), 4, b" ")
    bb = _pad(binary, 4, b"\x00")
    total = 12 + 8 + len(jb) + (8 + len(bb) if bb else 0)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "wb") as fh:
        fh.write(struct.pack("<III", GLB_MAGIC, 2, total))
        fh.write(struct.pack("<II", len(jb), CHUNK_JSON))
        fh.write(jb)
        if bb:
            fh.write(struct.pack("<II", len(bb), CHUNK_BIN))
            fh.write(bb)
    os.replace(tmp, path)


def image_dimensions(blob: bytes) -> tuple[int, int] | None:
    """Đọc kích thước PNG/JPEG từ header (không giải mã ảnh)."""
    if blob[:8] == b"\x89PNG\r\n\x1a\n" and len(blob) >= 24:
        w, h = struct.unpack_from(">II", blob, 16)
        return w, h
    if blob[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(blob):
            if blob[i] != 0xFF:
                i += 1
                continue
            marker = blob[i + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            seg_len = struct.unpack_from(">H", blob, i + 2)[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack_from(">HH", blob, i + 5)
                return w, h
            i += 2 + seg_len
    return None


def make_png(width: int, height: int) -> bytes:
    """PNG RGB đen tối giản (dùng cho tệp mẫu/fixture)."""
    raw = b"".join(b"\x00" + b"\x00" * (width * 3) for _ in range(height))

    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


# ---- bộ dựng GLB từ danh sách hộp (dùng cho ví dụ mẫu & fixture) -----------------------------
class GlbBuilder:
    """Mỗi node = một nhóm hộp gộp thành 1 primitive (1 lệnh vẽ). Hộp: (cx, cy, cz, sx, sy, sz)."""

    def __init__(self) -> None:
        self.nodes: list[dict] = []
        self.meshes: list[dict] = []
        self.accessors: list[dict] = []
        self.buffer_views: list[dict] = []
        self.materials: list[dict] = []
        self.images: list[dict] = []
        self.textures: list[dict] = []
        self.binary = bytearray()
        self.roots: list[int] = []
        self.extensions_used: list[str] = []
        self.extensions_required: list[str] = []

    def material(self, rgba, metallic=0.0, roughness=0.8, texture: int | None = None) -> int:
        pbr = {"baseColorFactor": list(rgba), "metallicFactor": metallic, "roughnessFactor": roughness}
        if texture is not None:
            pbr["baseColorTexture"] = {"index": texture}
        self.materials.append({"name": "mat_%d" % len(self.materials), "pbrMetallicRoughness": pbr})
        return len(self.materials) - 1

    def image(self, blob: bytes, mime: str = "image/png") -> int:
        bv = self._buffer_view(blob)
        self.images.append({"mimeType": mime, "bufferView": bv})
        self.textures.append({"source": len(self.images) - 1})
        return len(self.textures) - 1

    def _buffer_view(self, blob: bytes, target: int | None = None) -> int:
        while len(self.binary) % 4:
            self.binary.append(0)
        view = {"buffer": 0, "byteOffset": len(self.binary), "byteLength": len(blob)}
        if target:
            view["target"] = target
        self.binary += blob
        self.buffer_views.append(view)
        return len(self.buffer_views) - 1

    def _box_mesh(self, boxes, material: int) -> int:
        positions, indices = [], []
        for (cx, cy, cz, sx, sy, sz) in boxes:
            base = len(positions)
            hx, hy, hz = sx / 2, sy / 2, sz / 2
            for dx in (-hx, hx):
                for dy in (-hy, hy):
                    for dz in (-hz, hz):
                        positions.append((cx + dx, cy + dy, cz + dz))
            # 8 đỉnh theo thứ tự (x,y,z) bit: idx = 4*xi + 2*yi + zi
            faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
            for a, b, c, d in faces:
                indices += [base + a, base + b, base + c, base + a, base + c, base + d]
        pos_blob = b"".join(struct.pack("<fff", *p) for p in positions)
        use32 = len(positions) > 65535
        idx_blob = b"".join(struct.pack("<I" if use32 else "<H", i) for i in indices)
        xs, ys, zs = zip(*positions)
        pos_bv = self._buffer_view(pos_blob, 34962)
        idx_bv = self._buffer_view(idx_blob, 34963)
        self.accessors.append({"bufferView": pos_bv, "componentType": 5126, "count": len(positions), "type": "VEC3",
                               "min": [min(xs), min(ys), min(zs)], "max": [max(xs), max(ys), max(zs)]})
        pos_acc = len(self.accessors) - 1
        self.accessors.append({"bufferView": idx_bv, "componentType": 5125 if use32 else 5123, "count": len(indices), "type": "SCALAR"})
        idx_acc = len(self.accessors) - 1
        self.meshes.append({"name": "mesh_%d" % len(self.meshes),
                            "primitives": [{"attributes": {"POSITION": pos_acc}, "indices": idx_acc, "material": material, "mode": 4}]})
        return len(self.meshes) - 1

    def node(self, name: str, boxes=None, material: int | None = None, visible: bool = True, parent: int | None = None,
             extras: dict | None = None) -> int:
        n: dict = {"name": name}
        if boxes:
            n["mesh"] = self._box_mesh(boxes, material if material is not None else 0)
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

    def gltf(self, generator: str = "proptech-3d-bundle GlbBuilder") -> dict:
        g: dict = {"asset": {"version": "2.0", "generator": generator},
                   "scene": 0, "scenes": [{"nodes": list(self.roots)}],
                   "nodes": self.nodes, "meshes": self.meshes, "accessors": self.accessors,
                   "bufferViews": self.buffer_views, "buffers": [{"byteLength": len(self.binary)}],
                   "materials": self.materials or [{"name": "default", "pbrMetallicRoughness": {"baseColorFactor": [0.8, 0.8, 0.8, 1]}}]}
        if self.images:
            g["images"], g["textures"] = self.images, self.textures
            g["samplers"] = [{"magFilter": 9729, "minFilter": 9987, "wrapS": 10497, "wrapT": 10497}]
            for t in g["textures"]:
                t["sampler"] = 0
        if self.extensions_used:
            g["extensionsUsed"] = self.extensions_used
        if self.extensions_required:
            g["extensionsRequired"] = self.extensions_required
        return g

    def write(self, path: str) -> None:
        write_glb(path, self.gltf(), bytes(self.binary))


# =============================================================================================
# 3. Phân tích GLB: tam giác, lệnh vẽ, tên node, ảnh, extension
# =============================================================================================
def _mat_mul(a: list, b: list) -> list:
    """Nhân hai ma trận 4x4 (hàng-trước, a[row][col])."""
    return [[sum(a[r][k] * b[k][c] for k in range(4)) for c in range(4)] for r in range(4)]


def _node_local_matrix(n: dict) -> list:
    """Ma trận cục bộ của node glTF: `matrix` (16 số, cột-trước) hoặc T·R·S. Trả về 4x4 hàng-trước."""
    if isinstance(n.get("matrix"), list) and len(n["matrix"]) == 16:
        m = n["matrix"]
        return [[m[c * 4 + r] for c in range(4)] for r in range(4)]
    tx, ty, tz = n.get("translation", [0.0, 0.0, 0.0])
    qx, qy, qz, qw = n.get("rotation", [0.0, 0.0, 0.0, 1.0])
    sx, sy, sz = n.get("scale", [1.0, 1.0, 1.0])
    # quaternion → ma trận xoay 3x3 (glTF: [x, y, z, w])
    r = [[1 - 2 * (qy * qy + qz * qz), 2 * (qx * qy - qz * qw), 2 * (qx * qz + qy * qw)],
         [2 * (qx * qy + qz * qw), 1 - 2 * (qx * qx + qz * qz), 2 * (qy * qz - qx * qw)],
         [2 * (qx * qz - qy * qw), 2 * (qy * qz + qx * qw), 1 - 2 * (qx * qx + qy * qy)]]
    s = (sx, sy, sz)
    return [[r[0][0] * s[0], r[0][1] * s[1], r[0][2] * s[2], tx],
            [r[1][0] * s[0], r[1][1] * s[1], r[1][2] * s[2], ty],
            [r[2][0] * s[0], r[2][1] * s[1], r[2][2] * s[2], tz],
            [0.0, 0.0, 0.0, 1.0]]


_COMPONENT_FMT = {5120: ("b", 1), 5121: ("B", 1), 5122: ("h", 2), 5123: ("H", 2), 5125: ("I", 4), 5126: ("f", 4)}


def _read_positions(gltf: dict, binary: bytes, accessor_idx: int) -> list[tuple[float, float, float]] | None:
    """Giải mã accessor POSITION (VEC3) từ buffer nhúng. Không đọc được → None (gọi nơi dùng tự lùi về accessor.min/max)."""
    try:
        acc = gltf["accessors"][accessor_idx]
        if acc.get("type") != "VEC3" or "bufferView" not in acc or acc.get("sparse"):
            return None
        fmt, csize = _COMPONENT_FMT[acc.get("componentType", 5126)]
        bv = gltf["bufferViews"][acc["bufferView"]]
        start = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
        stride = bv.get("byteStride") or csize * 3
        count = acc["count"]
        if start + (count - 1) * stride + csize * 3 > len(binary):
            return None
        norm = acc.get("normalized", False)
        out = []
        for i in range(count):
            x, y, z = struct.unpack_from("<" + fmt * 3, binary, start + i * stride)
            if norm and fmt != "f":
                mx = float((1 << (csize * 8 - (1 if fmt.islower() else 0))) - 1)
                x, y, z = x / mx, y / mx, z / mx
            out.append((float(x), float(y), float(z)))
        return out
    except (KeyError, IndexError, TypeError, struct.error):
        return None


def _read_uvs(gltf: dict, binary: bytes, accessor_idx: int) -> list[tuple[float, float]] | None:
    try:
        acc = gltf["accessors"][accessor_idx]
        if acc.get("type") != "VEC2" or "bufferView" not in acc:
            return None
        fmt, csize = _COMPONENT_FMT[acc.get("componentType", 5126)]
        bv = gltf["bufferViews"][acc["bufferView"]]
        start = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
        stride = bv.get("byteStride") or csize * 2
        return [tuple(float(v) for v in struct.unpack_from("<" + fmt * 2, binary, start + i * stride)) for i in range(acc["count"])]
    except (KeyError, IndexError, TypeError, struct.error):
        return None


def _read_index_list(gltf: dict, binary: bytes, prim: dict, vertex_count: int) -> list[int]:
    if "indices" not in prim:
        return list(range(vertex_count))
    acc = gltf["accessors"][prim["indices"]]
    fmt, csize = _COMPONENT_FMT[acc["componentType"]]
    bv = gltf["bufferViews"][acc["bufferView"]]
    start = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    return [struct.unpack_from("<" + fmt, binary, start + i * csize)[0] for i in range(acc["count"])]


TEXEL_DENSITY_MIN_PX_PER_M = 64


def texel_density_by_shell(gltf: dict, binary: bytes, images: list[dict]) -> dict[str, float]:
    out: dict[str, float] = {}
    textures = gltf.get("textures", [])
    for node in gltf.get("nodes", []):
        name = node.get("name", "")
        if "mesh" not in node or not (name.startswith("BLDG__") and name.endswith("__SHELL")):
            continue
        weighted, area_total = 0.0, 0.0
        for prim in gltf["meshes"][node["mesh"]].get("primitives", []):
            attrs = prim.get("attributes", {})
            mat = gltf.get("materials", [])[prim["material"]] if "material" in prim else {}
            if mat.get("name") == "m_plain_cells":
                continue
            tex_ref = (mat.get("pbrMetallicRoughness") or {}).get("baseColorTexture")
            if not tex_ref or "TEXCOORD_0" not in attrs or "POSITION" not in attrs:
                continue
            tex_idx = tex_ref.get("index")
            img_idx = textures[tex_idx].get("source") if isinstance(tex_idx, int) and 0 <= tex_idx < len(textures) else None
            img = images[img_idx] if isinstance(img_idx, int) and 0 <= img_idx < len(images) else {}
            tw, th = img.get("width") or 0, img.get("height") or 0
            if not tw or not th:
                continue
            pos = _read_positions(gltf, binary, attrs["POSITION"])
            uvs = _read_uvs(gltf, binary, attrs["TEXCOORD_0"])
            if not pos or not uvs or len(uvs) != len(pos):
                continue
            try:
                idx = _read_index_list(gltf, binary, prim, len(pos))
            except (KeyError, IndexError, TypeError, struct.error):
                continue
            if any(i >= len(pos) for i in idx):
                continue
            for k in range(0, len(idx) - 2, 3):
                a, b, c = pos[idx[k]], pos[idx[k + 1]], pos[idx[k + 2]]
                if abs(b[1] - a[1]) < 1e-6 and abs(c[1] - a[1]) < 1e-6:
                    continue
                ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
                vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
                area = 0.5 * math.sqrt((uy * vz - uz * vy) ** 2 + (uz * vx - ux * vz) ** 2 + (ux * vy - uy * vx) ** 2)
                if area < 1e-6:
                    continue
                ta, tb, tc = uvs[idx[k]], uvs[idx[k + 1]], uvs[idx[k + 2]]
                uv_area = 0.5 * abs((tb[0] - ta[0]) * (tc[1] - ta[1]) - (tc[0] - ta[0]) * (tb[1] - ta[1])) * tw * th
                weighted += math.sqrt(uv_area / area) * area
                area_total += area
        if area_total > 0:
            out[name] = round(weighted / area_total, 2)
    return out


def _world_aabb(gltf: dict, binary: bytes, mesh_idx: int, world: list) -> list | None:
    """Hộp bao [min, max] (mét, toạ độ gốc origin_geo) của một mesh sau khi nhân ma trận thế giới."""
    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    for prim in gltf["meshes"][mesh_idx].get("primitives", []):
        pos = prim.get("attributes", {}).get("POSITION")
        if pos is None:
            continue
        pts = _read_positions(gltf, binary, pos)
        if pts is None:
            acc = gltf["accessors"][pos]
            if not (isinstance(acc.get("min"), list) and isinstance(acc.get("max"), list)):
                continue
            mn, mx = acc["min"], acc["max"]
            pts = [(mn[0] if not (b & 1) else mx[0], mn[1] if not (b & 2) else mx[1], mn[2] if not (b & 4) else mx[2]) for b in range(8)]
        for (x, y, z) in pts:
            for k in range(3):
                v = world[k][0] * x + world[k][1] * y + world[k][2] * z + world[k][3]
                lo[k] = min(lo[k], v)
                hi[k] = max(hi[k], v)
    if lo[0] is math.inf:
        return None
    return [[round(v, 3) for v in lo], [round(v, 3) for v in hi]]


def analyze_glb(gltf: dict, binary: bytes, size_bytes: int) -> dict:
    nodes = gltf.get("nodes", [])
    meshes = gltf.get("meshes", [])
    accessors = gltf.get("accessors", [])
    views = gltf.get("bufferViews", [])

    def prim_triangles(prim: dict) -> int:
        mode = prim.get("mode", 4)
        if "indices" in prim:
            count = accessors[prim["indices"]]["count"]
        else:
            pos = prim.get("attributes", {}).get("POSITION")
            count = accessors[pos]["count"] if pos is not None else 0
        if mode == 4:
            return count // 3
        if mode in (5, 6):
            return max(0, count - 2)
        return 0

    mesh_tris = [sum(prim_triangles(p) for p in m.get("primitives", [])) for m in meshes]
    mesh_prims = [len(m.get("primitives", [])) for m in meshes]
    materials = gltf.get("materials", [])
    mesh_normal_without_tangent = [
        any("normalTexture" in materials[p["material"]] and "TANGENT" not in p.get("attributes", {})
            for p in m.get("primitives", []) if isinstance(p.get("material"), int) and p["material"] < len(materials))
        for m in meshes]
    normal_without_tangent: list[str] = []

    parent: dict[int, int] = {}
    for i, n in enumerate(nodes):
        for c in n.get("children", []):
            parent[c] = i

    def hidden_self(i: int) -> bool:
        return nodes[i].get("extras", {}).get("visible") is False

    def hidden_supported(i: int) -> bool:
        """F-01: chỉ FLOOR__/UNIT__ mới thật sự bị app ẩn; cờ ở tiền tố khác không có tác dụng lúc chạy."""
        return hidden_self(i) and str(nodes[i].get("name") or "").startswith(HIDEABLE_PREFIXES)

    def hidden_eff(i: int) -> bool:
        while True:
            if hidden_supported(i):
                return True
            if i not in parent:
                return False
            i = parent[i]

    world_cache: dict[int, list] = {}

    def world_matrix(i: int) -> list:
        if i in world_cache:
            return world_cache[i]
        local = _node_local_matrix(nodes[i])
        m = _mat_mul(world_matrix(parent[i]), local) if i in parent else local
        world_cache[i] = m
        return m

    scene_idx = gltf.get("scene", 0)
    scene_roots = gltf.get("scenes", [{}])[scene_idx].get("nodes", []) if gltf.get("scenes") else []
    reachable: set[int] = set()
    stack = list(scene_roots)
    while stack:
        i = stack.pop()
        if i in reachable:
            continue
        reachable.add(i)
        stack.extend(nodes[i].get("children", []))

    total_tris, draw_calls = 0, 0
    node_info: dict[str, dict] = {}
    name_counts: dict[str, int] = {}
    unnamed_mesh_nodes = 0
    hidden_unsupported: list[str] = []
    for i, n in enumerate(nodes):
        name = n.get("name")
        tris = mesh_tris[n["mesh"]] if "mesh" in n else 0
        total_tris += tris
        vis = (i in reachable) and not hidden_eff(i)
        if "mesh" in n and vis:
            draw_calls += mesh_prims[n["mesh"]]
        if "mesh" in n and mesh_normal_without_tangent[n["mesh"]]:
            normal_without_tangent.append(name or meshes[n["mesh"]].get("name") or "#%d" % i)
        if hidden_self(i) and not hidden_supported(i):
            hidden_unsupported.append(name or "#%d" % i)
        if name:
            name_counts[name] = name_counts.get(name, 0) + 1
            aabb = None
            if "mesh" in n and (name.startswith(HIDEABLE_PREFIXES) or name == GROUND_NODE_NAME):
                aabb = _world_aabb(gltf, binary, n["mesh"], world_matrix(i))
            node_info[name] = {"index": i, "triangles": tris, "has_mesh": "mesh" in n, "hidden_self": hidden_self(i),
                               "visible_effective": vis, "parent": parent.get(i), "is_root": i in scene_roots, "world_aabb": aabb}
        elif "mesh" in n:
            unnamed_mesh_nodes += 1

    images = []
    image_bytes_total = 0
    for img in gltf.get("images", []):
        entry = {"mime": img.get("mimeType"), "external": "uri" in img, "width": None, "height": None, "bytes": 0}
        if "bufferView" in img and img["bufferView"] < len(views):
            bv = views[img["bufferView"]]
            blob = binary[bv.get("byteOffset", 0): bv.get("byteOffset", 0) + bv["byteLength"]]
            entry["bytes"] = len(blob)
            image_bytes_total += len(blob)
            dims = image_dimensions(blob)
            if dims:
                entry["width"], entry["height"] = dims
        images.append(entry)

    return {
        "bytes": size_bytes, "triangles": total_tris, "draw_calls": draw_calls,
        "node_count": len(nodes), "nodes": node_info, "duplicate_names": [k for k, v in name_counts.items() if v > 1],
        "unnamed_mesh_nodes": unnamed_mesh_nodes, "hidden_unsupported": hidden_unsupported,
        "normal_without_tangent": normal_without_tangent,
        "images": images, "image_bytes_total": image_bytes_total,
        "extensions_used": gltf.get("extensionsUsed", []), "extensions_required": gltf.get("extensionsRequired", []),
        "materials_with_ext": [m.get("name", "#%d" % i) for i, m in enumerate(gltf.get("materials", [])) if m.get("extensions")],
        "external_buffers": [b["uri"] for b in gltf.get("buffers", []) if "uri" in b],
        "node_parent": parent, "node_names_by_index": {i: n.get("name") for i, n in enumerate(nodes)},
        "gltf": gltf, "binary": binary,
    }


MAP_BASE_CAMERA_MAX_M = 2000.0
GROUND_CORNERS_TOLERANCE_M = 0.5
GROUND_BORDER_PX = 8
GROUND_BORDER_WHITE_MAX_RATIO = 0.02
GROUND_WHITE_MIN = 240


def lnglat_to_xz(lng: float, lat: float, origin: dict) -> tuple[float, float]:
    """[lng, lat] → (x = Đông, z = Nam) mét quanh origin_geo (glb-conventions §1)."""
    x = (lng - origin["lng"]) * 111320.0 * math.cos(math.radians(origin["lat"]))
    z = -(lat - origin["lat"]) * 110574.0
    return x, z


def point_in_polygon(pt: tuple[float, float], poly: list) -> bool:
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > pt[1]) != (y2 > pt[1]):
            xi = (x2 - x1) * (pt[1] - y1) / ((y2 - y1) or 1e-12) + x1
            if pt[0] < xi:
                inside = not inside
    return inside


def jpeg_decode_rgb(blob: bytes):
    """Giải mã JPEG baseline (stdlib, jpeg_baseline.py) về (w, h, 3, bytes); progressive/hỏng → None."""
    try:
        import jpeg_baseline
        w, h, rgb = jpeg_baseline.decode_rgb(blob)
    except Exception:
        return None
    return (w, h, 3, rgb)


def png_decode_rgb(blob: bytes):
    """Giải mã PNG 8-bit RGB/RGBA không interlace (stdlib). Trả (w, h, kênh, bytes dữ liệu) hoặc None."""
    if blob[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    i, idat, ihdr = 8, bytearray(), None
    while i + 8 <= len(blob):
        ln, tag = struct.unpack_from(">I4s", blob, i)
        body = blob[i + 8:i + 8 + ln]
        if tag == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif tag == b"IDAT":
            idat += body
        elif tag == b"IEND":
            break
        i += 12 + ln
    if not ihdr or ihdr[2] != 8 or ihdr[3] not in (2, 6) or ihdr[6] != 0:
        return None
    w, h, ch = ihdr[0], ihdr[1], 3 if ihdr[3] == 2 else 4
    raw = zlib.decompress(bytes(idat))
    stride = w * ch
    out = bytearray(h * stride)
    prev = bytearray(stride)
    pos = 0
    for y in range(h):
        f = raw[pos]; line = bytearray(raw[pos + 1:pos + 1 + stride]); pos += 1 + stride
        for k in range(stride):
            a = line[k - ch] if k >= ch else 0
            b = prev[k]
            c = prev[k - ch] if k >= ch else 0
            if f == 1: line[k] = (line[k] + a) & 255
            elif f == 2: line[k] = (line[k] + b) & 255
            elif f == 3: line[k] = (line[k] + ((a + b) >> 1)) & 255
            elif f == 4:
                p = a + b - c; pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[k] = (line[k] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        out[y * stride:(y + 1) * stride] = line
        prev = line
    return w, h, ch, bytes(out)


def ground_border_white_ratio(decoded, border_px: int = GROUND_BORDER_PX) -> float:
    w, h, ch, data = decoded
    total = white = 0
    for y in range(h):
        edge_row = y < border_px or y >= h - border_px
        for x in range(w):
            if not (edge_row or x < border_px or x >= w - border_px):
                continue
            o = (y * w + x) * ch
            total += 1
            if data[o] > GROUND_WHITE_MIN and data[o + 1] > GROUND_WHITE_MIN and data[o + 2] > GROUND_WHITE_MIN:
                white += 1
    return white / total if total else 0.0


def _node_materials(gltf: dict, node_name: str) -> list[dict]:
    node = next((n for n in gltf.get("nodes", []) if n.get("name") == node_name), None)
    if node is None or "mesh" not in node:
        return []
    mats = gltf.get("materials", [])
    out = []
    for prim in gltf["meshes"][node["mesh"]].get("primitives", []):
        if prim.get("material") is not None and prim["material"] < len(mats):
            out.append(mats[prim["material"]])
    return out


def _material_image_blob(gltf: dict, binary: bytes, mat: dict) -> tuple[bytes, str] | None:
    tex = (mat.get("pbrMetallicRoughness") or {}).get("baseColorTexture")
    if not tex:
        return None
    try:
        img = gltf["images"][gltf["textures"][tex["index"]]["source"]]
        bv = gltf["bufferViews"][img["bufferView"]]
    except (KeyError, IndexError, TypeError):
        return None
    off = bv.get("byteOffset", 0)
    return binary[off:off + bv["byteLength"]], img.get("mimeType", "")


def check_map_base_and_facade(behavior: dict, pa: dict | None, rep: "Report") -> None:
    origin = behavior.get("origin_geo") if isinstance(behavior.get("origin_geo"), dict) else None
    mb = behavior.get("map_base")
    if isinstance(mb, dict) and origin and isinstance(origin.get("lat"), (int, float)) and isinstance(origin.get("lng"), (int, float)):
        poly = mb.get("parcel_polygon_lnglat")
        if isinstance(poly, list) and len(poly) >= 3 and all(isinstance(p, list) and len(p) == 2 for p in poly):
            if not point_in_polygon((origin["lng"], origin["lat"]), poly):
                rep.error("MAP_BASE_ORIGIN_OUTSIDE_PARCEL", "origin_geo không nằm trong map_base.parcel_polygon_lnglat (gói sẽ neo sai lô đất trên bản đồ)", "$.map_base.parcel_polygon_lnglat")
        cam = mb.get("map_camera")
        if isinstance(cam, dict) and isinstance(cam.get("center_lnglat"), list) and len(cam["center_lnglat"]) == 2:
            cx, cz = lnglat_to_xz(cam["center_lnglat"][0], cam["center_lnglat"][1], origin)
            dist = math.hypot(cx, cz)
            if dist > MAP_BASE_CAMERA_MAX_M:
                rep.error("MAP_BASE_CAMERA_TOO_FAR", "map_base.map_camera.center_lnglat cách origin_geo %.0f m > %.0f m (mở bản đồ không thấy dự án)" % (dist, MAP_BASE_CAMERA_MAX_M), "$.map_base.map_camera.center_lnglat")
        corners = mb.get("ground_corners_lnglat")
        if isinstance(corners, list) and len(corners) == 4 and all(isinstance(p, list) and len(p) == 2 for p in corners):
            ground = (pa or {}).get("nodes", {}).get("DECOR__ground") if pa else None
            if not ground or not ground.get("world_aabb"):
                rep.error("MAP_BASE_GROUND_NODE_MISSING", "map_base.ground_corners_lnglat khai nhưng project.glb không có node DECOR__ground (có hình) để đối chiếu", "$.map_base.ground_corners_lnglat")
            else:
                (min_x, _, min_z), (max_x, _, max_z) = ground["world_aabb"]
                expect = [(min_x, min_z), (max_x, min_z), (max_x, max_z), (min_x, max_z)]  # NW, NE, SE, SW (z = Nam)
                dev = max(max(abs(ex - gx), abs(ez - gz)) for (ex, ez), (gx, gz) in zip(expect, (lnglat_to_xz(c[0], c[1], origin) for c in corners)))
                if dev > GROUND_CORNERS_TOLERANCE_M:
                    rep.error("MAP_BASE_GROUND_CORNERS_MISMATCH", "ground_corners_lnglat lệch %.2f m so với khung DECOR__ground trong project.glb (dung sai %.1f m) → Web và Mobile thấy hai nền khác nhau" % (dev, GROUND_CORNERS_TOLERANCE_M), "$.map_base.ground_corners_lnglat")
    if not pa:
        return
    gltf, binary = pa["gltf"], pa["binary"]
    kind = (behavior.get("meta") or {}).get("kind") if isinstance(behavior.get("meta"), dict) else None
    if kind != "example":
        for name, info in pa["nodes"].items():
            if name.endswith("__SHELL") and info.get("has_mesh"):
                if not any(_material_image_blob(gltf, binary, m) for m in _node_materials(gltf, name)):
                    rep.error("BLDG_SHELL_NO_FACADE", "project.glb: %s không có vật liệu mang baseColorTexture (ảnh mặt dựng: cửa sổ/ban công/mái) — cấm khối trơn (D7, bài học L3); gói mẫu hộp phải khai meta.kind=\"example\"" % name, "$.assets.project")
    for mat in _node_materials(gltf, "DECOR__ground"):
        blob = _material_image_blob(gltf, binary, mat)
        if not blob:
            continue
        decoded = png_decode_rgb(blob[0]) if blob[1] == "image/png" else jpeg_decode_rgb(blob[0])
        if decoded is None:
            rep.warn("GROUND_IMAGE_UNCHECKED", "ảnh nền DECOR__ground không phải PNG 8-bit RGB/RGBA không interlace hoặc JPEG baseline → không kiểm được viền chữ/logo bằng máy; kiểm bằng mắt", "$.assets.project")
            continue
        ratio = ground_border_white_ratio(decoded)
        if ratio > GROUND_BORDER_WHITE_MAX_RATIO:
            rep.error("GROUND_IMAGE_BORDER_TEXT", "ảnh nền DECOR__ground: viền %d px có %.1f%% điểm trắng (> %d cả 3 kênh) > %.0f%% → còn chữ chú thích/logo, phải cắt sạch theo ranh đất (D7)" % (GROUND_BORDER_PX, ratio * 100, GROUND_WHITE_MIN, GROUND_BORDER_WHITE_MAX_RATIO * 100), "$.assets.project")


# =============================================================================================
# 4. Kiểm gói
# =============================================================================================
class Report:
    def __init__(self) -> None:
        self.findings: list[dict] = []
        self.measurements: dict = {}

    def error(self, code: str, msg: str, path: str | None = None) -> None:
        self.findings.append({"level": "error", "code": code, "message": msg, "path": path})

    def warn(self, code: str, msg: str, path: str | None = None) -> None:
        self.findings.append({"level": "warning", "code": code, "message": msg, "path": path})

    @property
    def errors(self) -> list[dict]:
        return [f for f in self.findings if f["level"] == "error"]

    @property
    def warnings(self) -> list[dict]:
        return [f for f in self.findings if f["level"] == "warning"]

    def codes(self) -> set[str]:
        return {f["code"] for f in self.findings}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def walk(obj, path="$"):
    """Duyệt mọi (path, key, value) trong JSON."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield path, k, v
            yield from walk(v, "%s.%s" % (path, k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from walk(v, "%s[%d]" % (path, i))


def is_absolute_or_local(value: str) -> bool:
    v = value.strip().lower()
    return bool(re.match(r"^[a-z][a-z0-9+.-]*:", v)) or v.startswith("/") or v.startswith("//") or "localhost" in v or "127.0.0.1" in v or v.startswith("../") or "/../" in v


def camera_pose_check(pose: dict, path: str, rep: Report) -> None:
    try:
        p, t = pose["position_m"], pose["target_m"]
        dx, dy, dz = t[0] - p[0], t[1] - p[1], t[2] - p[2]
    except (KeyError, TypeError, IndexError):
        return
    h = math.hypot(dx, dz)
    pitch = math.degrees(math.atan2(h, -dy))
    bearing = math.degrees(math.atan2(dx, -dz)) % 360
    if abs(pitch - float(pose.get("pitch_deg", pitch))) > CAMERA_TOLERANCE_DEG:
        rep.error("CAMERA_POSE_INCONSISTENT", "%s: pitch_deg=%s nhưng position/target cho %.1f°" % (path, pose.get("pitch_deg"), pitch), path)
    if h > 1e-6:
        diff = abs((bearing - float(pose.get("bearing_deg", bearing)) + 180) % 360 - 180)
        if diff > CAMERA_TOLERANCE_DEG:
            rep.error("CAMERA_POSE_INCONSISTENT", "%s: bearing_deg=%s nhưng position/target cho %.1f°" % (path, pose.get("bearing_deg"), bearing), path)


def validate_bundle(behavior_path: str, schema_path: str = DEFAULT_SCHEMA) -> Report:
    rep = Report()
    base_dir = os.path.dirname(os.path.abspath(behavior_path))
    try:
        with open(behavior_path, encoding="utf-8") as fh:
            behavior = json.load(fh)
    except Exception as exc:  # noqa: BLE001
        rep.error("BEHAVIOR_JSON_PARSE", "behavior.json không đọc được: %s" % exc)
        return rep
    if not isinstance(behavior, dict):
        rep.error("SCHEMA_INVALID", "behavior.json phải là object JSON")
        return rep

    # --- EC-7 schema_version ------------------------------------------------------------------
    sv = behavior.get("schema_version")
    if not isinstance(sv, str) or not re.match(r"^\d+\.\d+$", sv):
        rep.error("SCHEMA_VERSION_FORMAT", "schema_version=%r (phải là chuỗi 'MAJOR.MINOR', ví dụ '1.0')" % (sv,), "$.schema_version")
    elif int(sv.split(".")[0]) != SUPPORTED_MAJOR:
        rep.error("SCHEMA_VERSION_UNSUPPORTED", "schema_version %s không hỗ trợ (bộ kiểm này chỉ hiểu MAJOR=%d) → báo cập nhật app" % (sv, SUPPORTED_MAJOR), "$.schema_version")

    # --- EC-5 / OQ-06 / OQ-10 / OQ-12: quét mọi khoá & chuỗi -----------------------------------
    for path, key, value in walk(behavior):
        if key in FORBIDDEN_LIVE_KEYS:
            rep.error("FORBIDDEN_LIVE_KEY", "khoá '%s' (giá/trạng thái/tồn kho) bị cấm — lấy từ API lúc chạy" % key, "%s.%s" % (path, key))
        if key in FORBIDDEN_SLICE_KEYS:
            rep.error("FORBIDDEN_SLICE_KEY", "khoá '%s' bị bỏ (OQ-06): cắt tầng chỉ bằng ẩn/hiện FLOOR__" % key, "%s.%s" % (path, key))
        if key in FORBIDDEN_ROUTE_KEYS:
            rep.error("FORBIDDEN_ROUTE_KEY", "khoá '%s' bị cấm (OQ-10): tuyến + thời gian đi lấy qua BFF map3d-directions" % key, "%s.%s" % (path, key))
        if key in PATH_KEYS and isinstance(value, str) and is_absolute_or_local(value):
            rep.error("ASSET_PATH_ABSOLUTE", "'%s' = %r: phải là đường dẫn tương đối, không localhost/URL tuyệt đối/'..'" % (key, value), "%s.%s" % (path, key))
        if isinstance(value, str) and "localhost" in value.lower() and key not in PATH_KEYS:
            rep.warn("LOCALHOST_STRING", "chuỗi chứa 'localhost' ở %s.%s" % (path, key), "%s.%s" % (path, key))

    # --- JSON Schema --------------------------------------------------------------------------
    try:
        with open(schema_path, encoding="utf-8") as fh:
            schema = json.load(fh)
    except Exception as exc:  # noqa: BLE001
        rep.error("SCHEMA_FILE", "không đọc được schema %s: %s" % (schema_path, exc))
        return rep
    for msg in MiniSchema(schema).validate(behavior):
        rep.error("SCHEMA_INVALID", msg, msg.split(":")[0])

    # --- camera -------------------------------------------------------------------------------
    for path, key, value in walk(behavior):
        if isinstance(value, dict) and {"position_m", "target_m", "pitch_deg", "bearing_deg"} <= set(value):
            camera_pose_check(value, "%s.%s" % (path, key), rep)
    cam = behavior.get("camera", {})
    cons = cam.get("constraints", {}) if isinstance(cam, dict) else {}
    if isinstance(cons, dict) and all(k in cons for k in ("min_pitch_deg", "max_pitch_deg", "min_distance_m", "max_distance_m")):
        if cons["min_pitch_deg"] > cons["max_pitch_deg"] or cons["min_distance_m"] >= cons["max_distance_m"]:
            rep.error("CAMERA_CONSTRAINTS_ORDER", "constraints: min phải ≤ max (pitch) và min < max (distance)", "$.camera.constraints")
        b = cons.get("bounds_m", {})
        tgt = (cam.get("initial") or {}).get("target_m")
        if isinstance(b, dict) and isinstance(tgt, list) and len(tgt) == 3 and all(k in b for k in ("min_x", "max_x", "min_z", "max_z")):
            if not (b["min_x"] <= tgt[0] <= b["max_x"] and b["min_z"] <= tgt[2] <= b["max_z"]):
                rep.error("CAMERA_INITIAL_OUT_OF_BOUNDS", "camera.initial.target_m nằm ngoài constraints.bounds_m", "$.camera.initial.target_m")
            if b["min_x"] >= b["max_x"] or b["min_z"] >= b["max_z"]:
                rep.error("CAMERA_CONSTRAINTS_ORDER", "bounds_m: min phải < max", "$.camera.constraints.bounds_m")

    sun = behavior.get("sun", {})
    if isinstance(sun, dict) and isinstance(sun.get("modes"), list) and sun.get("default_mode") not in sun["modes"]:
        rep.error("SUN_DEFAULT_MODE", "sun.default_mode=%r không nằm trong sun.modes" % sun.get("default_mode"), "$.sun.default_mode")

    # --- bảng tham chiếu trong JSON -------------------------------------------------------------
    typology = behavior.get("typology")
    buildings = behavior.get("buildings") or []
    zones = behavior.get("zones") or []
    units = behavior.get("units") or []
    bmap = {b.get("key"): b for b in buildings if isinstance(b, dict)}
    zmap = {z.get("key"): z for z in zones if isinstance(z, dict)}
    site_only = not units and not buildings and not zones
    if typology == "highrise" and not buildings and not site_only:
        rep.error("TYPOLOGY_BUILDINGS_REQUIRED", "typology=highrise nhưng buildings[] trống", "$.buildings")
    if typology == "lowrise" and not zones and not site_only:
        rep.error("TYPOLOGY_ZONES_REQUIRED", "typology=lowrise nhưng zones[] trống", "$.zones")
    if typology == "mixed" and not (buildings or zones) and not site_only:
        rep.error("TYPOLOGY_BUILDINGS_REQUIRED", "typology=mixed cần buildings[] hoặc zones[]", "$")

    seen_codes: dict[str, int] = {}
    seen_nodes: dict[str, int] = {}
    for i, u in enumerate(units):
        if not isinstance(u, dict):
            continue
        p = "$.units[%d]" % i
        code, node = u.get("unit_code"), u.get("node")
        if code in seen_codes:
            rep.error("UNIT_CODE_DUPLICATE", "unit_code %r trùng với units[%d]" % (code, seen_codes[code]), p)
        else:
            seen_codes[code] = i
        if node in seen_nodes:
            rep.error("UNIT_NODE_REF_DUPLICATE", "node %r trùng với units[%d]" % (node, seen_nodes[node]), p)
        else:
            seen_nodes[node] = i
        bk, fk, ak, zk = u.get("building"), u.get("floor"), u.get("axis"), u.get("zone")
        is_tower_unit = any(k is not None for k in (bk, fk, ak))
        if typology == "highrise" and not (bk and fk and ak):
            rep.error("UNIT_HIGHRISE_FIELDS", "%s: căn cao tầng phải có building + floor + axis" % code, p)
        if typology == "lowrise" and not zk:
            rep.error("UNIT_LOWRISE_FIELDS", "%s: lô thấp tầng phải có zone" % code, p)
        if typology == "mixed" and not (zk or (bk and fk and ak)):
            rep.error("UNIT_HIGHRISE_FIELDS", "%s: căn (mixed) phải có zone hoặc building+floor+axis" % code, p)
        if is_tower_unit:
            b = bmap.get(bk)
            if b is None:
                rep.error("REF_BUILDING_MISSING", "%s: building %r không có trong buildings[]" % (code, bk), p)
            else:
                if fk not in {f.get("key") for f in b.get("floors", []) if isinstance(f, dict)}:
                    rep.error("REF_FLOOR_MISSING", "%s: floor %r không có trong buildings[%s].floors" % (code, fk, bk), p)
                if ak not in {a.get("key") for a in b.get("axes", []) if isinstance(a, dict)}:
                    rep.error("REF_AXIS_MISSING", "%s: axis %r không có trong buildings[%s].axes" % (code, ak, bk), p)
        if zk is not None and zk not in zmap:
            rep.error("REF_ZONE_MISSING", "%s: zone %r không có trong zones[]" % (code, zk), p)

    for bi, b in enumerate(buildings):
        if not isinstance(b, dict):
            continue
        fkeys = {f.get("key") for f in (b.get("floors") or []) if isinstance(f, dict)}
        for ai, ax in enumerate(b.get("axes") or []):
            if not isinstance(ax, dict):
                continue
            for fk in ax.get("floor_keys") or []:
                if fk not in fkeys:
                    rep.error("REF_AXIS_FLOOR_MISSING", "buildings[%d].axes[%d].floor_keys có tầng %r không thuộc buildings[%s].floors" % (bi, ai, fk, b.get("key")), "$.buildings[%d].axes[%d].floor_keys" % (bi, ai))

    am_obj = behavior.get("amenities")
    if isinstance(am_obj, dict):
        for ai, item in enumerate(am_obj.get("items") or []):
            if not isinstance(item, dict) or item.get("pick_aabb_m") is None:
                continue
            aabb = item.get("pick_aabb_m")
            ap = "$.amenities.items[%d].pick_aabb_m" % ai
            if (not isinstance(aabb, list) or len(aabb) != 2
                    or any(not isinstance(v, list) or len(v) != 3 for v in aabb)
                    or any(not isinstance(c, (int, float)) or isinstance(c, bool) for v in aabb for c in v)
                    or any(aabb[0][c] >= aabb[1][c] for c in range(3))):
                rep.error("AMENITY_PICK_AABB_INVALID", "tiện ích %r có pick_aabb_m không hợp lệ (cần min < max theo X, Y, Z)" % (item.get("key"),), ap)

    conn = behavior.get("connectivity")
    if isinstance(conn, dict):
        point_keys = {pt.get("key") for g in conn.get("groups", []) if isinstance(g, dict) for pt in g.get("points", []) if isinstance(pt, dict)}
        for k in (conn.get("tour") or {}).get("order", []):
            if k not in point_keys:
                rep.error("REF_TOUR_POINT_MISSING", "connectivity.tour.order có key %r không thuộc points" % k, "$.connectivity.tour.order")

    # --- assets: tồn tại, sha256, bytes ----------------------------------------------------------
    assets = behavior.get("assets") if isinstance(behavior.get("assets"), dict) else {}
    glb_paths: dict[str, str | None] = {}
    for layer in ("project", "context"):
        a = assets.get(layer)
        if a is None:
            glb_paths[layer] = None
            if layer == "project":
                rep.error("SCHEMA_INVALID", "assets.project bắt buộc", "$.assets.project")
            continue
        if not isinstance(a, dict) or not isinstance(a.get("path"), str) or is_absolute_or_local(a.get("path", "")):
            glb_paths[layer] = None
            continue
        full = os.path.normpath(os.path.join(base_dir, a["path"]))
        if not os.path.isfile(full):
            rep.error("ASSET_FILE_MISSING", "assets.%s.path=%r không tồn tại cạnh behavior.json" % (layer, a["path"]), "$.assets.%s.path" % layer)
            glb_paths[layer] = None
            continue
        glb_paths[layer] = full
        real_bytes = os.path.getsize(full)
        if a.get("bytes") != real_bytes:
            rep.error("ASSET_BYTES_MISMATCH", "assets.%s.bytes=%r ≠ dung lượng thật %d" % (layer, a.get("bytes"), real_bytes), "$.assets.%s.bytes" % layer)
        real_sha = sha256_file(full)
        if a.get("sha256") != real_sha:
            rep.error("ASSET_SHA256_MISMATCH", "assets.%s.sha256 lệch (thật: %s…)" % (layer, real_sha[:12]), "$.assets.%s.sha256" % layer)
    if assets.get("context") is None and os.path.isfile(os.path.join(base_dir, "context.glb")):
        rep.warn("CONTEXT_FILE_UNDECLARED", "có tệp context.glb cạnh behavior.json nhưng assets.context = null (lớp này sẽ không được tải)", "$.assets.context")
    # tài sản mềm (ảnh layout, VR, tiện ích): thiếu → cảnh báo (mỗi tệp báo 1 lần)
    soft_missing: dict[str, str] = {}
    for path, key, value in walk(behavior):
        if key in ("image", "layout_image", "vr360_path") and isinstance(value, str) and not is_absolute_or_local(value):
            if not os.path.isfile(os.path.join(base_dir, value)):
                soft_missing.setdefault(value, "%s.%s" % (path, key))
    for value, where in soft_missing.items():
        rep.warn("ASSET_FILE_MISSING_SOFT", "%r chưa có tệp cạnh behavior.json (tham chiếu đầu tiên: %s)" % (value, where), where)

    # --- GLB: đọc, đo, kiểm quy ước ---------------------------------------------------------------
    analyses: dict[str, dict] = {}
    for layer, full in glb_paths.items():
        if not full:
            continue
        try:
            gltf, binary, size = read_glb(full)
        except GlbError as exc:
            rep.error(exc.code, "%s.glb: %s" % (layer, exc), "$.assets.%s" % layer)
            continue
        an = analyze_glb(gltf, binary, size)
        analyses[layer] = an
        rep.measurements[layer] = {"bytes": an["bytes"], "triangles": an["triangles"], "draw_calls_visible": an["draw_calls"],
                                   "nodes": an["node_count"], "images": len(an["images"]), "image_bytes": an["image_bytes_total"]}
        bud = BUDGET[layer]
        if an["triangles"] > bud["triangles"]:
            rep.error("BUDGET_TRIANGLES", "%s.glb: %d tam giác > trần %d" % (layer, an["triangles"], bud["triangles"]), "$.assets.%s" % layer)
        if an["bytes"] > bud["bytes"]:
            rep.error("BUDGET_BYTES", "%s.glb: %.2f MB > trần %.1f MB" % (layer, an["bytes"] / 1048576, bud["bytes"] / 1048576), "$.assets.%s" % layer)
        if an["extensions_required"]:
            rep.error("GLB_EXTENSION_REQUIRED", "%s.glb: extensionsRequired=%r (v1 phải rỗng — không Draco/meshopt/KTX2)" % (layer, an["extensions_required"]), "$.assets.%s" % layer)
        bad_used = [e for e in an["extensions_used"] if e not in ALLOWED_EXTENSIONS]
        if bad_used:
            rep.error("GLB_EXTENSION_USED", "%s.glb: extensionsUsed=%r ngoài danh sách cho phép %r" % (layer, bad_used, sorted(ALLOWED_EXTENSIONS)), "$.assets.%s" % layer)
        if an["materials_with_ext"]:
            rep.error("GLB_MATERIAL_EXTENSION", "%s.glb: vật liệu dùng extension (chỉ metallicRoughness): %r" % (layer, an["materials_with_ext"]), "$.assets.%s" % layer)
        if an["external_buffers"]:
            rep.error("GLB_BUFFER_EXTERNAL", "%s.glb: buffer tham chiếu tệp ngoài %r (phải nhúng trong GLB)" % (layer, an["external_buffers"]), "$.assets.%s" % layer)
        for j, img in enumerate(an["images"]):
            if img["external"]:
                rep.error("GLB_IMAGE_EXTERNAL", "%s.glb: images[%d] dùng uri ngoài (phải nhúng bufferView)" % (layer, j), "$.assets.%s" % layer)
            if img["mime"] not in ALLOWED_IMAGE_MIME:
                rep.error("GLB_IMAGE_MIME", "%s.glb: images[%d] mimeType=%r (chỉ PNG/JPEG)" % (layer, j, img["mime"]), "$.assets.%s" % layer)
            if img["width"] and (img["width"] > BUDGET["image_max_px"] or img["height"] > BUDGET["image_max_px"]):
                rep.error("BUDGET_IMAGE_DIM", "%s.glb: images[%d] %dx%d > %d²" % (layer, j, img["width"], img["height"], BUDGET["image_max_px"]), "$.assets.%s" % layer)
        if an["image_bytes_total"] > BUDGET["image_total_bytes"]:
            rep.error("BUDGET_IMAGE_BYTES", "%s.glb: tổng ảnh %.2f MB > 1.5 MB" % (layer, an["image_bytes_total"] / 1048576), "$.assets.%s" % layer)
        if an["normal_without_tangent"]:
            bad = an["normal_without_tangent"]
            rep.error("GLB_NORMAL_WITHOUT_TANGENT",
                      "%s.glb: %d node có vật liệu normalTexture nhưng primitive thiếu TANGENT (three.js sẽ tự tính tangent mỗi khung hoặc bóp méo normal map): %s"
                      % (layer, len(bad), ", ".join(bad[:10]) + (" …" if len(bad) > 10 else "")), "$.assets.%s" % layer)
        for name in an["duplicate_names"]:
            rep.error("NODE_NAME_DUPLICATE", "%s.glb: tên node %r xuất hiện nhiều lần" % (layer, name), "$.assets.%s" % layer)
        for name in an["nodes"]:
            if not NODE_NAME_RE.match(name):
                rep.error("NODE_NAME_CHARSET", "%s.glb: tên node %r có ký tự ngoài [A-Za-z0-9_-] (GLTFLoader web sẽ xoá ':' → Web/Mobile lệch tên)" % (layer, name), "$.assets.%s" % layer)
        if an["unnamed_mesh_nodes"]:
            rep.warn("NODE_UNNAMED", "%s.glb: %d node có hình nhưng không tên" % (layer, an["unnamed_mesh_nodes"]), "$.assets.%s" % layer)
        if an["hidden_unsupported"]:
            bad = an["hidden_unsupported"]
            rep.error("NODE_HIDDEN_UNSUPPORTED",
                      "%s.glb: %d node mang extras.visible=false nhưng không phải FLOOR__/UNIT__ (app vẫn vẽ, không được trừ khỏi trần lệnh vẽ): %s"
                      % (layer, len(bad), ", ".join(bad[:10]) + (" …" if len(bad) > 10 else "")), "$.assets.%s" % layer)

    total_tris = sum(a["triangles"] for a in analyses.values())
    total_draw = sum(a["draw_calls"] for a in analyses.values())
    rep.measurements["total"] = {"triangles": total_tris, "draw_calls_visible": total_draw, "draw_calls_headroom": BUDGET["draw_calls"] - total_draw}
    if total_tris > BUDGET["total_triangles"]:
        rep.error("BUDGET_TOTAL_TRIANGLES", "tổng %d tam giác > trần %d" % (total_tris, BUDGET["total_triangles"]), "$.assets")
    if total_draw > BUDGET["draw_calls"]:
        rep.error("BUDGET_DRAW_CALLS", "góc nhìn tổng có %d lệnh vẽ (node hiện mặc định, project+context) > trần %d" % (total_draw, BUDGET["draw_calls"]), "$.assets")

    # --- project.glb: quy ước BLDG__/FLOOR__/UNIT__/ZONE__ + khớp chéo JSON ---------------------------
    pa = analyses.get("project")
    if pa:
        pn = pa["nodes"]
        names_by_idx = pa["node_names_by_index"]
        parent_of = pa["node_parent"]

        def is_descendant(child_name: str, ancestor_name: str) -> bool:
            if child_name not in pn or ancestor_name not in pn:
                return False
            i, target = pn[child_name]["index"], pn[ancestor_name]["index"]
            while i in parent_of:
                i = parent_of[i]
                if i == target:
                    return True
            return False

        for name, info in pn.items():
            if name.startswith("UNIT__"):
                if not info["has_mesh"]:
                    rep.error("UNIT_NODE_NO_MESH", "project.glb: %s không có hình vỏ chọn" % name)
                if not info["hidden_self"]:
                    rep.error("UNIT_NODE_VISIBLE", "project.glb: %s phải ẩn mặc định (extras.visible=false, OQ-05)" % name)
                if info["triangles"] > BUDGET["unit_shell_triangles"]:
                    rep.error("UNIT_NODE_TRIANGLES", "project.glb: %s có %d tam giác > %d (vỏ chọn phải là hộp đơn giản)" % (name, info["triangles"], BUDGET["unit_shell_triangles"]))
            elif name.startswith("FLOOR__"):
                parts = name.split("__")
                if len(parts) != 3:
                    rep.error("FLOOR_NODE_NAME", "project.glb: %s phải có dạng FLOOR__<tòa>__<tầng>" % name)
                elif ("BLDG__" + parts[1]) not in pn:
                    rep.error("FLOOR_NODE_ORPHAN", "project.glb: %s không có BLDG__%s tương ứng" % (name, parts[1]))
                elif not is_descendant(name, "BLDG__" + parts[1]):
                    rep.error("FLOOR_NODE_PARENT", "project.glb: %s phải nằm dưới BLDG__%s" % (name, parts[1]))
                if not info["hidden_self"]:
                    rep.error("FLOOR_NODE_VISIBLE", "project.glb: %s phải ẩn mặc định (chỉ bật khi cắt tầng; vỏ toà nằm ở BLDG__<tòa>__SHELL)" % name)
                if not info["has_mesh"]:
                    rep.error("FLOOR_NO_EXTERIOR_FACADE", "project.glb: %s thiếu hình vỏ mặt dựng/sàn tầng (cắt tầng sẽ bị rỗng)" % name)
            elif name.startswith("BLDG__") and not name.endswith("__SHELL"):
                shell = name + "__SHELL"
                if shell not in pn or not pn[shell]["has_mesh"]:
                    rep.error("BLDG_SHELL_MISSING", "project.glb: thiếu %s (vỏ toà hiện mặc định, 1 lệnh vẽ)" % shell)
                elif pn[shell]["hidden_self"]:
                    rep.error("BLDG_SHELL_HIDDEN", "project.glb: %s phải hiện mặc định" % shell)

        unit_nodes_glb = {n for n in pn if n.startswith("UNIT__")}
        unit_nodes_json = {u.get("node") for u in units if isinstance(u, dict)}
        missing = sorted(u.get("unit_code", "?") + "→" + str(u.get("node")) for u in units if isinstance(u, dict) and u.get("node") not in pn)
        if missing:
            rep.error("UNIT_NODE_MISSING", "units[] có %d mã không có node UNIT__ trong project.glb: %s" % (len(missing), ", ".join(missing[:20]) + (" …" if len(missing) > 20 else "")), "$.units")
        orphan = sorted(unit_nodes_glb - unit_nodes_json)
        if orphan:
            rep.error("UNIT_NODE_ORPHAN", "project.glb có %d node UNIT__ không có trong units[]: %s" % (len(orphan), ", ".join(orphan[:20]) + (" …" if len(orphan) > 20 else "")), "$.units")
        for i, u in enumerate(units):
            if not isinstance(u, dict) or u.get("node") not in pn:
                continue
            b = bmap.get(u.get("building"))
            if b:
                fnode = next((f.get("node") for f in b.get("floors", []) if isinstance(f, dict) and f.get("key") == u.get("floor")), None)
                if fnode and fnode in pn and not is_descendant(u["node"], fnode):
                    rep.error("UNIT_NODE_PARENT", "%s: node %s phải nằm dưới %s để cắt tầng ẩn/hiện đúng" % (u.get("unit_code"), u["node"], fnode), "$.units[%d]" % i)
            z = zmap.get(u.get("zone"))
            if z and z.get("node") and z["node"] in pn and not is_descendant(u["node"], z["node"]):
                rep.error("UNIT_NODE_PARENT", "%s: node %s phải nằm dưới %s" % (u.get("unit_code"), u["node"], z["node"]), "$.units[%d]" % i)
            # F-02 / D-3: pick_aabb_m (Mobile chạm CPU) phải khớp hộp bao thật của vỏ UNIT__ (Web chạm theo hình)
            real = pn[u["node"]].get("world_aabb")
            if real is None:
                continue  # không có hình → đã báo UNIT_NODE_NO_MESH
            given = u.get("pick_aabb_m")
            where = "$.units[%d].pick_aabb_m" % i
            if given is None:
                rep.error("UNIT_PICK_AABB_MISSING", "%s: thiếu pick_aabb_m (bắt buộc — Mobile không chạm được căn, 'Bay tới' mất chỗ dựa); chép giá trị đúng từ GLB: %s"
                         % (u.get("unit_code"), json.dumps(real)), where)
            elif not (isinstance(given, list) and len(given) == 2 and all(isinstance(v, list) and len(v) == 3 for v in given)):
                continue  # schema đã báo SCHEMA_INVALID
            else:
                try:
                    lo_g = [float(x) for x in given[0]]
                    hi_g = [float(x) for x in given[1]]
                    if any(not math.isfinite(v) for v in lo_g + hi_g) or any(lo_g[c] > hi_g[c] for c in range(3)):
                        rep.error("UNIT_PICK_AABB_INVALID", "%s: pick_aabb_m không hợp lệ (min > max hoặc không hữu hạn)" % u.get("unit_code"), where)
                        continue
                    dev = max(abs(lo_g[c] - real[0][c]) for c in range(3))
                    dev = max(dev, max(abs(hi_g[c] - real[1][c]) for c in range(3)))
                except (TypeError, ValueError):
                    continue
                if dev > PICK_AABB_TOLERANCE_M:
                    rep.error("UNIT_PICK_AABB_MISMATCH", "%s: pick_aabb_m=%s lệch %.3f m so với hộp bao thật của %s trong project.glb = %s (dung sai %.2f m; cùng một chỗ chạm Web/Mobile sẽ ra hai căn khác nhau)"
                              % (u.get("unit_code"), json.dumps(given), dev, u["node"], json.dumps(real), PICK_AABB_TOLERANCE_M), where)
            if u.get("building"):
                unit_h = real[1][1] - real[0][1]
                if unit_h > HIGHRISE_UNIT_PARALLAX_ERROR_M:
                    rep.error("UNIT_FLOOR_PARALLAX_BOX", "%s: vỏ chọn cao tầng cao %.2f m > %.2f m sẽ lệch thị sai trên mặt sàn cắt; dùng tấm đa giác phẳng <= 0.15 m" % (u.get("unit_code"), unit_h, HIGHRISE_UNIT_PARALLAX_ERROR_M), "$.units[%d]" % i)
                elif unit_h > HIGHRISE_UNIT_PARALLAX_WARN_M:
                    rep.warn("UNIT_FLOOR_PARALLAX_BOX", "%s: vỏ chọn cao tầng cao %.2f m > %.2f m (nên phẳng <= 0.15 m để khớp mặt sàn CAD)" % (u.get("unit_code"), unit_h, HIGHRISE_UNIT_PARALLAX_WARN_M), "$.units[%d]" % i)
        for i, b in enumerate(buildings):
            if not isinstance(b, dict):
                continue
            if b.get("node") not in pn:
                rep.error("BLDG_NODE_MISSING", "buildings[%d].node=%r không có trong project.glb" % (i, b.get("node")), "$.buildings[%d].node" % i)
            for j, f in enumerate(b.get("floors", [])):
                if not isinstance(f, dict):
                    continue
                if f.get("node") not in pn:
                    rep.error("FLOOR_NODE_MISSING", "buildings[%d].floors[%d].node=%r không có trong project.glb" % (i, j, f.get("node")), "$.buildings[%d].floors[%d].node" % (i, j))
                    continue
                # P3: base_m phải khớp đáy thật của nhóm tầng (sàn FLOOR__ + các vỏ UNIT__ bên dưới) — lệch thì mắt "View từ căn" sai tầng
                lows = [pn[f["node"]]["world_aabb"][0][1]] if pn[f["node"]].get("world_aabb") else []
                lows += [info["world_aabb"][0][1] for name, info in pn.items()
                         if name.startswith("UNIT__") and info.get("world_aabb") and is_descendant(name, f["node"])]
                if lows and isinstance(f.get("base_m"), (int, float)) and abs(min(lows) - f["base_m"]) > FLOOR_BASE_TOLERANCE_M:
                    rep.warn("FLOOR_BASE_MISMATCH", "buildings[%d].floors[%d] (%s): base_m=%s nhưng đáy thật của %s trong project.glb là %.3f m (dung sai %.1f m) → mắt 'View từ căn' sẽ sai tầng"
                             % (i, j, f.get("key"), f["base_m"], f["node"], min(lows), FLOOR_BASE_TOLERANCE_M), "$.buildings[%d].floors[%d].base_m" % (i, j))
                faabb = pn[f["node"]].get("world_aabb")
                if faabb and isinstance(f.get("height_m"), (int, float)):
                    fh = faabb[1][1] - faabb[0][1]
                    if fh < min(1.5, float(f["height_m"]) * 0.5):
                        rep.warn("FLOOR_NO_EXTERIOR_FACADE", "buildings[%d].floors[%d] (%s): chiều cao hình %s chỉ %.2f m (< 50%% height_m) → thiếu vỏ mặt dựng ngoài tầng"
                                 % (i, j, f.get("key"), f["node"], fh), "$.buildings[%d].floors[%d]" % (i, j))
        for i, z in enumerate(zones):
            if isinstance(z, dict) and z.get("node") and z["node"] not in pn:
                rep.error("ZONE_NODE_MISSING", "zones[%d].node=%r không có trong project.glb" % (i, z["node"]), "$.zones[%d].node" % i)
        # thống kê giúp Gate
        rep.measurements["project"]["unit_shells"] = len(unit_nodes_glb)
        density = texel_density_by_shell(pa["gltf"], pa["binary"], pa["images"])
        rep.measurements["project"]["texel_density_px_per_m"] = density
        if (behavior.get("meta") or {}).get("kind") != "example":
            for shell_name, px_per_m in sorted(density.items()):
                if px_per_m < TEXEL_DENSITY_MIN_PX_PER_M:
                    rep.warn("TEXEL_DENSITY_LOW", "project.glb: %s mặt dựng chỉ %.1f px/m (< %d px/m) → tăng kích thước ảnh hoặc số lần lặp UV" % (shell_name, px_per_m, TEXEL_DENSITY_MIN_PX_PER_M), "$.assets.project")
        rep.measurements["project"]["floor_groups"] = sum(1 for n in pn if n.startswith("FLOOR__"))

    ca = analyses.get("context")
    if ca:
        for name, info in ca["nodes"].items():
            if info["is_root"] and not name.startswith("CONTEXT__"):
                rep.error("CONTEXT_NODE_PREFIX", "context.glb: node gốc %r phải bắt đầu bằng CONTEXT__" % name, "$.assets.context")
            if name.startswith(("UNIT__", "BLDG__", "FLOOR__", "ZONE__")):
                rep.error("CONTEXT_NODE_FORBIDDEN_PREFIX", "context.glb: node %r thuộc lớp dự án, không được nằm trong context.glb" % name, "$.assets.context")
    check_map_base_and_facade(behavior, pa, rep)
    return rep


# =============================================================================================
# 5. Tự kiểm (selfcheck): 2 ví dụ đạt + tệp hỏng báo đúng mã
# =============================================================================================
def _refresh_assets(bundle_dir: str) -> dict:
    """Cập nhật sha256/bytes/triangles cho GLB đã khai trong behavior.json (giữ thứ tự khoá)."""
    bp = os.path.join(bundle_dir, "behavior.json")
    with open(bp, encoding="utf-8") as fh:
        b = json.load(fh)
    for layer in ("project", "context"):
        a = b.get("assets", {}).get(layer)
        if not isinstance(a, dict):
            continue
        full = os.path.join(bundle_dir, a["path"])
        if os.path.isfile(full):
            a["sha256"] = sha256_file(full)
            a["bytes"] = os.path.getsize(full)
            try:
                gltf, binary, size = read_glb(full)
                a["triangles"] = analyze_glb(gltf, binary, size)["triangles"]
            except GlbError:
                pass
    _atomic_write_json(bp, b)
    return b


def _copy_example(src_dir: str, dst_dir: str) -> str:
    if os.path.isdir(dst_dir):
        shutil.rmtree(dst_dir)
    shutil.copytree(src_dir, dst_dir)
    return dst_dir


def _mutate_json(bundle_dir: str, fn) -> None:
    bp = os.path.join(bundle_dir, "behavior.json")
    with open(bp, encoding="utf-8") as fh:
        b = json.load(fh)
    fn(b)
    _atomic_write_json(bp, b)


def _mutate_glb(bundle_dir: str, layer: str, fn) -> None:
    full = os.path.join(bundle_dir, layer + ".glb")
    gltf, binary, _ = read_glb(full)
    buf = bytearray(binary)
    ret = fn(gltf, buf)
    binary = ret if ret is not None else buf
    write_glb(full, gltf, bytes(binary))
    _refresh_assets(bundle_dir)


def _png_rgb(width: int, height: int, pixel) -> bytes:
    """PNG RGB 8-bit (stdlib) từ hàm pixel(x, y) → (r, g, b); dùng cho tệp hỏng mẫu ảnh nền."""
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            raw.extend(bytes(pixel(x, y)))
    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))


def _add_ground_node(d: str, png: bytes) -> None:
    """Thêm node DECOR__ground (mesh chép từ vỏ toà đầu tiên) mang vật liệu có ảnh nền `png` vào project.glb."""
    def fn(gltf, binary):
        while len(binary) % 4:
            binary.append(0)
        off = len(binary); binary.extend(png)
        if gltf.get("buffers"):
            gltf["buffers"][0]["byteLength"] = len(binary)
        gltf.setdefault("bufferViews", []).append({"buffer": 0, "byteOffset": off, "byteLength": len(png)})
        gltf.setdefault("samplers", [{}])
        gltf["images"] = gltf.get("images", []) + [{"mimeType": "image/png", "bufferView": len(gltf["bufferViews"]) - 1}]
        gltf["textures"] = gltf.get("textures", []) + [{"source": len(gltf["images"]) - 1, "sampler": 0}]
        gltf["materials"].append({"name": "mat_ground", "pbrMetallicRoughness": {"baseColorFactor": [1, 1, 1, 1], "baseColorTexture": {"index": len(gltf["textures"]) - 1}}})
        shell = next(n for n in gltf["nodes"] if str(n.get("name", "")).endswith("__SHELL"))
        mesh = json.loads(json.dumps(gltf["meshes"][shell["mesh"]]))
        for prim in mesh["primitives"]:
            prim["material"] = len(gltf["materials"]) - 1
        gltf["meshes"].append(mesh)
        ground = next((n for n in gltf["nodes"] if n.get("name") == "DECOR__ground"), None)
        if ground is None:
            gltf["nodes"].append({"name": "DECOR__ground", "mesh": len(gltf["meshes"]) - 1})
            gltf["scenes"][0]["nodes"].append(len(gltf["nodes"]) - 1)
        else:
            ground["mesh"] = len(gltf["meshes"]) - 1
    _mutate_glb(d, "project", fn)


def build_fixtures(src_highrise: str, src_lowrise: str, out_dir: str) -> list[dict]:
    """Sinh bộ tệp hỏng mẫu từ ví dụ cao tầng. Trả về [{name, dir, expect: [codes], expect_pass: bool}]."""
    cases: list[dict] = []

    def case(name: str, expect: list[str], expect_pass: bool = False, src: str = src_highrise, expect_warn: list[str] | None = None):
        d = _copy_example(src, os.path.join(out_dir, name))
        cases.append({"name": name, "dir": d, "expect": expect, "expect_pass": expect_pass, "expect_warn": expect_warn or []})
        return d

    # EC-1: magic bytes sai
    d = case("ec1_glb_magic", ["GLB_MAGIC"])
    p = os.path.join(d, "project.glb")
    with open(p, "rb") as fh:
        raw = bytearray(fh.read())
    raw[0:4] = b"XXXX"
    _atomic_write_bytes(p, bytes(raw))
    _refresh_assets(d)

    # EC-2: vượt trần tam giác (project > 150k)
    d = case("ec2_budget_triangles", ["BUDGET_TRIANGLES", "BUDGET_TOTAL_TRIANGLES"])

    def add_heavy(gltf, binary):
        gb = GlbBuilder()
        boxes = [(i % 150 * 2.0, 1.0, i // 150 * 2.0, 1.0, 1.0, 1.0) for i in range(17_000)]  # 204k tam giác → vượt cả trần riêng lẫn trần tổng
        gb.material([0.5, 0.5, 0.5, 1])
        gb.node("DECOR__heavy", boxes, 0)
        gb.write(os.path.join(d, "context.glb"))  # ghi đè tạm để lấy bytes, rồi ghép vào project
        g2, b2, _ = read_glb(os.path.join(d, "context.glb"))
        # ghép mesh nặng vào project.glb: nối buffer, dịch offset
        base_off = len(binary)
        while base_off % 4:
            binary.append(0); base_off += 1
        bv0 = len(gltf["bufferViews"]); acc0 = len(gltf["accessors"]); mesh0 = len(gltf["meshes"])
        for bv in g2["bufferViews"]:
            bv = dict(bv); bv["byteOffset"] = bv.get("byteOffset", 0) + base_off; gltf["bufferViews"].append(bv)
        for acc in g2["accessors"]:
            acc = dict(acc); acc["bufferView"] += bv0; gltf["accessors"].append(acc)
        for m in g2["meshes"]:
            m = json.loads(json.dumps(m))
            for prim in m["primitives"]:
                prim["attributes"]["POSITION"] += acc0; prim["indices"] += acc0; prim["material"] = 0
            gltf["meshes"].append(m)
        gltf["nodes"].append({"name": "DECOR__heavy", "mesh": mesh0})
        gltf["scenes"][0]["nodes"].append(len(gltf["nodes"]) - 1)
        binary += b2
        gltf["buffers"][0]["byteLength"] = len(binary)
        return binary
    _mutate_glb(d, "project", add_heavy)
    shutil.copy(os.path.join(src_highrise, "context.glb"), os.path.join(d, "context.glb")); _refresh_assets(d)

    # EC-2b: vượt trần dung lượng (context > 3 MB)
    d = case("ec2_budget_bytes", ["BUDGET_BYTES"])

    def pad_bin(gltf, binary):
        binary += b"\x00" * (3 * 1024 * 1024 + 1024)
        gltf["buffers"][0]["byteLength"] = len(binary)
        return binary
    _mutate_glb(d, "context", pad_bin)

    # EC-3: mã căn trong JSON không có node
    d = case("ec3_unit_node_missing", ["UNIT_NODE_MISSING"])
    _mutate_json(d, lambda b: b["units"].append(dict(b["units"][0], unit_code="GHOST-01", node="UNIT__GHOST-01")))
    # EC-3 ngược: node UNIT__ trong GLB không có trong JSON
    d = case("ec3_unit_node_orphan", ["UNIT_NODE_ORPHAN"])
    _mutate_json(d, lambda b: b["units"].pop())

    # EC-4: trùng unit_code / trùng tên node
    d = case("ec4_unit_code_duplicate", ["UNIT_CODE_DUPLICATE"])
    _mutate_json(d, lambda b: b["units"].__setitem__(1, dict(b["units"][1], unit_code=b["units"][0]["unit_code"])))
    d = case("ec4_node_name_duplicate", ["NODE_NAME_DUPLICATE"])

    def dup_node(gltf, binary):
        units = [n for n in gltf["nodes"] if n.get("name", "").startswith("UNIT__")]
        units[1]["name"] = units[0]["name"]
    _mutate_glb(d, "project", dup_node)

    # EC-5: khoá giá/trạng thái
    d = case("ec5_forbidden_price", ["FORBIDDEN_LIVE_KEY"])
    _mutate_json(d, lambda b: b["units"][0].update({"price": 3200000000, "status": "sold"}))

    # EC-6: extensionsRequired
    d = case("ec6_extension_required", ["GLB_EXTENSION_REQUIRED", "GLB_EXTENSION_USED"])

    def add_ext(gltf, binary):
        gltf["extensionsRequired"] = ["KHR_draco_mesh_compression"]; gltf["extensionsUsed"] = ["KHR_draco_mesh_compression"]
    _mutate_glb(d, "project", add_ext)

    # EC-7: major lạ
    d = case("ec7_schema_version_major", ["SCHEMA_VERSION_UNSUPPORTED"])
    _mutate_json(d, lambda b: b.__setitem__("schema_version", "2.0"))
    d = case("ec7_schema_version_int", ["SCHEMA_VERSION_FORMAT"])
    _mutate_json(d, lambda b: b.__setitem__("schema_version", 1))
    # EC-7 ĐẠT: không có context.glb
    d = case("ec7_context_optional_pass", [], expect_pass=True)
    os.remove(os.path.join(d, "context.glb"))
    _mutate_json(d, lambda b: b["assets"].__setitem__("context", None))
    _mutate_json(d, lambda b: [b["quality_tiers"][t].__setitem__("load_context", False) for t in ("high", "medium")])

    # OQ-02: tên node sai ký tự (kiểu cũ tower:HH3-A)
    d = case("oq02_node_name_charset", ["NODE_NAME_CHARSET", "BLDG_NODE_MISSING"])

    def rename_old_style(gltf, binary):
        for n in gltf["nodes"]:
            if n.get("name", "").startswith("BLDG__") and not n["name"].endswith("__SHELL"):
                n["name"] = "tower:" + n["name"][6:]; break
    _mutate_glb(d, "project", rename_old_style)

    # OQ-05: vỏ chọn đang hiện mặc định
    d = case("oq05_unit_visible", ["UNIT_NODE_VISIBLE"])

    def show_unit(gltf, binary):
        for n in gltf["nodes"]:
            if n.get("name", "").startswith("UNIT__"):
                n.pop("extras", None); break
    _mutate_glb(d, "project", show_unit)

    # OQ-06: khoá slice_y_m
    d = case("oq06_slice_key", ["FORBIDDEN_SLICE_KEY"])
    _mutate_json(d, lambda b: b["buildings"][0]["floors"][0].__setitem__("slice_y_m", 3.3))

    # OQ-10: tuyến đường nhúng cứng
    d = case("oq10_route_key", ["FORBIDDEN_ROUTE_KEY"])
    _mutate_json(d, lambda b: b["connectivity"]["groups"][0]["points"][0].__setitem__("travel_minutes", {"car": 12}))

    # OQ-12: URL tuyệt đối / localhost; sha lệch
    d = case("oq12_path_absolute", ["ASSET_PATH_ABSOLUTE"])
    _mutate_json(d, lambda b: b["assets"]["project"].__setitem__("path", "http://localhost:3006/map3d/project.glb"))
    d = case("oq12_sha256_mismatch", ["ASSET_SHA256_MISMATCH"])
    _mutate_json(d, lambda b: b["assets"]["project"].__setitem__("sha256", "0" * 64))

    # Ảnh quá 2048²
    d = case("budget_image_dim", ["BUDGET_IMAGE_DIM"])

    def big_image(gltf, binary):
        png = make_png(4096, 8)
        while len(binary) % 4:
            binary.append(0)
        gltf["bufferViews"].append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(png)})
        binary += png
        gltf["images"] = [{"mimeType": "image/png", "bufferView": len(gltf["bufferViews"]) - 1}]
        gltf["textures"] = [{"source": 0}]
        gltf["materials"][0]["pbrMetallicRoughness"]["baseColorTexture"] = {"index": 0}
        gltf["buffers"][0]["byteLength"] = len(binary)
        return binary
    _mutate_glb(d, "project", big_image)

    # context.glb có node gốc không phải CONTEXT__
    d = case("context_node_prefix", ["CONTEXT_NODE_PREFIX", "CONTEXT_NODE_FORBIDDEN_PREFIX"])

    def rename_ctx(gltf, binary):
        gltf["nodes"][0]["name"] = "BLDG__LEAK"
    _mutate_glb(d, "context", rename_ctx)

    # Quá 50 lệnh vẽ ở góc nhìn tổng
    d = case("budget_draw_calls", ["BUDGET_DRAW_CALLS"])

    def many_nodes(gltf, binary):
        mesh_idx = next(n["mesh"] for n in gltf["nodes"] if n.get("name", "").endswith("__SHELL"))
        for i in range(60):
            gltf["nodes"].append({"name": "DECOR__tree_%02d" % i, "mesh": mesh_idx, "translation": [i * 3.0, 0, 90]})
            gltf["scenes"][0]["nodes"].append(len(gltf["nodes"]) - 1)
    _mutate_glb(d, "project", many_nodes)

    # Camera pitch/bearing không khớp position/target
    d = case("camera_pose_inconsistent", ["CAMERA_POSE_INCONSISTENT"])
    _mutate_json(d, lambda b: b["camera"]["initial"].__setitem__("bearing_deg", 180))

    # Ví dụ thấp tầng: lô không có zone
    d = case("lowrise_unit_missing_zone", ["UNIT_LOWRISE_FIELDS"], src=src_lowrise)
    _mutate_json(d, lambda b: b["units"][0].pop("zone"))

    # Gate 3.5 F-01: lách trần lệnh vẽ bằng extras.visible=false ở DECOR__/CONTEXT__ (app vẫn vẽ) → phải báo cả 2 mã
    d = case("f01_hidden_unsupported_prefix", ["NODE_HIDDEN_UNSUPPORTED", "BUDGET_DRAW_CALLS"])

    def many_hidden_nodes(gltf, binary):
        mesh_idx = next(n["mesh"] for n in gltf["nodes"] if n.get("name", "").endswith("__SHELL"))
        for n in gltf["nodes"]:
            if n.get("name", "").startswith(("CONTEXT__", "DECOR__")):
                n.setdefault("extras", {})["visible"] = False
        for i in range(60):
            gltf["nodes"].append({"name": "DECOR__tree_%02d" % i, "mesh": mesh_idx, "translation": [i * 3.0, 0, 90], "extras": {"visible": False}})
            gltf["scenes"][0]["nodes"].append(len(gltf["nodes"]) - 1)
    _mutate_glb(d, "project", many_hidden_nodes)

    # Gate 3.5 F-02: pick_aabb_m trỏ sang nơi khác hộp bao thật của UNIT__ (Web/Mobile chạm ra hai căn khác nhau)
    d = case("f02_unit_pick_aabb_mismatch", ["UNIT_PICK_AABB_MISMATCH"])
    _mutate_json(d, lambda b: b["units"][0].__setitem__("pick_aabb_m", [[900, 900, 900], [901, 901, 901]]))

    # F-02 ngược / D-4: thiếu pick_aabb_m → LỖI (schema required + mã riêng kèm giá trị đúng để chép)
    d = case("f02_unit_pick_aabb_missing", ["SCHEMA_INVALID", "UNIT_PICK_AABB_MISSING"])
    _mutate_json(d, lambda b: b["units"][0].pop("pick_aabb_m"))

    # F-02 ĐẠT với phép biến đổi: xoay FLOOR__ 180° quanh Y rồi tịnh tiến +5 m X → pick_aabb_m đổi theo (x,z) → (5−x, −z) phải vẫn ĐẠT
    d = case("f02_unit_pick_aabb_transform_pass", [], expect_pass=True)

    def transform_floor(gltf, binary):
        floor = next(n for n in gltf["nodes"] if n.get("name") == "FLOOR__TA__F01")
        floor["rotation"] = [0.0, 1.0, 0.0, 0.0]
        floor["translation"] = [5.0, 0.0, 0.0]
    _mutate_glb(d, "project", transform_floor)

    def shift_picks(b):
        for u in b["units"]:
            if u.get("building") == "TA" and u.get("floor") == "F01" and "pick_aabb_m" in u:
                (x0, y0, z0), (x1, y1, z1) = u["pick_aabb_m"]
                u["pick_aabb_m"] = [[round(5 - x1, 3), y0, round(-z1, 3)], [round(5 - x0, 3), y1, round(-z0, 3)]]
    _mutate_json(d, shift_picks)

    # P3: floors[].base_m lệch đáy thật của FLOOR__ → cảnh báo (mắt "View từ căn" sai tầng)
    d = case("p3_floor_base_mismatch", [], expect_pass=True, expect_warn=["FLOOR_BASE_MISMATCH"])
    _mutate_json(d, lambda b: b["buildings"][0]["floors"][0].__setitem__("base_m", 1.0))

    # P3: GLB có chunk BIN đứng trước chunk JSON (sai đặc tả GLB 2.0)
    d = case("p4_normal_without_tangent", ["GLB_NORMAL_WITHOUT_TANGENT"])

    def strip_tangents_where_material_has_normal_map(gltf, binary):
        for mesh in gltf["meshes"]:
            for prim in mesh["primitives"]:
                if "normalTexture" in gltf["materials"][prim["material"]]:
                    prim["attributes"].pop("TANGENT", None)
    _mutate_glb(d, "project", strip_tangents_where_material_has_normal_map)

    d = case("p3_glb_chunk_order", ["GLB_CHUNK_ORDER"])
    p = os.path.join(d, "project.glb")
    gltf, binary, _ = read_glb(p)
    jb = _pad(json.dumps(gltf, separators=(",", ":")).encode("utf-8"), 4, b" ")
    bb = _pad(binary, 4, b"\x00")
    with open(p, "wb") as fh:
        fh.write(struct.pack("<III", GLB_MAGIC, 2, 12 + 8 + len(bb) + 8 + len(jb)))
        fh.write(struct.pack("<II", len(bb), CHUNK_BIN)); fh.write(bb)
        fh.write(struct.pack("<II", len(jb), CHUNK_JSON)); fh.write(jb)
    _refresh_assets(d)

    def with_map_base(b, **over):
        o = b["origin_geo"]
        mb = {"style_url": "https://tiles.openfreemap.org/styles/liberty",
              "parcel_polygon_lnglat": [[o["lng"] - 0.002, o["lat"] - 0.002], [o["lng"] + 0.002, o["lat"] - 0.002], [o["lng"] + 0.002, o["lat"] + 0.002], [o["lng"] - 0.002, o["lat"] + 0.002]],
              "map_camera": {"center_lnglat": [o["lng"], o["lat"]], "zoom": 16.4, "pitch": 60, "bearing": -20}}
        mb.update(over)
        b["schema_version"] = "1.1"
        b["map_base"] = mb

    d = case("p4_map_base_pass", [], expect_pass=True)
    _mutate_json(d, lambda b: with_map_base(b))

    d = case("p4_map_base_origin_outside_parcel", ["MAP_BASE_ORIGIN_OUTSIDE_PARCEL"])
    def outside(b):
        with_map_base(b); o = b["origin_geo"]
        b["map_base"]["parcel_polygon_lnglat"] = [[o["lng"] + 0.01, o["lat"] + 0.01], [o["lng"] + 0.02, o["lat"] + 0.01], [o["lng"] + 0.02, o["lat"] + 0.02], [o["lng"] + 0.01, o["lat"] + 0.02]]
    _mutate_json(d, outside)

    d = case("p4_map_base_camera_too_far", ["MAP_BASE_CAMERA_TOO_FAR"])
    def far(b):
        with_map_base(b); o = b["origin_geo"]
        b["map_base"]["map_camera"]["center_lnglat"] = [o["lng"], o["lat"] + 0.05]  # ~5,5 km
    _mutate_json(d, far)

    d = case("p4_map_base_style_not_https", ["SCHEMA_INVALID"])
    _mutate_json(d, lambda b: with_map_base(b, style_url="http://tiles.openfreemap.org/styles/liberty"))

    d = case("p4_map_base_pitch_over_85", ["SCHEMA_INVALID"])
    def pitch(b):
        with_map_base(b); b["map_base"]["map_camera"]["pitch"] = 90
    _mutate_json(d, pitch)

    # D7: gói thật (meta.kind != example) mà vỏ toà không có ảnh mặt dựng → khối trơn (L3) → lỗi
    d = case("p4_shell_facade_texture_missing", ["BLDG_SHELL_NO_FACADE"])
    def strip_shell_tex(gltf, binary):
        for n in gltf["nodes"]:
            if str(n.get("name", "")).endswith("__SHELL") and "mesh" in n:
                for prim in gltf["meshes"][n["mesh"]].get("primitives", []):
                    mi = prim.get("material")
                    if mi is not None:
                        gltf["materials"][mi].get("pbrMetallicRoughness", {}).pop("baseColorTexture", None)
    _mutate_glb(d, "project", strip_shell_tex)
    def production(b):
        with_map_base(b); b.setdefault("meta", {})["kind"] = "production"
    _mutate_json(d, production)

    # D7: ảnh nền DECOR__ground còn chữ/logo trắng ở viền 8 px (> 2 % điểm ảnh trắng) → lỗi
    d = case("p4_ground_border_text", ["GROUND_IMAGE_BORDER_TEXT"])
    _mutate_json(d, lambda b: with_map_base(b))
    _add_ground_node(d, _png_rgb(64, 64, lambda x, y: (250, 250, 250) if (y < 8 and x % 3 != 0) else (120, 140, 90)))
    _refresh_assets(d)

    d = case("p4_ground_border_clean_pass", [], expect_pass=True)
    _mutate_json(d, lambda b: with_map_base(b))
    _add_ground_node(d, _png_rgb(64, 64, lambda x, y: (120, 140, 90)))
    _refresh_assets(d)

    # D7: ground_corners_lnglat khai mà project.glb không có DECOR__ground → lỗi; có nhưng lệch > 0,5 m → lỗi
    d = case("p4_ground_corners_no_node", ["MAP_BASE_GROUND_NODE_MISSING"])
    def rename_ground(gltf, binary):
        for n in gltf["nodes"]:
            if n.get("name") == "DECOR__ground":
                n["name"] = "DECOR__terrain"
    _mutate_glb(d, "project", rename_ground)
    def corners_no_node(b):
        with_map_base(b); o = b["origin_geo"]
        b["map_base"]["ground_corners_lnglat"] = [[o["lng"] - 0.001, o["lat"] + 0.001], [o["lng"] + 0.001, o["lat"] + 0.001], [o["lng"] + 0.001, o["lat"] - 0.001], [o["lng"] - 0.001, o["lat"] - 0.001]]
    _mutate_json(d, corners_no_node)
    _refresh_assets(d)

    d = case("p4_ground_corners_mismatch", ["MAP_BASE_GROUND_CORNERS_MISMATCH"])
    _mutate_json(d, corners_no_node)
    _add_ground_node(d, _png_rgb(16, 16, lambda x, y: (120, 140, 90)))
    _refresh_assets(d)

    # Cao tầng: UNIT__ dựng hộp dày > 0.6 m gây lệch thị sai → lỗi UNIT_FLOOR_PARALLAX_BOX
    d = case("p5_unit_floor_parallax_box", ["UNIT_FLOOR_PARALLAX_BOX"])
    def thicken_first_unit(gltf, binary):
        u_node = next(n for n in gltf["nodes"] if n.get("name", "").startswith("UNIT__"))
        gb = GlbBuilder()
        gb.material([0.2, 0.6, 0.9, 0.5])
        gb.node("TMP", [(-30.0, 1.5, -10.0, 8.0, 2.8, 8.0)], 0)
        tmp_g = os.path.join(d, "_thick.glb")
        gb.write(tmp_g)
        g2, b2, _ = read_glb(tmp_g)
        os.remove(tmp_g)
        while len(binary) % 4:
            binary.append(0)
        base_off = len(binary)
        bv0, acc0 = len(gltf["bufferViews"]), len(gltf["accessors"])
        for bv in g2["bufferViews"]:
            nbv = dict(bv); nbv["byteOffset"] = nbv.get("byteOffset", 0) + base_off; gltf["bufferViews"].append(nbv)
        for acc in g2["accessors"]:
            nacc = dict(acc); nacc["bufferView"] += bv0; gltf["accessors"].append(nacc)
        nm = json.loads(json.dumps(g2["meshes"][0]))
        for prim in nm["primitives"]:
            prim["attributes"]["POSITION"] += acc0; prim["indices"] += acc0; prim["material"] = 0
        gltf["meshes"].append(nm)
        u_node["mesh"] = len(gltf["meshes"]) - 1
        binary += b2
        gltf["buffers"][0]["byteLength"] = len(binary)
        return binary
    _mutate_glb(d, "project", thicken_first_unit)
    _mutate_json(d, lambda b: b["units"][0].__setitem__("pick_aabb_m", [[-34.0, 0.1, -14.0], [-26.0, 2.9, -6.0]]))

    # Cao tầng: FLOOR__ không có mesh mặt dựng ngoài → lỗi FLOOR_NO_EXTERIOR_FACADE
    d = case("p5_floor_no_exterior_facade", ["FLOOR_NO_EXTERIOR_FACADE"])
    def clear_floor_mesh(gltf, binary):
        fn = next(n for n in gltf["nodes"] if n.get("name", "").startswith("FLOOR__"))
        fn.pop("mesh", None)
    _mutate_glb(d, "project", clear_floor_mesh)
    return cases


def cmd_selfcheck(keep_dir: str | None, schema_path: str) -> int:
    hi = os.path.join(EXAMPLES_DIR, "example-highrise")
    lo = os.path.join(EXAMPLES_DIR, "example-lowrise")
    ok = True
    print("== Ví dụ mẫu (phải ĐẠT) ==")
    for name, d in (("example-highrise", hi), ("example-lowrise", lo)):
        rep = validate_bundle(os.path.join(d, "behavior.json"), schema_path)
        zpath = os.path.join(d, f"{name}-bundle.zip")
        zrep = validate_zip(zpath, schema_path, strict=True)
        zfiles = zrep.measurements.get("zip", {}).get("files", [])
        core_ok = (set(zfiles) == {"behavior.json", "context.glb", "project.glb"} and not zrep.errors and not zrep.warnings)
        status = "ĐẠT" if (not rep.errors and not rep.warnings and core_ok) else "LỖI"
        ok &= (not rep.errors and not rep.warnings and core_ok)
        m = rep.measurements
        print("  %-18s %s  lỗi=%d cảnh báo=%d  zip=%d files  project: %s tam giác / %d lệnh vẽ / %.2f MB ; context: %s tam giác ; tổng lệnh vẽ=%s" % (
            name, status, len(rep.errors), len(rep.warnings), len(zfiles),
            m.get("project", {}).get("triangles", "?"), m.get("project", {}).get("draw_calls_visible", 0), m.get("project", {}).get("bytes", 0) / 1048576,
            m.get("context", {}).get("triangles", "-"), m.get("total", {}).get("draw_calls_visible", "?")))
        for f in rep.errors + zrep.errors:
            print("     ✗ %s: %s" % (f["code"], f["message"]))
        if not core_ok and not zrep.errors:
            print("     ✗ ZIP_CORE_FILES: kỳ vọng 3 file cốt lõi, gặp %r" % (zfiles,))
    examples_ok = ok
    tmp = keep_dir or tempfile.mkdtemp(prefix="bundle-fixtures-")
    os.makedirs(tmp, exist_ok=True)
    print("== Tệp hỏng mẫu (mỗi tệp phải báo đúng mã) → %s ==" % tmp)
    cases = build_fixtures(hi, lo, tmp)
    passed = 0
    for c in cases:
        rep = validate_bundle(os.path.join(c["dir"], "behavior.json"), schema_path)
        codes = {f["code"] for f in rep.errors}
        warn_codes = {f["code"] for f in rep.warnings}
        if c["expect_pass"]:
            good = not rep.errors
            detail = "ĐẠT (không lỗi)" if good else "LỖI ngoài ý muốn: %s" % sorted(codes)
        else:
            missing = [e for e in c["expect"] if e not in codes]
            good = not missing
            detail = "báo đúng %s" % c["expect"] if good else "THIẾU mã %s (có: %s)" % (missing, sorted(codes))
        missing_warn = [w for w in c["expect_warn"] if w not in warn_codes]
        if missing_warn:
            good = False
            detail += " · THIẾU cảnh báo %s (có: %s)" % (missing_warn, sorted(warn_codes))
        elif c["expect_warn"]:
            detail += " + cảnh báo %s" % c["expect_warn"]
        passed += good
        ok &= good
        print("  %s %-28s %s" % ("✓" if good else "✗", c["name"], detail))
    print("== Kết quả: %d/%d tệp hỏng báo đúng · ví dụ mẫu %s · TỔNG: %s ==" % (
        passed, len(cases), "ĐẠT" if examples_ok else "CHƯA ĐẠT", "ĐẠT" if ok else "CHƯA ĐẠT"))
    if not keep_dir:
        shutil.rmtree(tmp, ignore_errors=True)
    return 0 if ok else 1


def validate_zip(zip_path: str, schema_path: str = DEFAULT_SCHEMA, strict: bool = False) -> Report:
    """Kiểm định trực tiếp tệp <slug>-bundle.zip theo chuẩn bảo mật CMS + validate_bundle."""
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import package_cms_zip  # noqa: E402

    rep = Report()
    zres = package_cms_zip.inspect_zip(zip_path)
    for err in zres.get("errors", []):
        rep.error(err["code"], err["message"], err.get("path"))
    for w in zres.get("warnings", []):
        rep.warn(w["code"], w["message"], w.get("path"))
    rep.measurements["zip"] = {
        "zip_bytes": zres.get("zip_bytes", 0),
        "uncompressed_bytes": zres.get("uncompressed_bytes", 0),
        "files": zres.get("files", []),
    }
    if not zres["ok"]:
        return rep
    with tempfile.TemporaryDirectory(prefix="bundle-zip-") as tmp:
        for rel, blob in zres["entries"].items():
            dest = os.path.normpath(os.path.join(tmp, rel))
            if not dest.startswith(os.path.abspath(tmp) + os.sep):
                rep.error("ZIP_UNSAFE_PATH", "Đường dẫn giải nén thoát thư mục tạm: %s" % rel, rel)
                return rep
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as fh:
                fh.write(blob)
        inner = validate_bundle(os.path.join(tmp, "behavior.json"), schema_path)
        rep.findings.extend(inner.findings)
        for k, v in inner.measurements.items():
            rep.measurements[k] = v
    return rep


# =============================================================================================
# 6. CLI
# =============================================================================================
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", nargs="?", help="thư mục gói, đường dẫn behavior.json hoặc tệp .zip")
    ap.add_argument("--zip", dest="zip_path", help="đường dẫn tệp <slug>-bundle.zip để kiểm trực tiếp")
    ap.add_argument("--schema", default=DEFAULT_SCHEMA)
    ap.add_argument("--json", action="store_true", help="in báo cáo JSON")
    ap.add_argument("--strict", action="store_true", help="cảnh báo cũng tính là lỗi")
    ap.add_argument("--selfcheck", action="store_true", help="chạy 2 ví dụ mẫu + bộ tệp hỏng")
    ap.add_argument("--keep-dir", help="(selfcheck) giữ lại thư mục tệp hỏng để xem")
    args = ap.parse_args(argv)
    if args.selfcheck:
        return cmd_selfcheck(args.keep_dir, args.schema)
    zip_target = args.zip_path or (args.target if (args.target and args.target.endswith(".zip")) else None)
    if zip_target:
        rep = validate_zip(zip_target, args.schema, strict=args.strict)
        target_label = zip_target
    else:
        if not args.target:
            ap.print_usage()
            return 2
        bp = args.target if args.target.endswith(".json") else os.path.join(args.target, "behavior.json")
        if not os.path.isfile(bp):
            print("không thấy %s" % bp, file=sys.stderr)
            return 2
        rep = validate_bundle(bp, args.schema)
        target_label = os.path.dirname(os.path.abspath(bp))
    failed = bool(rep.errors) or (args.strict and bool(rep.warnings))
    if args.json:
        print(json.dumps({"ok": not failed, "errors": rep.errors, "warnings": rep.warnings, "measurements": rep.measurements}, ensure_ascii=False, indent=2))
    else:
        print("Gói: %s" % target_label)
        for f in rep.findings:
            print("  %s %-28s %s" % ("✗" if f["level"] == "error" else "!", f["code"], f["message"]))
        for layer, m in rep.measurements.items():
            print("  · %-8s %s" % (layer, json.dumps(m, ensure_ascii=False)))
        print("KẾT QUẢ: %s (lỗi=%d, cảnh báo=%d)" % ("CHƯA ĐẠT" if failed else "ĐẠT", len(rep.errors), len(rep.warnings)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
