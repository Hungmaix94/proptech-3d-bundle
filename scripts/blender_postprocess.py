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
RELIEF_TARGET_PREFIXES = ("BLDG__", "ZONE__")
RELIEF_TARGET_SUFFIXES = ("__SHELL", "__MASS")
BLENDER_SUPPORTED_VERSION_PREFIX = "5.3."
FLOAT = 5126
ARRAY_BUFFER = 34962
COMPONENT_BYTES = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
TYPE_COMPONENTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}


def is_relief_target(name: str) -> bool:
    return name.startswith(RELIEF_TARGET_PREFIXES) and name.endswith(RELIEF_TARGET_SUFFIXES)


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


def _copy_accessor(gltf: dict, binary: bytearray, src_gltf: dict, src_binary: bytes, acc_idx: int) -> int:
    acc = src_gltf["accessors"][acc_idx]
    new_acc = {k: v for k, v in acc.items() if k not in ("bufferView", "byteOffset")}
    if "bufferView" in acc:
        bv = src_gltf["bufferViews"][acc["bufferView"]]
        elem = TYPE_COMPONENTS[acc["type"]] * COMPONENT_BYTES[acc["componentType"]]
        stride = bv.get("byteStride", elem)
        base = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
        if stride == elem:
            blob = bytes(src_binary[base: base + elem * acc["count"]])
        else:
            blob = b"".join(src_binary[base + stride * i: base + stride * i + elem] for i in range(acc["count"]))
        while len(binary) % 4:
            binary.append(0)
        view = {"buffer": 0, "byteOffset": len(binary), "byteLength": len(blob)}
        if "target" in bv:
            view["target"] = bv["target"]
        binary.extend(blob)
        gltf.setdefault("bufferViews", []).append(view)
        new_acc["bufferView"] = len(gltf["bufferViews"]) - 1
    gltf.setdefault("accessors", []).append(new_acc)
    return len(gltf["accessors"]) - 1


def _material_index_like_source(gltf: dict, src_gltf: dict, src_index: int, by_name: dict[str, int]) -> int:
    src_mat = src_gltf["materials"][src_index]
    name = src_mat.get("name")
    if name in by_name:
        return by_name[name]
    gltf.setdefault("materials", []).append(copy.deepcopy(src_mat))
    idx = len(gltf["materials"]) - 1
    if name:
        by_name[name] = idx
    return idx


def _restore_meshes_from_source(gltf: dict, binary: bytearray, src_gltf: dict, src_binary: bytes) -> list[str]:
    src_nodes = src_gltf.get("nodes", [])
    src_by_name = {n["name"]: n for n in src_nodes if n.get("name") and "mesh" in n}
    mat_by_name = {m["name"]: i for i, m in enumerate(gltf.get("materials", [])) if m.get("name")}
    restored: list[str] = []
    reuse: dict[int, int] = {}
    for node in gltf.get("nodes", []):
        name = str(node.get("name", ""))
        if "mesh" not in node or is_relief_target(name) or name not in src_by_name:
            continue
        src_mi = src_by_name[name]["mesh"]
        if src_mi in reuse:
            node["mesh"] = reuse[src_mi]
            restored.append(name)
            continue
        src_mesh = src_gltf["meshes"][src_mi]
        prims = []
        for sp in src_mesh.get("primitives", []):
            prim = {"attributes": {k: _copy_accessor(gltf, binary, src_gltf, src_binary, v) for k, v in sp.get("attributes", {}).items()}}
            if "indices" in sp:
                prim["indices"] = _copy_accessor(gltf, binary, src_gltf, src_binary, sp["indices"])
            if "mode" in sp:
                prim["mode"] = sp["mode"]
            if "material" in sp:
                prim["material"] = _material_index_like_source(gltf, src_gltf, sp["material"], mat_by_name)
            prims.append(prim)
        mesh = {"primitives": prims}
        if "name" in src_mesh:
            mesh["name"] = src_mesh["name"]
        gltf.setdefault("meshes", []).append(mesh)
        node["mesh"] = len(gltf["meshes"]) - 1
        reuse[src_mi] = node["mesh"]
        restored.append(name)
    _prune_unused_meshes(gltf)
    return restored


def _prune_unused_meshes(gltf: dict) -> None:
    used = sorted({n["mesh"] for n in gltf.get("nodes", []) if "mesh" in n})
    remap = {old: new for new, old in enumerate(used)}
    gltf["meshes"] = [gltf["meshes"][old] for old in used]
    for node in gltf.get("nodes", []):
        if "mesh" in node:
            node["mesh"] = remap[node["mesh"]]


def _drop_color0(gltf: dict, names: set[str]) -> None:
    for node in gltf.get("nodes", []):
        name = str(node.get("name", ""))
        if "mesh" not in node or name not in names or not vertex_ao._wants_ao(name):
            continue
        for prim in gltf["meshes"][node["mesh"]].get("primitives", []):
            prim.get("attributes", {}).pop("COLOR_0", None)


def _blender_version_warnings(blender_version: str | None) -> list[str]:
    if not blender_version or str(blender_version).startswith(BLENDER_SUPPORTED_VERSION_PREFIX):
        return []
    return ["blender_version %s khác %sx (D-7): phù điêu/xuất GLB có thể lệch so với bản chuẩn Blender 5.3.1" % (blender_version, BLENDER_SUPPORTED_VERSION_PREFIX)]


ATTRIBUTE_ORDER = ("POSITION", "NORMAL", "TANGENT", "TEXCOORD_0", "TEXCOORD_1", "COLOR_0")
ACCESSOR_KEY_ORDER = ("bufferView", "byteOffset", "componentType", "normalized", "count", "type", "min", "max")
BUFFER_VIEW_KEY_ORDER = ("byteStride", "target", "name")


def _ordered(src: dict, first_keys: tuple[str, ...]) -> dict:
    out = {k: src[k] for k in first_keys if k in src}
    for k in sorted(src):
        if k not in out:
            out[k] = src[k]
    return out


def canonical_layout(gltf: dict, binary: bytes) -> tuple[dict, bytes]:
    gltf = copy.deepcopy(gltf)
    out = bytearray()
    view_map: dict[int, int] = {}
    new_views: list[dict] = []
    acc_map: dict[int, int] = {}
    new_acc: list[dict] = []

    def take_view(idx: int) -> int:
        if idx in view_map:
            return view_map[idx]
        bv = gltf["bufferViews"][idx]
        off = bv.get("byteOffset", 0)
        blob = binary[off: off + bv["byteLength"]]
        while len(out) % 4:
            out.append(0)
        nv = {"buffer": 0, "byteOffset": len(out), "byteLength": len(blob)}
        nv.update(_ordered({k: v for k, v in bv.items() if k not in nv}, BUFFER_VIEW_KEY_ORDER))
        out.extend(blob)
        view_map[idx] = len(new_views)
        new_views.append(nv)
        return view_map[idx]

    def take_acc(idx: int) -> int:
        if idx in acc_map:
            return acc_map[idx]
        acc = _ordered(gltf["accessors"][idx], ACCESSOR_KEY_ORDER)
        if "bufferView" in acc:
            acc["bufferView"] = take_view(acc["bufferView"])
        acc_map[idx] = len(new_acc)
        new_acc.append(acc)
        return acc_map[idx]

    mesh_map: dict[int, int] = {}
    new_meshes: list[dict] = []
    for node in gltf.get("nodes", []):
        if "mesh" not in node:
            continue
        mi = node["mesh"]
        if mi not in mesh_map:
            mesh = gltf["meshes"][mi]
            prims = []
            for prim in mesh.get("primitives", []):
                attrs = prim.get("attributes", {})
                ordered_attrs = {k: take_acc(attrs[k]) for k in ATTRIBUTE_ORDER if k in attrs}
                for k in sorted(attrs):
                    if k not in ordered_attrs:
                        ordered_attrs[k] = take_acc(attrs[k])
                new_prim = {"attributes": ordered_attrs}
                if "indices" in prim:
                    new_prim["indices"] = take_acc(prim["indices"])
                for k in ("mode", "material"):
                    if k in prim:
                        new_prim[k] = prim[k]
                for k in sorted(prim):
                    if k not in new_prim:
                        new_prim[k] = prim[k]
                prims.append(new_prim)
            new_mesh = {"primitives": prims}
            if "name" in mesh:
                new_mesh["name"] = mesh["name"]
            mesh_map[mi] = len(new_meshes)
            new_meshes.append(new_mesh)
        node["mesh"] = mesh_map[mi]
    for img in gltf.get("images", []):
        if "bufferView" in img:
            img["bufferView"] = take_view(img["bufferView"])
    gltf["meshes"] = new_meshes
    gltf["accessors"] = new_acc
    gltf["bufferViews"] = new_views
    gltf["buffers"] = [{"byteLength": len(out)}]
    return gltf, bytes(out)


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
    restored_nodes = _restore_meshes_from_source(gltf, work, src_gltf, src_binary)
    _strip_extensions(gltf)
    geometry_stats = _reconcile_tangents_and_color0(gltf, work)
    gltf["asset"] = {"version": "2.0", "generator": src_gltf.get("asset", {}).get("generator", "proptech-3d-bundle/blender_postprocess.py")}
    compact = batch_draws._compact(gltf, bytes(work), {})
    stats = {"nodes_renamed": nodes_renamed, "images_restored": images_restored, "meshes_restored": len(restored_nodes), "restored_nodes": restored_nodes}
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
    restored_nodes = set(restore_stats.pop("restored_nodes"))
    gltf, binary, batch_stats = batch_draws.batch_node_primitives(gltf, binary, _reserved_decor_names(bundle_dir))
    ao_targets = {str(n.get("name", "")) for n in gltf.get("nodes", []) if "mesh" in n and str(n.get("name", "")) not in restored_nodes}
    _drop_color0(gltf, ao_targets)
    gltf, binary, ao_stats = vertex_ao.apply_vertex_ao(gltf, binary, strength=float(ao_strength), target_names=ao_targets)
    warnings = _blender_version_warnings(blender_version)
    gltf, binary = canonical_layout(gltf, binary)
    vb.write_glb(project_path, gltf, binary)
    vb._refresh_assets(bundle_dir)
    rep = vb.validate_bundle(os.path.join(bundle_dir, "behavior.json"))
    validation = {"ok": not rep.errors and not rep.warnings, "errors": rep.errors, "warnings": rep.warnings, "measurements": rep.measurements}
    report = _update_build_report(bundle_dir, {
        "blender_version": blender_version,
        "warnings": warnings,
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
    return {"validation": validation, "warnings": warnings, "batch_draws": batch_stats, "restore": restore_stats, "vertex_ao": ao_stats, "build_report": report}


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
                      "measurements": res["validation"]["measurements"].get("total")}, "warnings": res["warnings"],
                      "batch_draws": res["batch_draws"], "restore": res["restore"]}, ensure_ascii=False))
    return 0 if not res["validation"]["errors"] else 1


if __name__ == "__main__":
    sys.exit(main())
