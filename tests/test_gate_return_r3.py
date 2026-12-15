import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.join(HERE, "..", "scripts")
sys.path.insert(0, SCRIPTS_DIR)

import blender_build_bundle  # noqa: E402
import blender_postprocess  # noqa: E402
import material_recipes  # noqa: E402
import validate_bundle as vb  # noqa: E402
from test_buildings_layout import _write_intake  # noqa: E402
from test_gate_return_ux_r2 import GROUND_UV, _generate, _node_bbox, _nodes_by_name, _patch_site_plan, _prim_alpha_modes, _read_glb_json, _write_ground_png  # noqa: E402


def _floor_mesh_stats(gltf: dict) -> tuple[int, int, int]:
    floors = [n for n in gltf.get("nodes", []) if str(n.get("name", "")).startswith("FLOOR__") and "mesh" in n]
    return len(floors), len({n["mesh"] for n in floors}), len(gltf.get("meshes", []))


def _write_rgba_ground_png(intake: str, width: int = 96, height: int = 80, border: int = 12) -> str:
    media = os.path.join(intake, "media")
    os.makedirs(media, exist_ok=True)
    pixels = bytearray()
    for y in range(height):
        for x in range(width):
            inside = border <= x < width - border and border <= y < height - border
            pixels += bytes((118, 142, 92, 255)) if inside else bytes((128, 128, 128, 0))
    png_path = os.path.join(media, "ground_plan_clean.png")
    with open(png_path, "wb") as fh:
        fh.write(material_recipes.encode_png(width, height, bytes(pixels), 4))
    return "media/ground_plan_clean.png"


def _ground_image_decoded(glb_path: str):
    gltf, binary, _ = vb.read_glb(glb_path)
    node = _nodes_by_name(gltf)["DECOR__ground"]
    prim = gltf["meshes"][node["mesh"]]["primitives"][0]
    mat = gltf["materials"][prim["material"]]
    tex = gltf["textures"][mat["pbrMetallicRoughness"]["baseColorTexture"]["index"]]
    image = gltf["images"][tex["source"]]
    view = gltf["bufferViews"][image["bufferView"]]
    blob = bytes(binary[view.get("byteOffset", 0):view.get("byteOffset", 0) + view["byteLength"]])
    return vb.png_decode_rgb(blob)


class TestP12SharedFloorMeshesSurvivePostprocess(unittest.TestCase):
    def test_postprocess_without_blender_keeps_floor_nodes_sharing_one_mesh(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            out = os.path.join(tmp, "out")
            floors, shared, meshes = _floor_mesh_stats(_generate(intake, out))
            self.assertGreaterEqual(floors, 2)
            self.assertEqual(shared, 1)
            blender_postprocess.postprocess_bundle(out, source_glb=None, ao_strength=0.8, blender_version="5.3.1")
            floors_after, shared_after, meshes_after = _floor_mesh_stats(_read_glb_json(os.path.join(out, "project.glb")))
            self.assertEqual(floors_after, floors)
            self.assertEqual(shared_after, 1)
            self.assertLessEqual(meshes_after, meshes)

    @unittest.skipUnless(blender_build_bundle.resolve_blender_bin(), "cần Blender thật")
    def test_real_blender_build_keeps_floor_mesh_count_of_pre_blender_glb(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            out = os.path.join(tmp, "out")
            _generate(intake, out)
            pre_copy = os.path.join(tmp, blender_build_bundle.PRE_BLENDER_GLB)
            shutil.copyfile(os.path.join(out, "project.glb"), pre_copy)
            floors_pre, shared_pre, _ = _floor_mesh_stats(_read_glb_json(pre_copy))
            self.assertGreaterEqual(floors_pre, 2)
            run = subprocess.run(
                [sys.executable, os.path.join(SCRIPTS_DIR, "blender_build_bundle.py"), "--bundle", out, "--relief-m", "0", "--ao-strength", "0"],
                capture_output=True, text=True, timeout=900,
            )
            self.assertEqual(run.returncode, 0, run.stdout[-2000:] + run.stderr[-2000:])
            floors_post, shared_post, _ = _floor_mesh_stats(_read_glb_json(os.path.join(out, "project.glb")))
            self.assertEqual(floors_post, floors_pre)
            self.assertEqual(shared_post, shared_pre)


class TestF2bGroundPlateHugsSiteDrawing(unittest.TestCase):
    def test_transparent_ground_png_cuts_plate_with_alpha_mask_inside_ground_corners(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            ground_rel = _write_rgba_ground_png(intake)
            _patch_site_plan(intake, ground_plan_image=ground_rel, ground_uv_corners_m=GROUND_UV)
            out = os.path.join(tmp, "out")
            gltf = _generate(intake, out)
            ground = _nodes_by_name(gltf)["DECOR__ground"]
            self.assertEqual(_prim_alpha_modes(gltf, ground), ["MASK"])
            g_min, g_max = _node_bbox(gltf, ground)
            self.assertGreaterEqual(g_min[0], GROUND_UV[0][0] - 0.5)
            self.assertLessEqual(g_max[0], GROUND_UV[1][0] + 0.5)
            self.assertGreaterEqual(g_min[2], GROUND_UV[0][1] - 0.5)
            self.assertLessEqual(g_max[2], GROUND_UV[2][1] + 0.5)
            decoded = _ground_image_decoded(os.path.join(out, "project.glb"))
            self.assertIsNotNone(decoded)
            _, _, channels, data = decoded
            self.assertEqual(channels, 4)
            self.assertTrue(any(data[i] == 0 for i in range(3, len(data), 4)))

    def test_opaque_ground_png_keeps_opaque_plate(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            ground_rel = _write_ground_png(intake)
            _patch_site_plan(intake, ground_plan_image=ground_rel, ground_uv_corners_m=GROUND_UV)
            gltf = _generate(intake, os.path.join(tmp, "out"))
            ground = _nodes_by_name(gltf)["DECOR__ground"]
            self.assertEqual(_prim_alpha_modes(gltf, ground), ["OPAQUE"])


if __name__ == "__main__":
    unittest.main()
