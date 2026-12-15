#!/usr/bin/env python3
"""vertex_ao.py — AO bán cầu theo đỉnh (COLOR_0 u8 VEC4) cho BLDG__*, DECOR__*, ZONE__*__MASS; thuần stdlib, tất định."""
from __future__ import annotations

import argparse
import math
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import validate_bundle as vb  # noqa: E402

AO_PREFIXES = ("BLDG__", "DECOR__")
AO_ZONE_SUFFIX = "__MASS"
SKIP_PREFIXES = ("UNIT__", "FLOOR__")
DEFAULT_RAYS = 16
DEFAULT_RADIUS_M = 12.0
DEFAULT_VOXEL_M = 1.0
MIN_ELEVATION_SIN = 0.30
ORIGIN_OFFSET_FACTOR = 0.5
CLEARANCE_FACTOR = 1.05
AO_CONTRAST_POWER = 1.5
RETEXTURE_BASE_JPEG_QUALITY = 90
TANGENT_SKIP_PREFIXES = ("FLOOR__", "UNIT__")
_CELL_SPAN = 1 << 21
_CELL_HALF = 1 << 20
_IDENTITY = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]


def hemisphere_directions(count: int = DEFAULT_RAYS, seed: int = 7) -> list[tuple[float, float, float]]:
    golden = math.pi * (3.0 - math.sqrt(5.0))
    phase = (seed * 0.61803398875) % 1.0
    dirs = []
    for i in range(count):
        z = 1.0 - (i + 0.5) / float(count)
        z = max(MIN_ELEVATION_SIN, math.sqrt(z))
        r = math.sqrt(max(0.0, 1.0 - z * z))
        ang = golden * i + phase * 2.0 * math.pi
        dirs.append((round(r * math.cos(ang), 9), round(z, 9), round(r * math.sin(ang), 9)))
    return dirs


def quantize_ao(value: float) -> int:
    if value != value:
        return 255
    return max(0, min(255, int(round(value * 255.0))))


def _cell_key(ix: int, iy: int, iz: int) -> int:
    return ((ix + _CELL_HALF) * _CELL_SPAN + (iy + _CELL_HALF)) * _CELL_SPAN + (iz + _CELL_HALF)


def _voxelize(tris: list[tuple], voxel_m: float) -> set[int]:
    occ: set[int] = set()
    inv = 1.0 / voxel_m
    half_step = voxel_m * 0.5
    for a, b, c in tris:
        e1 = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
        e2 = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
        longest = max(math.hypot(e1[0], e1[1], e1[2]), math.hypot(e2[0], e2[1], e2[2]),
                      math.hypot(c[0] - b[0], c[1] - b[1], c[2] - b[2]))
        n = max(1, int(math.ceil(longest / half_step)))
        for i in range(n + 1):
            s = i / float(n)
            for j in range(n + 1 - i):
                t = j / float(n)
                px = a[0] + e1[0] * s + e2[0] * t
                py = a[1] + e1[1] * s + e2[1] * t
                pz = a[2] + e1[2] * s + e2[2] * t
                occ.add(_cell_key(math.floor(px * inv), math.floor(py * inv), math.floor(pz * inv)))
    return occ


def _tangent_frame(n: tuple[float, float, float]) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    helper = (0.0, 0.0, 1.0) if abs(n[1]) > 0.9 else (0.0, 1.0, 0.0)
    tx = helper[1] * n[2] - helper[2] * n[1]
    ty = helper[2] * n[0] - helper[0] * n[2]
    tz = helper[0] * n[1] - helper[1] * n[0]
    tl = math.sqrt(tx * tx + ty * ty + tz * tz) or 1.0
    t = (tx / tl, ty / tl, tz / tl)
    b = (n[1] * t[2] - n[2] * t[1], n[2] * t[0] - n[0] * t[2], n[0] * t[1] - n[1] * t[0])
    return t, b


def compute_vertex_ao(
    positions: list[tuple[float, float, float]],
    normals: list[tuple[float, float, float]],
    occluder_tris: list[tuple],
    strength: float = 1.0,
    rays: int = DEFAULT_RAYS,
    radius_m: float = DEFAULT_RADIUS_M,
    voxel_m: float = DEFAULT_VOXEL_M,
    occupancy: set[int] | None = None,
) -> list[float]:
    strength = max(0.0, min(1.0, float(strength)))
    if not positions:
        return []
    if strength <= 0.0:
        return [1.0] * len(positions)
    occ = occupancy if occupancy is not None else _voxelize(occluder_tris, voxel_m)
    dirs = hemisphere_directions(rays)
    weights = [d[1] for d in dirs]
    total_w = sum(weights)
    inv = 1.0 / voxel_m
    offset = voxel_m * ORIGIN_OFFSET_FACTOR
    clearance = voxel_m * CLEARANCE_FACTOR
    steps = max(1, int(math.ceil(radius_m / voxel_m)))
    cache: dict[tuple, float] = {}
    out = [1.0] * len(positions)
    for idx, (p, n) in enumerate(zip(positions, normals)):
        nl = math.sqrt(n[0] * n[0] + n[1] * n[1] + n[2] * n[2])
        if nl < 1e-9:
            continue
        n = (n[0] / nl, n[1] / nl, n[2] / nl)
        key = (round(p[0], 3), round(p[1], 3), round(p[2], 3), round(n[0], 3), round(n[1], 3), round(n[2], 3))
        if key in cache:
            out[idx] = cache[key]
            continue
        t, b = _tangent_frame(n)
        ox = p[0] + n[0] * offset
        oy = p[1] + n[1] * offset
        oz = p[2] + n[2] * offset
        visible_w = 0.0
        for d, w in zip(dirs, weights):
            dx = t[0] * d[0] + n[0] * d[1] + b[0] * d[2]
            dy = t[1] * d[0] + n[1] * d[1] + b[1] * d[2]
            dz = t[2] * d[0] + n[2] * d[1] + b[2] * d[2]
            blocked = False
            if dy < -1e-9:
                if oy <= 0.0 or (oy / -dy) <= radius_m:
                    blocked = True
            elif oy < 0.0 and dy > 1e-9 and (-oy / dy) <= radius_m:
                blocked = True
            if not blocked:
                t_start = max(0.0, (clearance - offset) / max(d[1], MIN_ELEVATION_SIN))
                for s in range(1, steps + 1):
                    dist = s * voxel_m
                    if dist < t_start:
                        continue
                    if dist > radius_m:
                        break
                    cx = ox + dx * dist
                    cy = oy + dy * dist
                    cz = oz + dz * dist
                    if _cell_key(math.floor(cx * inv), math.floor(cy * inv), math.floor(cz * inv)) in occ:
                        blocked = True
                        break
            if not blocked:
                visible_w += w
        visibility = visible_w / total_w if total_w > 0 else 1.0
        ao = 1.0 - strength * math.pow(max(0.0, 1.0 - visibility), AO_CONTRAST_POWER)
        ao = max(0.0, min(1.0, ao))
        cache[key] = ao
        out[idx] = ao
    return out


def _read_vec(gltf: dict, binary: bytes, acc_idx: int, comps: int) -> list[tuple]:
    acc = gltf["accessors"][acc_idx]
    bv = gltf["bufferViews"][acc["bufferView"]]
    base = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    stride = bv.get("byteStride", 4 * comps)
    fmt = "<" + "f" * comps
    return [struct.unpack_from(fmt, binary, base + i * stride) for i in range(acc["count"])]


def _read_indices(gltf: dict, binary: bytes, prim: dict, vertex_count: int) -> list[int]:
    if "indices" not in prim:
        return list(range(vertex_count))
    acc = gltf["accessors"][prim["indices"]]
    bv = gltf["bufferViews"][acc["bufferView"]]
    base = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    ct = acc["componentType"]
    fmt, size = {5121: ("<B", 1), 5123: ("<H", 2), 5125: ("<I", 4)}[ct]
    return [struct.unpack_from(fmt, binary, base + i * size)[0] for i in range(acc["count"])]


def _face_normals_accumulated(positions: list[tuple], indices: list[int]) -> list[tuple[float, float, float]]:
    acc = [[0.0, 0.0, 0.0] for _ in positions]
    for i in range(0, len(indices) - 2, 3):
        ia, ib, ic = indices[i], indices[i + 1], indices[i + 2]
        a, b, c = positions[ia], positions[ib], positions[ic]
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        for k in (ia, ib, ic):
            acc[k][0] += nx
            acc[k][1] += ny
            acc[k][2] += nz
    out = []
    for v in acc:
        ln = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
        out.append((v[0] / ln, v[1] / ln, v[2] / ln) if ln > 1e-12 else (0.0, 1.0, 0.0))
    return out


def _transform(points: list[tuple], m: list) -> list[tuple[float, float, float]]:
    if m == _IDENTITY:
        return [(float(p[0]), float(p[1]), float(p[2])) for p in points]
    out = []
    for x, y, z in points:
        out.append((m[0][0] * x + m[0][1] * y + m[0][2] * z + m[0][3], m[1][0] * x + m[1][1] * y + m[1][2] * z + m[1][3], m[2][0] * x + m[2][1] * y + m[2][2] * z + m[2][3]))
    return out


def _normal_transform(normals: list[tuple], m: list) -> list[tuple[float, float, float]]:
    if m == _IDENTITY:
        return [(float(n[0]), float(n[1]), float(n[2])) for n in normals]
    out = []
    for x, y, z in normals:
        nx, ny, nz = m[0][0] * x + m[0][1] * y + m[0][2] * z, m[1][0] * x + m[1][1] * y + m[1][2] * z, m[2][0] * x + m[2][1] * y + m[2][2] * z
        ln = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        out.append((nx / ln, ny / ln, nz / ln))
    return out


def _world_matrices(gltf: dict) -> dict[int, list]:
    nodes = gltf.get("nodes", [])
    parent: dict[int, int] = {}
    for i, n in enumerate(nodes):
        for c in n.get("children", []):
            parent[c] = i
    cache: dict[int, list] = {}

    def world(i: int) -> list:
        if i in cache:
            return cache[i]
        local = vb._node_local_matrix(nodes[i])
        m = vb._mat_mul(world(parent[i]), local) if i in parent else local
        cache[i] = m
        return m

    return {i: world(i) for i in range(len(nodes))}


def _wants_ao(name: str) -> bool:
    if name.startswith(SKIP_PREFIXES):
        return False
    if name.startswith(AO_PREFIXES):
        return True
    return name.startswith("ZONE__") and name.endswith(AO_ZONE_SUFFIX)


def _node_hidden(gltf: dict, idx: int, parents: dict[int, int]) -> bool:
    i: int | None = idx
    while i is not None:
        if (gltf["nodes"][i].get("extras") or {}).get("visible") is False:
            return True
        i = parents.get(i)
    return False


def _scale_byte(channel: int, ao: float) -> int:
    return max(0, min(255, int(round(channel * max(0.0, min(1.0, ao))))))


def _read_existing_tint(gltf: dict, binary: bytes, prim: dict, count: int) -> list[tuple[int, int, int]] | None:
    acc_idx = prim.get("attributes", {}).get("COLOR_0")
    if acc_idx is None:
        return None
    acc = gltf["accessors"][acc_idx]
    if acc.get("componentType") != 5121 or acc.get("count") != count:
        return None
    comps = 4 if acc.get("type") == "VEC4" else 3
    bv = gltf["bufferViews"][acc["bufferView"]]
    off = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    stride = bv.get("byteStride", comps)
    return [struct.unpack_from("<BBB", binary, off + stride * i) for i in range(count)]


def apply_vertex_ao(gltf: dict, binary: bytes, strength: float = 1.0, rays: int = DEFAULT_RAYS,
                    radius_m: float = DEFAULT_RADIUS_M, voxel_m: float = DEFAULT_VOXEL_M,
                    target_names: set[str] | None = None) -> tuple[dict, bytes, dict]:
    nodes = gltf.get("nodes", [])
    parents: dict[int, int] = {}
    for i, n in enumerate(nodes):
        for c in n.get("children", []):
            parents[c] = i
    worlds = _world_matrices(gltf)
    occluder_tris: list[tuple] = []
    targets: list[tuple[str, int, dict, list, list, list]] = []
    stats = {"nodes": [], "degenerate": [], "vertices": 0, "triangles_occluding": 0, "tinted_nodes": []}
    for i, n in enumerate(nodes):
        if "mesh" not in n:
            continue
        name = n.get("name", "")
        hidden = _node_hidden(gltf, i, parents)
        for prim in gltf["meshes"][n["mesh"]].get("primitives", []):
            attrs = prim.get("attributes", {})
            if "POSITION" not in attrs:
                continue
            pos = _transform(_read_vec(gltf, binary, attrs["POSITION"], 3), worlds[i])
            idx = _read_indices(gltf, binary, prim, len(pos))
            if not hidden:
                for k in range(0, len(idx) - 2, 3):
                    occluder_tris.append((pos[idx[k]], pos[idx[k + 1]], pos[idx[k + 2]]))
            if not _wants_ao(name):
                continue
            if target_names is not None and name not in target_names:
                continue
            if "NORMAL" in attrs:
                nrm = _normal_transform(_read_vec(gltf, binary, attrs["NORMAL"], 3), worlds[i])
            else:
                nrm = _face_normals_accumulated(pos, idx)
            targets.append((name, i, prim, pos, nrm, idx))
    stats["triangles_occluding"] = len(occluder_tris)
    occupancy = _voxelize(occluder_tris, voxel_m) if strength > 0.0 else set()
    out_binary = bytearray(binary)
    for name, _, prim, pos, nrm, idx in targets:
        ys = [p[1] for p in pos]
        height = (max(ys) - min(ys)) if ys else 0.0
        area = 0.0
        for k in range(0, len(idx) - 2, 3):
            a, b, c = pos[idx[k]], pos[idx[k + 1]], pos[idx[k + 2]]
            ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
            vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
            area += 0.5 * math.sqrt((uy * vz - uz * vy) ** 2 + (uz * vx - ux * vz) ** 2 + (ux * vy - uy * vx) ** 2)
        if height <= 1e-6 or area <= 1e-9:
            if name not in stats["degenerate"]:
                stats["degenerate"].append(name)
            continue
        ao = compute_vertex_ao(pos, nrm, [], strength=strength, rays=rays, radius_m=radius_m, voxel_m=voxel_m, occupancy=occupancy)
        tint = _read_existing_tint(gltf, binary, prim, len(ao))
        if tint is None:
            blob = b"".join(struct.pack("<BBBB", quantize_ao(v), quantize_ao(v), quantize_ao(v), 255) for v in ao)
        else:
            blob = b"".join(struct.pack("<BBBB", _scale_byte(r, v), _scale_byte(g, v), _scale_byte(b, v), 255) for (r, g, b), v in zip(tint, ao))
            stats["tinted_nodes"].append(name)
        while len(out_binary) % 4:
            out_binary.append(0)
        gltf.setdefault("bufferViews", []).append({"buffer": 0, "byteOffset": len(out_binary), "byteLength": len(blob), "target": 34962})
        out_binary += blob
        gltf.setdefault("accessors", []).append({"bufferView": len(gltf["bufferViews"]) - 1, "componentType": 5121, "normalized": True,
                                                 "count": len(ao), "type": "VEC4"})
        prim["attributes"]["COLOR_0"] = len(gltf["accessors"]) - 1
        stats["nodes"].append(name)
        stats["vertices"] += len(ao)
    gltf["buffers"] = [{"byteLength": len(out_binary)}]
    return gltf, bytes(out_binary), stats


def repack_buffer_views(gltf: dict, binary: bytes, replacements: dict[int, bytes]) -> bytes:
    out = bytearray()
    for i, bv in enumerate(gltf.get("bufferViews", [])):
        blob = replacements.get(i)
        if blob is None:
            off = bv.get("byteOffset", 0)
            blob = binary[off: off + bv["byteLength"]]
        while len(out) % 4:
            out.append(0)
        bv["byteOffset"] = len(out)
        bv["byteLength"] = len(blob)
        bv["buffer"] = 0
        out += blob
    gltf["buffers"] = [{"byteLength": len(out)}]
    return bytes(out)


def add_tangents(gltf: dict, binary: bytes) -> tuple[dict, bytes, int]:
    import material_recipes

    out = bytearray(binary)
    added = 0
    mats = gltf.get("materials", [])
    skip_meshes = {n["mesh"] for n in gltf.get("nodes", []) if "mesh" in n and str(n.get("name", "")).startswith(TANGENT_SKIP_PREFIXES)}
    for mesh_index, mesh in enumerate(gltf.get("meshes", [])):
        if mesh_index in skip_meshes:
            continue
        for prim in mesh.get("primitives", []):
            attrs = prim.get("attributes", {})
            mat = mats[prim["material"]] if "material" in prim and prim["material"] < len(mats) else {}
            if "normalTexture" not in mat or "TANGENT" in attrs or not {"POSITION", "NORMAL", "TEXCOORD_0"} <= set(attrs):
                continue
            pos = _read_vec(gltf, binary, attrs["POSITION"], 3)
            nrm = _read_vec(gltf, binary, attrs["NORMAL"], 3)
            uvs = _read_vec(gltf, binary, attrs["TEXCOORD_0"], 2)
            idx = _read_indices(gltf, binary, prim, len(pos))
            tangents = material_recipes.compute_tangents(pos, nrm, uvs, idx)
            blob = b"".join(struct.pack("<ffff", *t) for t in tangents)
            while len(out) % 4:
                out.append(0)
            gltf["bufferViews"].append({"buffer": 0, "byteOffset": len(out), "byteLength": len(blob), "target": 34962})
            out += blob
            gltf["accessors"].append({"bufferView": len(gltf["bufferViews"]) - 1, "componentType": 5126, "count": len(tangents), "type": "VEC4"})
            attrs["TANGENT"] = len(gltf["accessors"]) - 1
            added += 1
    gltf["buffers"] = [{"byteLength": len(out)}]
    return gltf, bytes(out), added


def _ground_image_indices(gltf: dict) -> set[int]:
    keep: set[int] = set()
    textures = gltf.get("textures", [])
    for node in gltf.get("nodes", []):
        if node.get("name") != "DECOR__ground" or "mesh" not in node:
            continue
        for prim in gltf["meshes"][node["mesh"]].get("primitives", []):
            mat = gltf["materials"][prim["material"]] if "material" in prim else {}
            ref = (mat.get("pbrMetallicRoughness") or {}).get("baseColorTexture")
            if ref and ref.get("index") is not None and ref["index"] < len(textures):
                keep.add(textures[ref["index"]].get("source"))
    return keep


def convert_opaque_png_to_jpeg(gltf: dict, binary: bytes, min_px: int = 128) -> tuple[dict, bytes, int]:
    import material_recipes

    keep = _ground_image_indices(gltf)
    replacements: dict[int, bytes] = {}
    converted = 0
    for i, img in enumerate(gltf.get("images", [])):
        if img.get("mimeType") != "image/png" or "bufferView" not in img or i in keep:
            continue
        bv = gltf["bufferViews"][img["bufferView"]]
        blob = binary[bv.get("byteOffset", 0): bv.get("byteOffset", 0) + bv["byteLength"]]
        decoded = vb.png_decode_rgb(blob)
        if decoded is None:
            continue
        w, h, ch, data = decoded
        if min(w, h) < min_px:
            continue
        if ch == 4 and any(data[k] != 255 for k in range(3, len(data), 4)):
            continue
        rgb = bytes(data) if ch == 3 else bytes(data[k] for k in range(len(data)) if k % 4 != 3)
        jpeg, mime = material_recipes.encode_texture(w, h, rgb, 3)
        replacements[img["bufferView"]] = jpeg
        img["mimeType"] = mime
        converted += 1
    if replacements:
        binary = repack_buffer_views(gltf, binary, replacements)
    return gltf, binary, converted


def _shell_material_indices(gltf: dict) -> list[int]:
    out: list[int] = []
    for node in gltf.get("nodes", []):
        name = node.get("name", "")
        if "mesh" not in node or not (name.startswith("BLDG__") and name.endswith("__SHELL")):
            continue
        for prim in gltf["meshes"][node["mesh"]].get("primitives", []):
            if "material" in prim and prim["material"] not in out:
                out.append(prim["material"])
    return out


def retexture_shells(gltf: dict, binary: bytes, arch_style: dict, width: int = 1024, height: int = 1024, bays: int = 4, floors: int = 4) -> tuple[dict, bytes, int]:
    import generate_bundle
    import material_recipes

    mats = gltf.get("materials", [])
    targets = [i for i in _shell_material_indices(gltf) if "normalTexture" in mats[i] or "baseColorTexture" in (mats[i].get("pbrMetallicRoughness") or {})]
    if not targets:
        return gltf, binary, 0
    base_png = generate_bundle.make_clean_png(width, height, "facade", arch_style=arch_style, facade_bays=bays, facade_floors=floors)
    w, h, ch, data = vb.png_decode_rgb(base_png)
    rgb = bytes(data) if ch == 3 else bytes(data[k] for k in range(len(data)) if k % 4 != 3)
    w2, h2, rgb2 = material_recipes.downsample_rgb(w, h, rgb, 2)
    mr_full, nm, em_full = material_recipes.derive_pbr_maps(w2, h2, rgb2, None)
    w4, h4, mr = material_recipes.downsample_rgb(w2, h2, mr_full, 2)
    _, _, em = material_recipes.downsample_rgb(w2, h2, em_full, 2)
    replacements: dict[int, bytes] = {}
    textures = gltf.setdefault("textures", [])
    images = gltf.setdefault("images", [])
    samplers = gltf.setdefault("samplers", [{"magFilter": 9729, "minFilter": 9987, "wrapS": 10497, "wrapT": 10497}])

    def _slot(blob: bytes, mime: str, existing_ref: dict | None) -> dict:
        if existing_ref is not None and existing_ref.get("index") is not None:
            tex = textures[existing_ref["index"]]
            img = images[tex["source"]]
            if "bufferView" in img:
                replacements[img["bufferView"]] = blob
                img["mimeType"] = mime
                return existing_ref
        gltf.setdefault("bufferViews", []).append({"buffer": 0, "byteOffset": 0, "byteLength": 0})
        images.append({"mimeType": mime, "bufferView": len(gltf["bufferViews"]) - 1})
        replacements[len(gltf["bufferViews"]) - 1] = blob
        textures.append({"source": len(images) - 1, "sampler": 0})
        return {"index": len(textures) - 1}

    shared: dict[str, dict] = {}
    for mi in targets:
        mat = mats[mi]
        pbr = mat.setdefault("pbrMetallicRoughness", {})
        pbr["baseColorFactor"] = [1.0, 1.0, 1.0, 1.0]
        pbr["metallicFactor"] = 1.0
        pbr["roughnessFactor"] = 1.0
        for key, blob_mime, holder, field in (
            ("base", material_recipes.encode_texture(w, h, rgb, 3, RETEXTURE_BASE_JPEG_QUALITY), pbr, "baseColorTexture"),
            ("mr", material_recipes.encode_texture(w4, h4, mr, 3), pbr, "metallicRoughnessTexture"),
            ("nm", material_recipes.encode_texture(w2, h2, nm, 3), mat, "normalTexture"),
            ("em", material_recipes.encode_texture(w4, h4, em, 3), mat, "emissiveTexture"),
        ):
            ref = holder.get(field)
            if key in shared and ref is None:
                holder[field] = dict(shared[key])
                continue
            new_ref = _slot(blob_mime[0], blob_mime[1], ref if isinstance(ref, dict) else None)
            holder[field] = dict(new_ref) if ref is None else ref
            shared.setdefault(key, dict(holder[field]))
        mat["emissiveFactor"] = [1.0, 1.0, 1.0]
    binary = repack_buffer_views(gltf, binary, replacements)
    return gltf, binary, len(targets)


def make_materials_opaque(gltf: dict) -> int:
    changed = 0
    for mat in gltf.get("materials", []):
        pbr = mat.setdefault("pbrMetallicRoughness", {})
        base = list(pbr.get("baseColorFactor", [1.0, 1.0, 1.0, 1.0]))
        if mat.get("alphaMode") == "BLEND" or (len(base) == 4 and base[3] < 0.999):
            base = base[:3] + [1.0] if len(base) == 4 else base
            pbr["baseColorFactor"] = base
            mat.pop("alphaMode", None)
            changed += 1
    return changed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("glb")
    ap.add_argument("--out")
    ap.add_argument("--strength", type=float, default=1.0)
    ap.add_argument("--rays", type=int, default=DEFAULT_RAYS)
    ap.add_argument("--radius", type=float, default=DEFAULT_RADIUS_M)
    ap.add_argument("--no-ao", action="store_true", help="bỏ qua bước AO (chỉ chạy các bước hậu xử lý khác)")
    ap.add_argument("--tangents", action="store_true", help="thêm TANGENT cho primitive có normalTexture")
    ap.add_argument("--jpeg", action="store_true", help="đổi ảnh PNG không alpha (trừ DECOR__ground) sang JPEG 4:4:4 q92")
    ap.add_argument("--opaque", action="store_true", help="đưa mọi vật liệu BLEND về OPAQUE (dùng cho context.glb)")
    ap.add_argument("--facade-style", help="site_plan.json hoặc JSON architecture_style: thay bộ ảnh mặt dựng BLDG__*__SHELL bằng facade 1024² theo bảng màu (REQ-01)")
    ap.add_argument("--facade-bays", type=int, default=4)
    ap.add_argument("--facade-floors", type=int, default=4)
    args = ap.parse_args(argv)
    gltf, binary, _ = vb.read_glb(args.glb)
    notes = []
    if args.opaque:
        notes.append("%d vật liệu -> OPAQUE" % make_materials_opaque(gltf))
    if args.facade_style:
        import json
        with open(args.facade_style, encoding="utf-8") as fh:
            style_doc = json.load(fh)
        style = style_doc.get("architecture_style") if isinstance(style_doc, dict) and "architecture_style" in style_doc else style_doc
        gltf, binary, n = retexture_shells(gltf, binary, style or {}, bays=args.facade_bays, floors=args.facade_floors)
        notes.append("%d vật liệu vỏ tháp thay facade theo bảng màu" % n)
    if args.jpeg:
        gltf, binary, n = convert_opaque_png_to_jpeg(gltf, binary)
        notes.append("%d ảnh PNG -> JPEG" % n)
    if args.tangents:
        gltf, binary, n = add_tangents(gltf, binary)
        notes.append("%d primitive thêm TANGENT" % n)
    if not args.no_ao:
        gltf, binary, stats = apply_vertex_ao(gltf, binary, strength=args.strength, rays=args.rays, radius_m=args.radius)
        notes.append("AO %d node, %d đỉnh, suy biến: %s" % (len(stats["nodes"]), stats["vertices"], ", ".join(stats["degenerate"]) or "-"))
    vb.write_glb(args.out or args.glb, gltf, binary)
    print("; ".join(notes))
    return 0


if __name__ == "__main__":
    sys.exit(main())
