#!/usr/bin/env python3
"""batch_draws.py: gộp primitive trong node để giảm lệnh vẽ (D-2/D-3 v2.3).

Trong một node: mọi primitive OPAQUE không phải kính gộp theo bộ texture; vật liệu trơn (không texture) chuyển sang
atlas ô màu dùng chung (<= 64x64) và gộp thành 1 primitive. BLEND/MASK/kính giữ riêng. Giữa các node: chỉ gộp node
DECOR__* tự do (không móc viewer, không extras, không transform, không được behavior.json nhắc tên) vào DECOR__batched.
"""
from __future__ import annotations

import math
import re
import struct
import sys
import os

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import material_recipes
import vertex_ao

GLASS_RE = re.compile(r"glass|kinh|window|cua-so", re.IGNORECASE)
VIEWER_HOOK_PREFIXES = ("BLDG__", "ZONE__", "FLOOR__", "UNIT__", "CONTEXT__", "DECOR__tree", "DECOR__rooftop_")
VIEWER_HOOK_NAMES = frozenset({"DECOR__ground", "DECOR__life_static", "DECOR__amenities"})
BATCHED_NODE_NAME = "DECOR__batched"
PLAIN_MATERIAL_NAME = "m_plain_cells"
CELL_PX = 8
ATLAS_MAX_PX = 64
NEAREST = 9728
CLAMP = 33071
FLOAT = 5126
UBYTE = 5121
USHORT = 5123
UINT = 5125
ARRAY_BUFFER = 34962
ELEMENT_ARRAY_BUFFER = 34963
HIDDEN_PREFIXES = ("FLOOR__", "UNIT__")


def is_viewer_hook(name: str) -> bool:
    return name in VIEWER_HOOK_NAMES or name.startswith(VIEWER_HOOK_PREFIXES)


def _material_mode(mat: dict) -> str:
    return mat.get("alphaMode", "OPAQUE")


def _texture_key(mat: dict) -> tuple:
    pbr = mat.get("pbrMetallicRoughness", {})
    return (
        (pbr.get("baseColorTexture") or {}).get("index"),
        (pbr.get("metallicRoughnessTexture") or {}).get("index"),
        (mat.get("normalTexture") or {}).get("index"),
        (mat.get("emissiveTexture") or {}).get("index"),
    )


def _is_plain(mat: dict) -> bool:
    return all(v is None for v in _texture_key(mat))


def _plain_key(mat: dict) -> tuple:
    pbr = mat.get("pbrMetallicRoughness", {})
    rgba = list(pbr.get("baseColorFactor", [1.0, 1.0, 1.0, 1.0])) + [1.0] * 4
    rgb = tuple(max(0, min(255, int(round(float(c) * 255.0)))) for c in rgba[:3])
    metallic = max(0, min(255, int(round(float(pbr.get("metallicFactor", 1.0)) * 255.0))))
    roughness = max(0, min(255, int(round(float(pbr.get("roughnessFactor", 1.0)) * 255.0))))
    return rgb + (metallic, roughness, bool(mat.get("doubleSided", False)))


def _node_has_transform(node: dict) -> bool:
    return any(k in node for k in ("matrix", "translation", "rotation", "scale"))


def _parents(nodes: list[dict]) -> dict[int, int]:
    out: dict[int, int] = {}
    for i, n in enumerate(nodes):
        for c in n.get("children", []):
            out[c] = i
    return out


def _hidden(nodes: list[dict], idx: int, parents: dict[int, int]) -> bool:
    i: int | None = idx
    while i is not None:
        if (nodes[i].get("extras") or {}).get("visible") is False:
            return True
        i = parents.get(i)
    return False


def _read_float_attr(gltf: dict, binary: bytes, acc_idx: int, comps: int) -> list[tuple]:
    return vertex_ao._read_vec(gltf, binary, acc_idx, comps)


def _read_color0(gltf: dict, binary: bytes, acc_idx: int) -> list[tuple[int, int, int, int]]:
    acc = gltf["accessors"][acc_idx]
    bv = gltf["bufferViews"][acc["bufferView"]]
    off = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    count = acc["count"]
    comps = 4 if acc["type"] == "VEC4" else 3
    if acc["componentType"] == UBYTE:
        stride = bv.get("byteStride", comps)
        rows = [struct.unpack_from("<" + "B" * comps, binary, off + stride * i) for i in range(count)]
    elif acc["componentType"] == FLOAT:
        stride = bv.get("byteStride", 4 * comps)
        rows = [tuple(max(0, min(255, int(round(v * 255.0)))) for v in struct.unpack_from("<" + "f" * comps, binary, off + stride * i)) for i in range(count)]
    else:
        stride = bv.get("byteStride", 2 * comps)
        rows = [tuple(v >> 8 for v in struct.unpack_from("<" + "H" * comps, binary, off + stride * i)) for i in range(count)]
    return [tuple(r) + (255,) * (4 - len(r)) for r in rows]


class _Prim:
    def __init__(self, gltf: dict, binary: bytes, prim: dict) -> None:
        attrs = prim["attributes"]
        self.pos = _read_float_attr(gltf, binary, attrs["POSITION"], 3)
        count = len(self.pos)
        self.idx = vertex_ao._read_indices(gltf, binary, prim, count)
        self.nrm = _read_float_attr(gltf, binary, attrs["NORMAL"], 3) if "NORMAL" in attrs else vertex_ao._face_normals_accumulated(self.pos, self.idx)
        self.uv = _read_float_attr(gltf, binary, attrs["TEXCOORD_0"], 2) if "TEXCOORD_0" in attrs else [(0.0, 0.0)] * count
        self.color = _read_color0(gltf, binary, attrs["COLOR_0"]) if "COLOR_0" in attrs else None
        self.tangent = _read_float_attr(gltf, binary, attrs["TANGENT"], 4) if "TANGENT" in attrs else None
        self.material = prim["material"]


class _Writer:
    def __init__(self, gltf: dict) -> None:
        self.gltf = gltf
        self.views = gltf.setdefault("bufferViews", [])
        self.accessors = gltf.setdefault("accessors", [])
        self.blobs: dict[int, bytes] = {}

    def view(self, blob: bytes, target: int) -> int:
        self.views.append({"buffer": 0, "byteOffset": 0, "byteLength": len(blob), "target": target})
        self.blobs[len(self.views) - 1] = blob
        return len(self.views) - 1

    def accessor(self, blob: bytes, target: int, comp: int, count: int, kind: str, extra: dict | None = None) -> int:
        acc = {"bufferView": self.view(blob, target), "componentType": comp, "count": count, "type": kind}
        if extra:
            acc.update(extra)
        self.accessors.append(acc)
        return len(self.accessors) - 1


def _write_merged(writer: _Writer, parts: list[_Prim], material: int, want_tangent: bool, uv_override: dict[int, tuple[float, float]] | None) -> dict:
    pos: list[tuple] = []
    nrm: list[tuple] = []
    uv: list[tuple] = []
    col: list[tuple] = []
    tan: list[tuple] = []
    idx: list[int] = []
    has_color = any(p.color is not None for p in parts)
    for p in parts:
        base = len(pos)
        pos.extend(p.pos)
        nrm.extend(p.nrm)
        if uv_override is not None and p.material in uv_override:
            uv.extend([uv_override[p.material]] * len(p.pos))
        else:
            uv.extend(p.uv)
        if has_color:
            col.extend(p.color if p.color is not None else [(255, 255, 255, 255)] * len(p.pos))
        if want_tangent:
            if p.tangent is not None:
                tan.extend(p.tangent)
            else:
                tan.extend(material_recipes.compute_tangents(p.pos, p.nrm, p.uv, p.idx))
        idx.extend(i + base for i in p.idx)
    xs = [p[0] for p in pos]
    ys = [p[1] for p in pos]
    zs = [p[2] for p in pos]
    attrs = {
        "POSITION": writer.accessor(b"".join(struct.pack("<fff", *p) for p in pos), ARRAY_BUFFER, FLOAT, len(pos), "VEC3",
                                    {"min": [min(xs), min(ys), min(zs)], "max": [max(xs), max(ys), max(zs)]}),
        "NORMAL": writer.accessor(b"".join(struct.pack("<fff", *n) for n in nrm), ARRAY_BUFFER, FLOAT, len(nrm), "VEC3"),
        "TEXCOORD_0": writer.accessor(b"".join(struct.pack("<ff", *u) for u in uv), ARRAY_BUFFER, FLOAT, len(uv), "VEC2"),
    }
    if want_tangent:
        attrs["TANGENT"] = writer.accessor(b"".join(struct.pack("<ffff", *t) for t in tan), ARRAY_BUFFER, FLOAT, len(tan), "VEC4")
    if has_color:
        attrs["COLOR_0"] = writer.accessor(b"".join(struct.pack("<BBBB", *c) for c in col), ARRAY_BUFFER, UBYTE, len(col), "VEC4", {"normalized": True})
    use32 = len(pos) > 65535
    idx_blob = b"".join(struct.pack("<I" if use32 else "<H", i) for i in idx)
    indices = writer.accessor(idx_blob, ELEMENT_ARRAY_BUFFER, UINT if use32 else USHORT, len(idx), "SCALAR")
    return {"attributes": attrs, "indices": indices, "material": material, "mode": 4}


def _compact(gltf: dict, binary: bytes, new_blobs: dict[int, bytes]) -> bytes:
    used_acc: set[int] = set()
    for mesh in gltf.get("meshes", []):
        for prim in mesh.get("primitives", []):
            used_acc.update(prim["attributes"].values())
            if "indices" in prim:
                used_acc.add(prim["indices"])
    used_views: set[int] = set()
    for a in sorted(used_acc):
        if "bufferView" in gltf["accessors"][a]:
            used_views.add(gltf["accessors"][a]["bufferView"])
    for img in gltf.get("images", []):
        if "bufferView" in img:
            used_views.add(img["bufferView"])
    view_map: dict[int, int] = {}
    new_views: list[dict] = []
    out = bytearray()
    for i, bv in enumerate(gltf.get("bufferViews", [])):
        if i not in used_views:
            continue
        blob = new_blobs.get(i)
        if blob is None:
            off = bv.get("byteOffset", 0)
            blob = binary[off: off + bv["byteLength"]]
        while len(out) % 4:
            out.append(0)
        nv = {k: v for k, v in bv.items() if k not in ("byteOffset", "byteLength")}
        nv["buffer"] = 0
        nv["byteOffset"] = len(out)
        nv["byteLength"] = len(blob)
        out += blob
        view_map[i] = len(new_views)
        new_views.append(nv)
    acc_map: dict[int, int] = {}
    new_acc: list[dict] = []
    for i, acc in enumerate(gltf.get("accessors", [])):
        if i not in used_acc:
            continue
        na = dict(acc)
        if "bufferView" in na:
            na["bufferView"] = view_map[na["bufferView"]]
        acc_map[i] = len(new_acc)
        new_acc.append(na)
    for mesh in gltf.get("meshes", []):
        for prim in mesh.get("primitives", []):
            prim["attributes"] = {k: acc_map[v] for k, v in prim["attributes"].items()}
            if "indices" in prim:
                prim["indices"] = acc_map[prim["indices"]]
    for img in gltf.get("images", []):
        if "bufferView" in img:
            img["bufferView"] = view_map[img["bufferView"]]
    gltf["bufferViews"] = new_views
    gltf["accessors"] = new_acc
    gltf["buffers"] = [{"byteLength": len(out)}]
    return bytes(out)


def _merge_free_nodes(gltf: dict, reserved: set[str], stats: dict) -> None:
    nodes = gltf.get("nodes", [])
    parents = _parents(nodes)
    scene_idx = gltf.get("scene", 0)
    scenes = gltf.get("scenes") or [{"nodes": []}]
    roots = set(scenes[scene_idx].get("nodes", []))
    free: list[int] = []
    for i, n in enumerate(nodes):
        name = n.get("name", "")
        if not name.startswith("DECOR__") or is_viewer_hook(name) or name in reserved:
            continue
        if "mesh" not in n or n.get("extras") or n.get("children") or _node_has_transform(n) or i not in roots or i in parents:
            continue
        if _hidden(nodes, i, parents):
            continue
        free.append(i)
    if len(free) < 2:
        return
    keep = free[0]
    merged_prims: list[dict] = []
    for i in free:
        merged_prims.extend(gltf["meshes"][nodes[i]["mesh"]]["primitives"])
        if nodes[i]["name"] != BATCHED_NODE_NAME:
            stats["nodes_merged"].append(nodes[i]["name"])
    gltf["meshes"].append({"name": "mesh_batched", "primitives": merged_prims})
    nodes[keep]["mesh"] = len(gltf["meshes"]) - 1
    nodes[keep]["name"] = BATCHED_NODE_NAME
    drop = set(free[1:])
    node_map: dict[int, int] = {}
    new_nodes: list[dict] = []
    for i, n in enumerate(nodes):
        if i in drop:
            continue
        node_map[i] = len(new_nodes)
        new_nodes.append(n)
    for n in new_nodes:
        if "children" in n:
            n["children"] = [node_map[c] for c in n["children"] if c in node_map]
    for sc in scenes:
        sc["nodes"] = [node_map[c] for c in sc.get("nodes", []) if c in node_map]
    gltf["nodes"] = new_nodes
    used_meshes = sorted({n["mesh"] for n in new_nodes if "mesh" in n})
    mesh_map = {m: k for k, m in enumerate(used_meshes)}
    gltf["meshes"] = [gltf["meshes"][m] for m in used_meshes]
    for n in new_nodes:
        if "mesh" in n:
            n["mesh"] = mesh_map[n["mesh"]]


def _ensure_plain_atlas(gltf: dict, writer: _Writer, keys: list[tuple], stats: dict) -> tuple[dict[tuple, int], dict[tuple, tuple[float, float]], int]:
    uniq = sorted(set(keys))
    count = max(1, len(uniq))
    cells_per_row = max(1, math.ceil(math.sqrt(count)))
    atlas_px = CELL_PX
    while atlas_px < cells_per_row * CELL_PX:
        atlas_px *= 2
    cell_px = CELL_PX
    if atlas_px > ATLAS_MAX_PX:
        atlas_px = ATLAS_MAX_PX
        cell_px = max(1, atlas_px // cells_per_row)
    rows = atlas_px // cell_px
    base = bytearray(atlas_px * atlas_px * 4)
    mr = bytearray(atlas_px * atlas_px * 4)
    uvs: dict[tuple, tuple[float, float]] = {}
    for cell, key in enumerate(uniq):
        r, g, b, metallic, roughness, _ds = key
        cx, cy = cell % rows, cell // rows
        for y in range(cy * cell_px, (cy + 1) * cell_px):
            for x in range(cx * cell_px, (cx + 1) * cell_px):
                o = (y * atlas_px + x) * 4
                base[o: o + 4] = bytes((r, g, b, 255))
                mr[o: o + 4] = bytes((0, roughness, metallic, 255))
        uvs[key] = ((cx + 0.5) * cell_px / atlas_px, (cy + 0.5) * cell_px / atlas_px)
    emissive = bytes((0, 0, 0, 255)) * (CELL_PX * CELL_PX)
    images = gltf.setdefault("images", [])
    textures = gltf.setdefault("textures", [])
    samplers = gltf.setdefault("samplers", [])
    samplers.append({"magFilter": NEAREST, "minFilter": NEAREST, "wrapS": CLAMP, "wrapT": CLAMP})
    sampler = len(samplers) - 1

    def add_image(blob: bytes) -> int:
        images.append({"mimeType": "image/png", "bufferView": writer.view(blob, 0)})
        textures.append({"source": len(images) - 1, "sampler": sampler})
        return len(textures) - 1

    t_base = add_image(material_recipes.encode_png(atlas_px, atlas_px, bytes(base), 4))
    t_mr = add_image(material_recipes.encode_png(atlas_px, atlas_px, bytes(mr), 4))
    t_em = add_image(material_recipes.encode_png(CELL_PX, CELL_PX, emissive, 4))
    materials = gltf.setdefault("materials", [])
    mats: dict[tuple, int] = {}
    for key in uniq:
        ds = key[5]
        if ds in mats:
            continue
        mat = {"name": PLAIN_MATERIAL_NAME + ("_ds" if ds else ""),
               "pbrMetallicRoughness": {"baseColorFactor": [1.0, 1.0, 1.0, 1.0], "metallicFactor": 1.0, "roughnessFactor": 1.0,
                                        "baseColorTexture": {"index": t_base}, "metallicRoughnessTexture": {"index": t_mr}},
               "emissiveTexture": {"index": t_em}, "emissiveFactor": [1.0, 1.0, 1.0]}
        if ds:
            mat["doubleSided"] = True
        materials.append(mat)
        mats[ds] = len(materials) - 1
    stats["plain_cells"] = len(uniq)
    stats["atlas_px"] = atlas_px
    stats["cell_px"] = cell_px
    return {k: mats[k[5]] for k in uniq}, uvs, atlas_px


def _fix_image_views(gltf: dict) -> None:
    for img in gltf.get("images", []):
        bv = gltf["bufferViews"][img["bufferView"]]
        bv.pop("target", None)


def _drop_unused_materials(gltf: dict) -> None:
    used: set[int] = set()
    for mesh in gltf.get("meshes", []):
        for prim in mesh.get("primitives", []):
            if "material" in prim:
                used.add(prim["material"])
    mats = gltf.get("materials", [])
    keep = [i for i in range(len(mats)) if i in used]
    if len(keep) == len(mats):
        return
    mat_map = {m: k for k, m in enumerate(keep)}
    gltf["materials"] = [mats[m] for m in keep]
    for mesh in gltf.get("meshes", []):
        for prim in mesh.get("primitives", []):
            if "material" in prim:
                prim["material"] = mat_map[prim["material"]]
    used_tex: set[int] = set()
    for mat in gltf["materials"]:
        pbr = mat.get("pbrMetallicRoughness", {})
        for slot in (pbr.get("baseColorTexture"), pbr.get("metallicRoughnessTexture"), mat.get("normalTexture"), mat.get("emissiveTexture"), mat.get("occlusionTexture")):
            if slot:
                used_tex.add(slot["index"])
    textures = gltf.get("textures", [])
    keep_tex = [i for i in range(len(textures)) if i in used_tex]
    if len(keep_tex) != len(textures):
        tex_map = {t: k for k, t in enumerate(keep_tex)}
        gltf["textures"] = [textures[t] for t in keep_tex]
        for mat in gltf["materials"]:
            pbr = mat.get("pbrMetallicRoughness", {})
            for slot in (pbr.get("baseColorTexture"), pbr.get("metallicRoughnessTexture"), mat.get("normalTexture"), mat.get("emissiveTexture"), mat.get("occlusionTexture")):
                if slot:
                    slot["index"] = tex_map[slot["index"]]
        used_img = {t["source"] for t in gltf["textures"]}
        images = gltf.get("images", [])
        keep_img = [i for i in range(len(images)) if i in used_img]
        img_map = {m: k for k, m in enumerate(keep_img)}
        gltf["images"] = [images[m] for m in keep_img]
        for t in gltf["textures"]:
            t["source"] = img_map[t["source"]]
    if not gltf.get("textures"):
        gltf.pop("textures", None)
        gltf.pop("images", None)
        gltf.pop("samplers", None)


def batch_node_primitives(gltf: dict, binary: bytes, reserved_names: set[str] | None = None) -> tuple[dict, bytes, dict]:
    reserved = set(reserved_names or ())
    stats = {"primitives_before": sum(len(m.get("primitives", [])) for m in gltf.get("meshes", [])),
             "nodes_before": len(gltf.get("nodes", [])), "nodes_merged": [], "plain_cells": 0, "atlas_px": 0, "cell_px": CELL_PX,
             "meshes_batched": []}
    _merge_free_nodes(gltf, reserved, stats)
    nodes = gltf.get("nodes", [])
    parents = _parents(nodes)
    materials = gltf.get("materials", [])
    skip_meshes: set[int] = set()
    for i, n in enumerate(nodes):
        if "mesh" not in n:
            continue
        if n.get("name", "").startswith(HIDDEN_PREFIXES) or _hidden(nodes, i, parents):
            skip_meshes.add(n["mesh"])
    plans: list[tuple[int, list[tuple[str, list[int]]]]] = []
    plain_keys: list[tuple] = []
    for mi, mesh in enumerate(gltf.get("meshes", [])):
        if mi in skip_meshes:
            continue
        prims = mesh.get("primitives", [])
        groups: dict[tuple, list[int]] = {}
        order: list[tuple] = []
        for pi, prim in enumerate(prims):
            if prim.get("mode", 4) != 4 or "material" not in prim or "POSITION" not in prim["attributes"]:
                key: tuple = ("solo", pi)
            else:
                mat = materials[prim["material"]]
                if _material_mode(mat) != "OPAQUE" or GLASS_RE.search(mat.get("name", "")):
                    key = ("solo", pi)
                elif _is_plain(mat):
                    key = ("plain",)
                    plain_keys.append(_plain_key(mat))
                else:
                    key = ("tex",) + _texture_key(mat) + (prim["material"],)
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(pi)
        plans.append((mi, [(k, groups[k]) for k in order]))
    writer = _Writer(gltf)
    plain_mat: dict[tuple, int] = {}
    plain_uv: dict[tuple, tuple[float, float]] = {}
    if plain_keys:
        plain_mat, plain_uv, _ = _ensure_plain_atlas(gltf, writer, plain_keys, stats)
    for mi, groups in plans:
        mesh = gltf["meshes"][mi]
        prims = mesh["primitives"]
        new_prims: list[dict] = []
        changed = False
        for key, members in groups:
            if key[0] == "solo":
                new_prims.append(prims[members[0]])
                continue
            if key[0] == "tex" and len(members) == 1:
                new_prims.append(prims[members[0]])
                continue
            parts = [_Prim(gltf, binary, prims[pi]) for pi in members]
            if key[0] == "plain":
                uv_override = {p.material: plain_uv[_plain_key(materials[p.material])] for p in parts}
                target_mat = plain_mat[_plain_key(materials[parts[0].material])]
                new_prims.append(_write_merged(writer, parts, target_mat, False, uv_override))
            else:
                target_mat = key[-1]
                want_tangent = "normalTexture" in materials[target_mat]
                new_prims.append(_write_merged(writer, parts, target_mat, want_tangent, None))
            changed = True
        if changed:
            mesh["primitives"] = new_prims
            stats["meshes_batched"].append(mi)
    _drop_unused_materials(gltf)
    binary = _compact(gltf, binary, writer.blobs)
    _fix_image_views(gltf)
    stats["primitives_after"] = sum(len(m.get("primitives", [])) for m in gltf.get("meshes", []))
    stats["nodes_after"] = len(gltf.get("nodes", []))
    stats["meshes_batched"] = len(stats["meshes_batched"])
    return gltf, binary, stats


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    import validate_bundle as vb

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("glb")
    ap.add_argument("--out")
    ap.add_argument("--behavior", help="behavior.json để giữ tên node được nhắc đến")
    args = ap.parse_args(argv)
    gltf, binary, _ = vb.read_glb(args.glb)
    reserved: set[str] = set()
    if args.behavior:
        with open(args.behavior, encoding="utf-8") as fh:
            reserved = set(re.findall(r"DECOR__[A-Za-z0-9_-]+", fh.read()))
    gltf, binary, stats = batch_node_primitives(gltf, binary, reserved)
    vb.write_glb(args.out or args.glb, gltf, binary)
    print(json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
