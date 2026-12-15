#!/usr/bin/env python3
"""blender_postprocess.py: đưa GLB do Blender xuất về đúng hợp đồng gói (tên node, extras, ảnh gốc, không extension, TANGENT đúng chỗ), rồi gộp lệnh vẽ, áp AO đỉnh, kiểm định và cập nhật build-report.json."""
from __future__ import annotations

import copy
import json
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import batch_draws
import material_recipes
import validate_bundle as vb
import vertex_ao

BLENDER_SUFFIX_RE = re.compile(r"\.\d{3}$")
TEXTURE_SLOTS = ("baseColorTexture", "metallicRoughnessTexture")
MATERIAL_TEXTURE_SLOTS = ("normalTexture", "occlusionTexture", "emissiveTexture")
COLOR0_FORBIDDEN_PREFIXES = ("FLOOR__", "UNIT__")
FLOAT = 5126
ARRAY_BUFFER = 34962


def _strip_suffix(name: str) -> str:
    return BLENDER_SUFFIX_RE.sub("", name)


def _node_source_index(name: str, by_name: dict[str, int]) -> int | None:
    if name in by_name:
        return by_name[name]
    stripped = _strip_suffix(name)
    if stripped in by_name:
        return by_name[stripped]
    return None


def _restore_node_names_and_extras(gltf: dict, src_gltf: dict) -> int:
    src_nodes = src_gltf.get("nodes", [])
    by_name = {n["name"]: i for i, n in enumerate(src_nodes) if n.get("name")}
    renamed = 0
    mapping: dict[int, int] = {}
    for i, node in enumerate(gltf.get("nodes", [])):
        name = node.get("name", "")
        si = _node_source_index(name, by_name)
        if si is None:
            node.pop("extensions", None)
            continue
        mapping[i] = si
        src = src_nodes[si]
        if name != src["name"] or node.get("extras") != src.get("extras"):
            renamed += 1
        node["name"] = src["name"]
        if "extras" in src:
            node["extras"] = copy.deepcopy(src["extras"])
        else:
            node.pop("extras", None)
        node.pop("extensions", None)
    _reorder_nodes_like_source(gltf, src_gltf, mapping)
    return renamed


def _reorder_nodes_like_source(gltf: dict, src_gltf: dict, mapping: dict[int, int]) -> None:
    nodes = gltf.get("nodes", [])
    src_nodes = src_gltf.get("nodes", [])
    if len(nodes) != len(src_nodes) or len(mapping) != len(nodes) or len(set(mapping.values())) != len(nodes):
        return
    new_nodes: list[dict | None] = [None] * len(nodes)
    for old_idx, node in enumerate(nodes):
        moved = dict(node)
        if "children" in moved:
            moved["children"] = [mapping[c] for c in moved["children"]]
        new_nodes[mapping[old_idx]] = moved
    gltf["nodes"] = new_nodes
    for scene in gltf.get("scenes", []):
        scene["nodes"] = [mapping[n] for n in scene.get("nodes", [])]
    src_roots = {i: k for k, i in enumerate((src_gltf.get("scenes") or [{}])[src_gltf.get("scene", 0)].get("nodes", []))}
    for scene in gltf.get("scenes", []):
        scene["nodes"] = sorted(scene["nodes"], key=lambda n: src_roots.get(n, len(src_roots)))


def _view_blob(gltf: dict, binary: bytes, view_index: int) -> bytes:
    bv = gltf["bufferViews"][view_index]
    off = bv.get("byteOffset", 0)
    return binary[off: off + bv["byteLength"]]


def _restore_images_and_materials(gltf: dict, binary: bytearray, src_gltf: dict, src_binary: bytes) -> int:
    existing_blobs = {_view_blob(gltf, bytes(binary), img["bufferView"]) for img in gltf.get("images", []) if "bufferView" in img}
    restored = 0
    new_images: list[dict] = []
    for src_img in src_gltf.get("images", []):
        img = {k: v for k, v in src_img.items() if k != "bufferView"}
        if "bufferView" in src_img:
            blob = _view_blob(src_gltf, src_binary, src_img["bufferView"])
            if blob not in existing_blobs:
                restored += 1
            while len(binary) % 4:
                binary.append(0)
            gltf.setdefault("bufferViews", []).append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(blob)})
            binary.extend(blob)
            img["bufferView"] = len(gltf["bufferViews"]) - 1
        new_images.append(img)
    gltf["images"] = new_images
    gltf["textures"] = copy.deepcopy(src_gltf.get("textures", []))
    gltf["samplers"] = copy.deepcopy(src_gltf.get("samplers", []))
    src_materials = {m.get("name"): m for m in src_gltf.get("materials", []) if m.get("name")}
    for i, mat in enumerate(gltf.get("materials", [])):
        src = src_materials.get(mat.get("name")) or src_materials.get(_strip_suffix(mat.get("name", "")))
        if src is not None:
            gltf["materials"][i] = copy.deepcopy(src)
            continue
        mat.pop("extensions", None)
        pbr = mat.get("pbrMetallicRoughness", {})
        for slot in TEXTURE_SLOTS:
            pbr.pop(slot, None)
        for slot in MATERIAL_TEXTURE_SLOTS:
            mat.pop(slot, None)
    for key in ("images", "textures", "samplers"):
        if not gltf.get(key):
            gltf.pop(key, None)
    return restored


def _strip_extensions(gltf: dict) -> None:
    gltf.pop("extensionsUsed", None)
    gltf.pop("extensionsRequired", None)
    gltf.pop("extensions", None)
    for key in ("materials", "nodes", "meshes", "textures", "images", "samplers", "scenes", "accessors", "bufferViews"):
        for item in gltf.get(key, []):
            item.pop("extensions", None)
    for mesh in gltf.get("meshes", []):
        for prim in mesh.get("primitives", []):
            prim.pop("extensions", None)
    for mat in gltf.get("materials", []):
        for slot in MATERIAL_TEXTURE_SLOTS:
            if isinstance(mat.get(slot), dict):
                mat[slot].pop("extensions", None)
        pbr = mat.get("pbrMetallicRoughness", {})
        for slot in TEXTURE_SLOTS:
            if isinstance(pbr.get(slot), dict):
                pbr[slot].pop("extensions", None)


def _append_accessor(gltf: dict, binary: bytearray, blob: bytes, count: int, kind: str) -> int:
    while len(binary) % 4:
        binary.append(0)
    gltf.setdefault("bufferViews", []).append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(blob), "target": ARRAY_BUFFER})
    binary.extend(blob)
    gltf.setdefault("accessors", []).append({"bufferView": len(gltf["bufferViews"]) - 1, "componentType": FLOAT, "count": count, "type": kind})
    return len(gltf["accessors"]) - 1


def _reconcile_tangents_and_color0(gltf: dict, binary: bytearray) -> dict:
    materials = gltf.get("materials", [])
    stats = {"tangents_added": 0, "tangents_removed": 0, "color0_removed": 0}
    color0_forbidden_meshes = {n["mesh"] for n in gltf.get("nodes", []) if "mesh" in n and str(n.get("name", "")).startswith(COLOR0_FORBIDDEN_PREFIXES)}
    for mesh_index, mesh in enumerate(gltf.get("meshes", [])):
        for prim in mesh.get("primitives", []):
            attrs = prim.setdefault("attributes", {})
            mat = materials[prim["material"]] if isinstance(prim.get("material"), int) and prim["material"] < len(materials) else {}
            wants_tangent = "normalTexture" in mat
            if mesh_index in color0_forbidden_meshes and "COLOR_0" in attrs:
                attrs.pop("COLOR_0")
                stats["color0_removed"] += 1
            if not wants_tangent:
                if "TANGENT" in attrs:
                    attrs.pop("TANGENT")
                    stats["tangents_removed"] += 1
                continue
            if "TANGENT" in attrs or not {"POSITION", "NORMAL", "TEXCOORD_0"} <= set(attrs):
                continue
            pos = vertex_ao._read_vec(gltf, bytes(binary), attrs["POSITION"], 3)
            nrm = vertex_ao._read_vec(gltf, bytes(binary), attrs["NORMAL"], 3)
            uvs = vertex_ao._read_vec(gltf, bytes(binary), attrs["TEXCOORD_0"], 2)
            idx = vertex_ao._read_indices(gltf, bytes(binary), prim, len(pos))
            tangents = material_recipes.compute_tangents(pos, nrm, uvs, idx)
            blob = b"".join(struct.pack("<ffff", *t) for t in tangents)
            attrs["TANGENT"] = _append_accessor(gltf, binary, blob, len(tangents), "VEC4")
            stats["tangents_added"] += 1
    return stats


def restore_from_source(gltf: dict, binary: bytes, src_gltf: dict, src_binary: bytes) -> tuple[dict, bytes, dict]:
    gltf = copy.deepcopy(gltf)
    work = bytearray(binary)
    nodes_renamed = _restore_node_names_and_extras(gltf, src_gltf)
    images_restored = _restore_images_and_materials(gltf, work, src_gltf, src_binary)
    _strip_extensions(gltf)
    geometry_stats = _reconcile_tangents_and_color0(gltf, work)
    gltf["asset"] = {"version": "2.0", "generator": src_gltf.get("asset", {}).get("generator", "proptech-3d-bundle/blender_postprocess.py")}
    compact = batch_draws._compact(gltf, bytes(work), {})
    stats = {"nodes_renamed": nodes_renamed, "images_restored": images_restored}
    stats.update(geometry_stats)
    return gltf, compact, stats


def _reserved_decor_names(bundle_dir: str) -> set[str]:
    behavior_path = os.path.join(bundle_dir, "behavior.json")
    if not os.path.isfile(behavior_path):
        return set()
    with open(behavior_path, encoding="utf-8") as fh:
        return set(re.findall(r"DECOR__[A-Za-z0-9_-]+", fh.read()))


def _update_build_report(bundle_dir: str, fields: dict) -> dict:
    path = os.path.join(bundle_dir, "build-report.json")
    report: dict = {}
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            report = json.load(fh)
    report.update(fields)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return report


def postprocess_bundle(bundle_dir: str, source_glb: str | None, ao_strength: float, blender_version: str | None) -> dict:
    bundle_dir = os.path.abspath(bundle_dir)
    project_path = os.path.join(bundle_dir, "project.glb")
    gltf, binary, _ = vb.read_glb(project_path)
    if source_glb and os.path.abspath(source_glb) != project_path:
        src_gltf, src_binary, _ = vb.read_glb(source_glb)
    else:
        src_gltf, src_binary = copy.deepcopy(gltf), binary
    gltf, binary, restore_stats = restore_from_source(gltf, binary, src_gltf, src_binary)
    gltf, binary, batch_stats = batch_draws.batch_node_primitives(gltf, binary, _reserved_decor_names(bundle_dir))
    gltf, binary, ao_stats = vertex_ao.apply_vertex_ao(gltf, binary, strength=float(ao_strength))
    vb.write_glb(project_path, gltf, binary)
    vb._refresh_assets(bundle_dir)
    rep = vb.validate_bundle(os.path.join(bundle_dir, "behavior.json"))
    validation = {"ok": not rep.errors and not rep.warnings, "errors": rep.errors, "warnings": rep.warnings, "measurements": rep.measurements}
    report = _update_build_report(bundle_dir, {
        "blender_version": blender_version,
        "batch_draws": batch_stats,
        "restore": restore_stats,
        "vertex_ao": {k: v for k, v in ao_stats.items() if k != "tinted_nodes"},
        "measurements": rep.measurements,
        "validation_ok": validation["ok"],
    })
    validation_path = os.path.join(bundle_dir, "validation-report.json")
    with open(validation_path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(validation, fh, ensure_ascii=False, indent=2)
    os.replace(validation_path + ".tmp", validation_path)
    return {"validation": validation, "batch_draws": batch_stats, "restore": restore_stats, "vertex_ao": ao_stats, "build_report": report}


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("bundle")
    ap.add_argument("--source-glb")
    ap.add_argument("--ao-strength", type=float, default=0.8)
    ap.add_argument("--blender-version")
    args = ap.parse_args(argv)
    res = postprocess_bundle(args.bundle, args.source_glb, args.ao_strength, args.blender_version)
    print(json.dumps({"validation": {"errors": len(res["validation"]["errors"]), "warnings": len(res["validation"]["warnings"]),
                      "measurements": res["validation"]["measurements"].get("total")}, "batch_draws": res["batch_draws"], "restore": res["restore"]},
                     ensure_ascii=False))
    return 0 if not res["validation"]["errors"] else 1


if __name__ == "__main__":
    sys.exit(main())
