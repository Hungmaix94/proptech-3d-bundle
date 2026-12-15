import json
import math
import os
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import generate_bundle  # noqa: E402
import validate_bundle as vb  # noqa: E402
from test_buildings_layout import _write_intake  # noqa: E402
from test_gate_return_ux_r2 import (  # noqa: E402
    _generate,
    _nodes_by_name,
    _patch_site_plan,
    _prim_alpha_modes,
)


def _read_glb(path: str) -> tuple[dict, bytes]:
    gltf, binary, _ = vb.read_glb(path)
    return gltf, bytes(binary)


def _read_accessor_vec(gltf: dict, binary: bytes, acc_idx: int, comps: int) -> list[tuple]:
    acc = gltf["accessors"][acc_idx]
    bv = gltf["bufferViews"][acc["bufferView"]]
    off = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    fmt = "<" + "f" * comps
    stride = bv.get("byteStride") or (4 * comps)
    return [struct.unpack_from(fmt, binary, off + i * stride) for i in range(acc["count"])]


def _read_indices(gltf: dict, binary: bytes, acc_idx: int) -> list[int]:
    acc = gltf["accessors"][acc_idx]
    bv = gltf["bufferViews"][acc["bufferView"]]
    off = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    ct = acc["componentType"]
    fmt, sz = ("<I", 4) if ct == 5125 else ("<H", 2)
    return [struct.unpack_from(fmt, binary, off + i * sz)[0] for i in range(acc["count"])]


def _upward_tri_count(gltf: dict, binary: bytes, prim: dict, min_y: float = -1e9) -> int:
    pos = _read_accessor_vec(gltf, binary, prim["attributes"]["POSITION"], 3)
    nrm = _read_accessor_vec(gltf, binary, prim["attributes"]["NORMAL"], 3)
    idxs = _read_indices(gltf, binary, prim["indices"])
    count = 0
    for i in range(0, len(idxs), 3):
        a, b, c = idxs[i], idxs[i + 1], idxs[i + 2]
        ny = (nrm[a][1] + nrm[b][1] + nrm[c][1]) / 3.0
        my = (pos[a][1] + pos[b][1] + pos[c][1]) / 3.0
        if ny > 0.8 and my >= min_y:
            count += 1
    return count


def _prim_image_size(gltf: dict, binary: bytes, prim: dict) -> tuple[int, int] | None:
    mat = gltf["materials"][prim["material"]]
    tex_ref = (mat.get("pbrMetallicRoughness") or {}).get("baseColorTexture")
    if not tex_ref:
        return None
    img = gltf["images"][gltf["textures"][tex_ref["index"]]["source"]]
    bv = gltf["bufferViews"][img["bufferView"]]
    blob = binary[bv.get("byteOffset", 0):bv.get("byteOffset", 0) + bv["byteLength"]]
    decoded = vb.png_decode_rgb(blob) if img.get("mimeType") == "image/png" else vb.jpeg_decode_rgb(blob)
    if decoded:
        return decoded[0], decoded[1]
    return None


def _write_distinct_floorplans(intake: str) -> tuple[str, str]:
    media = os.path.join(intake, "media")
    os.makedirs(media, exist_ok=True)
    typ_path = os.path.join(media, "floor_typical.png")
    f2_path = os.path.join(media, "floor_f2.png")
    with open(typ_path, "wb") as fh:
        fh.write(generate_bundle.make_clean_png(256, 256, "ground"))
    with open(f2_path, "wb") as fh:
        fh.write(generate_bundle.make_clean_png(320, 320, "amenity"))
    return "media/floor_typical.png", "media/floor_f2.png"


class TestV231FloorCutAndFacadeFidelity(unittest.TestCase):
    def test_floor_cut_exterior_never_occludes_slab_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            out = os.path.join(tmp, "out")
            _generate(intake, out)
            gltf, binary = _read_glb(os.path.join(out, "project.glb"))
            floor_node = _nodes_by_name(gltf)["FLOOR__HH3-A__F02"]
            prims = gltf["meshes"][floor_node["mesh"]]["primitives"]
            ext_prim = prims[0]
            slab_prim = prims[1]
            slab_acc = gltf["accessors"][slab_prim["attributes"]["POSITION"]]
            slab_top_y = slab_acc["max"][1]
            occluding_tris = _upward_tri_count(gltf, binary, ext_prim, min_y=slab_top_y - 0.05)
            self.assertEqual(
                occluding_tris,
                0,
                f"Exterior floor mesh must not place solid top cap over floorplan slab (found {occluding_tris} upward tris)",
            )
            self.assertGreater(_upward_tri_count(gltf, binary, slab_prim, min_y=slab_top_y - 0.05), 0)

    def test_floor_cut_uses_real_floor_plan_images_and_planar_uv(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            typ_rel, f2_rel = _write_distinct_floorplans(intake)
            _patch_site_plan(
                intake,
                floor_plan_image=typ_rel,
                floor_plan_by_floor={"F02": f2_rel},
                floor_plan_uv={"origin_xz_m": [0.0, 0.0], "half_extent_m": 30.0, "rotate_deg": 45.0},
            )
            out = os.path.join(tmp, "out")
            _generate(intake, out)
            gltf, binary = _read_glb(os.path.join(out, "project.glb"))
            nodes = _nodes_by_name(gltf)
            f02_prims = gltf["meshes"][nodes["FLOOR__HH3-A__F02"]["mesh"]]["primitives"]
            f03_prims = gltf["meshes"][nodes["FLOOR__HH3-A__F03"]["mesh"]]["primitives"]
            f02_slab = next(p for p in f02_prims if _upward_tri_count(gltf, binary, p, min_y=2.0) > 0)
            f03_slab = next(p for p in f03_prims if _upward_tri_count(gltf, binary, p, min_y=2.0) > 0)
            self.assertNotEqual(f02_slab["material"], f03_slab["material"])
            self.assertEqual(_prim_image_size(gltf, binary, f02_slab), (320, 320))
            self.assertEqual(_prim_image_size(gltf, binary, f03_slab), (256, 256))
            uvs = _read_accessor_vec(gltf, binary, f02_slab["attributes"]["TEXCOORD_0"], 2)
            self.assertTrue(all(0.0 <= u <= 1.0 and 0.0 <= v <= 1.0 for u, v in uvs))
            self.assertLess(max(u for u, _ in uvs) - min(u for u, _ in uvs), 0.75)

    def test_floor_cut_preserves_highrise_ribbon_ledge_and_single_floor_uv(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            _patch_site_plan(
                intake,
                highrise_facade={"ribbon_every_floors": 2, "balcony_glass": True, "piers": 4, "crown_floors": 1},
            )
            out = os.path.join(tmp, "out")
            _generate(intake, out)
            gltf, binary = _read_glb(os.path.join(out, "project.glb"))
            nodes = _nodes_by_name(gltf)
            f02 = nodes["FLOOR__HH3-A__F02"]
            f03 = nodes["FLOOR__HH3-A__F03"]
            f04 = nodes["FLOOR__HH3-A__F04"]
            self.assertNotEqual(f02["mesh"], f03["mesh"])
            self.assertEqual(f02["mesh"], f04["mesh"])
            ext_prim = gltf["meshes"][f02["mesh"]]["primitives"][0]
            uvs = _read_accessor_vec(gltf, binary, ext_prim["attributes"]["TEXCOORD_0"], 2)
            v_span = max(v for _, v in uvs) - min(v for _, v in uvs)
            self.assertLessEqual(v_span, 0.55, f"Single floor V span should be <= 0.5 floor tile, got {v_span:.3f}")

    def test_highrise_facade_u_repeats_matches_real_bay_width_no_triple_multiply(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            _patch_site_plan(
                intake,
                highrise_facade={"ribbon_every_floors": 2, "balcony_glass": True, "piers": 4, "crown_floors": 1, "bay_w_m": 4.0, "tile_bays": 4, "tile_floors": 4},
            )
            out = os.path.join(tmp, "out")
            _generate(intake, out)
            gltf, binary = _read_glb(os.path.join(out, "project.glb"))
            shell = _nodes_by_name(gltf)["BLDG__HH3-A__SHELL"]
            wall_prim = gltf["meshes"][shell["mesh"]]["primitives"][0]
            uvs = _read_accessor_vec(gltf, binary, wall_prim["attributes"]["TEXCOORD_0"], 2)
            max_u = max(u for u, _ in uvs)
            fp = [[-10.0, -8.0], [10.0, -8.0], [10.0, 8.0], [-10.0, 8.0]]
            perim = sum(math.hypot(fp[(i + 1) % 4][0] - p[0], fp[(i + 1) % 4][1] - p[1]) for i, p in enumerate(fp))
            eff_bay_w = perim / max(1e-6, max_u * 4.0)
            self.assertGreaterEqual(eff_bay_w, 2.8, f"Facade bays compressed to {eff_bay_w:.2f}m (max_u={max_u:.2f})")
            self.assertLessEqual(eff_bay_w, 5.5, f"Facade bays too wide {eff_bay_w:.2f}m (max_u={max_u:.2f})")

    def test_balcony_glass_has_no_interior_horizontal_caps(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            _patch_site_plan(
                intake,
                highrise_facade={"ribbon_every_floors": 2, "balcony_glass": True, "piers": 4, "crown_floors": 1},
            )
            out = os.path.join(tmp, "out")
            _generate(intake, out)
            gltf, binary = _read_glb(os.path.join(out, "project.glb"))
            shell = _nodes_by_name(gltf)["BLDG__HH3-A__SHELL"]
            blend_prims = [
                p for p in gltf["meshes"][shell["mesh"]]["primitives"]
                if gltf["materials"][p["material"]].get("alphaMode") == "BLEND"
            ]
            self.assertTrue(blend_prims)
            upward = sum(_upward_tri_count(gltf, binary, p) for p in blend_prims)
            self.assertEqual(upward, 0, f"Balcony glass should be vertical railings only, found {upward} horizontal cap tris")

    def test_podium_blocks_ghost_glass_style_renders_frosted_translucent_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            _patch_site_plan(
                intake,
                podium_blocks_m=[
                    {"key": "P1", "label": "Toa IP1", "center_m": [60.0, 10.0], "size_m": [30.0, 34.0, 95.7], "yaw_deg": -8.0, "style": "ghost_glass"},
                ],
            )
            out = os.path.join(tmp, "out")
            _generate(intake, out)
            gltf, _ = _read_glb(os.path.join(out, "project.glb"))
            pod = _nodes_by_name(gltf)["DECOR__podium_base"]
            self.assertEqual(_prim_alpha_modes(gltf, pod), ["BLEND"])


if __name__ == "__main__":
    unittest.main()
