import copy
import hashlib
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest

SKILL_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPTS_DIR = os.path.join(SKILL_DIR, "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import batch_draws
import generate_bundle
import material_recipes
import validate_bundle as vb


def _box(cx, cy, cz, s=2.0):
    return [(cx, cy, cz, s, s, s)]


def _prims_of(gltf: dict, name: str) -> list[dict]:
    node = next(n for n in gltf["nodes"] if n.get("name") == name)
    return gltf["meshes"][node["mesh"]]["primitives"]


def _names(gltf: dict) -> list[str]:
    return [n.get("name") for n in gltf["nodes"]]


def _glb_bytes(gltf: dict, binary: bytes) -> bytes:
    return hashlib.sha256(json.dumps(gltf, sort_keys=True).encode("utf-8") + binary).digest()


class _Fixture:
    def __init__(self) -> None:
        gb = generate_bundle.RichGlbBuilder()
        png = material_recipes.encode_png(4, 4, bytes([200, 180, 150] * 16), 3)
        self.t_base = gb.image(png, "image/png")
        self.m_tex = gb.material([1, 1, 1, 1], 0.0, 0.7, texture=self.t_base)
        gb.materials[self.m_tex]["name"] = "m_facade"
        self.m_red = gb.material([0.8, 0.1, 0.1, 1], 0.0, 0.9)
        gb.materials[self.m_red]["name"] = "m_red"
        self.m_blue = gb.material([0.1, 0.2, 0.8, 1], 0.2, 0.5)
        gb.materials[self.m_blue]["name"] = "m_blue"
        self.m_grey = gb.material([0.5, 0.5, 0.5, 1], 0.0, 0.8)
        gb.materials[self.m_grey]["name"] = "m_grey"
        self.m_glass = gb.material([0.3, 0.5, 0.7, 1], 0.0, 0.1)
        gb.materials[self.m_glass]["name"] = "m_balcony_glass"
        self.m_leaf = gb.material([1, 1, 1, 1], 0.0, 0.9, texture=self.t_base, double_sided=True, alpha_mask=True)
        gb.materials[self.m_leaf]["name"] = "m_crown"
        self.m_water = gb.material([0.2, 0.5, 0.8, 0.7], 0.0, 0.1)
        gb.materials[self.m_water]["name"] = "m_water"
        bx = gb.boxes_to_mesh_data
        gb.node_raw_multi_prim("DECOR__amenities", [
            (bx(_box(0, 1, 0)), self.m_red), (bx(_box(4, 1, 0)), self.m_blue), (bx(_box(8, 1, 0)), self.m_grey),
            (bx(_box(12, 1, 0)), self.m_glass), (bx(_box(16, 1, 0)), self.m_leaf), (bx(_box(20, 1, 0)), self.m_water),
        ], extras={"amenity_keys": ["pool", "gym"]})
        gb.node_raw_multi_prim("DECOR__ground", [(bx(_box(0, -1, 0, 40)), self.m_grey)])
        gb.node_raw_multi_prim("DECOR__life_static", [(bx(_box(-10, 1, 0)), self.m_red), (bx(_box(-14, 1, 0)), self.m_blue)])
        gb.node_raw_multi_prim("DECOR__rooftop_TA", [(bx(_box(0, 30, 0)), self.m_red), (bx(_box(2, 30, 0)), self.m_blue)])
        gb.node_raw_multi_prim("DECOR__trees", [(bx(_box(30, 1, 0)), self.m_grey), (bx(_box(30, 4, 0)), self.m_leaf)])
        gb.node_raw_multi_prim("DECOR__bench_a", [(bx(_box(-20, 1, 0)), self.m_red)])
        gb.node_raw_multi_prim("DECOR__bench_b", [(bx(_box(-24, 1, 0)), self.m_blue)])
        gb.node_raw_multi_prim("DECOR__lamp_named", [(bx(_box(-28, 1, 0)), self.m_grey)])
        gb.node_raw_multi_prim("DECOR__rooftop_TB", [(bx(_box(40, 1, 0)), self.m_tex), (bx(_box(44, 1, 0)), self.m_red), (bx(_box(48, 1, 0)), self.m_blue)])
        shell = gb.node_raw_multi_prim("BLDG__TA__SHELL", [(bx(_box(0, 10, 0, 6)), self.m_tex), (bx(_box(0, 20, 0, 6)), self.m_red)])
        gb.node_raw_multi_prim("FLOOR__TA__F01", [(bx(_box(0, 5, 0, 6.2)), self.m_red), (bx(_box(0, 5.1, 0, 6.2)), self.m_blue)], visible=False, parent=shell)
        gb.node_raw_multi_prim("UNIT__TA-01-01", [(bx(_box(0, 5.2, 0, 3)), self.m_blue)], visible=False, parent=shell)
        self.gltf = gb.gltf()
        self.binary = bytes(gb.binary)


class TestBatchDraws(unittest.TestCase):
    def setUp(self):
        self.fx = _Fixture()

    def _run(self, reserved=None):
        gltf = copy.deepcopy(self.fx.gltf)
        return batch_draws.batch_node_primitives(gltf, self.fx.binary, reserved_names=reserved or {"DECOR__lamp_named"})

    def test_module_constants(self):
        self.assertTrue(batch_draws.GLASS_RE.search("m_balcony_glass"))
        self.assertTrue(batch_draws.GLASS_RE.search("Kinh_cua_so"))
        self.assertTrue(batch_draws.GLASS_RE.search("window_pane"))
        self.assertFalse(batch_draws.GLASS_RE.search("m_facade"))
        for name in ("BLDG__A__SHELL", "ZONE__K__MASS", "DECOR__trees", "DECOR__tree_row", "DECOR__rooftop_A", "DECOR__ground",
                     "DECOR__life_static", "CONTEXT__buildings", "CONTEXT__roads", "CONTEXT__water", "CONTEXT__rails", "FLOOR__A__F01", "UNIT__A-01"):
            self.assertTrue(batch_draws.is_viewer_hook(name), name)
        for name in ("DECOR__bench_a", "DECOR__mixed", "DECOR__lamps", "DECOR__batched"):
            self.assertFalse(batch_draws.is_viewer_hook(name), name)

    def test_opaque_plain_prims_merge_glass_mask_blend_stay(self):
        gltf, binary, stats = self._run()
        prims = _prims_of(gltf, "DECOR__amenities")
        self.assertEqual(len(prims), 4)
        modes = sorted(gltf["materials"][p["material"]].get("alphaMode", "OPAQUE") for p in prims)
        self.assertEqual(modes, ["BLEND", "MASK", "OPAQUE", "OPAQUE"])
        opaque = [p for p in prims if gltf["materials"][p["material"]].get("alphaMode", "OPAQUE") == "OPAQUE"]
        names = sorted(gltf["materials"][p["material"]]["name"] for p in opaque)
        self.assertIn("m_balcony_glass", names)
        merged = next(p for p in opaque if gltf["materials"][p["material"]]["name"] != "m_balcony_glass")
        self.assertEqual(gltf["accessors"][merged["attributes"]["POSITION"]]["count"], 3 * 24)
        self.assertEqual(gltf["accessors"][merged["indices"]]["componentType"], 5123)
        mat = gltf["materials"][merged["material"]]
        self.assertIn("baseColorTexture", mat["pbrMetallicRoughness"])
        self.assertIn("metallicRoughnessTexture", mat["pbrMetallicRoughness"])
        self.assertEqual(mat["pbrMetallicRoughness"]["baseColorFactor"], [1.0, 1.0, 1.0, 1.0])
        node = next(n for n in gltf["nodes"] if n.get("name") == "DECOR__amenities")
        self.assertEqual(node["extras"], {"amenity_keys": ["pool", "gym"]})
        self.assertEqual(stats["primitives_before"], sum(len(m["primitives"]) for m in self.fx.gltf["meshes"]))
        self.assertEqual(stats["primitives_after"], sum(len(m["primitives"]) for m in gltf["meshes"]))
        self.assertLess(stats["primitives_after"], stats["primitives_before"])
        self.assertGreaterEqual(stats["plain_cells"], 3)

    def test_plain_cell_atlas_is_small_and_uv_points_to_cell_center(self):
        gltf, binary, stats = self._run()
        an = vb.analyze_glb(gltf, binary, len(binary))
        atlas_imgs = [img for img in an["images"] if img["width"] and img["width"] <= 64 and img["height"] <= 64]
        self.assertGreaterEqual(len(atlas_imgs), 2)
        self.assertLessEqual(stats["atlas_px"], 64)
        prims = _prims_of(gltf, "DECOR__life_static")
        self.assertEqual(len(prims), 1)
        acc = gltf["accessors"][prims[0]["attributes"]["TEXCOORD_0"]]
        bv = gltf["bufferViews"][acc["bufferView"]]
        off = bv.get("byteOffset", 0)
        uvs = {struct.unpack_from("<ff", binary, off + 8 * i) for i in range(acc["count"])}
        self.assertEqual(len(uvs), 2)
        for u, v in uvs:
            self.assertTrue(0.0 < u < 1.0 and 0.0 < v < 1.0, (u, v))
        cell = 1.0 / (stats["atlas_px"] / stats["cell_px"])
        for u, v in uvs:
            self.assertAlmostEqual((u / cell) % 1.0, 0.5, places=4)
            self.assertAlmostEqual((v / cell) % 1.0, 0.5, places=4)

    def test_textured_and_plain_in_one_node_become_two_prims(self):
        gltf, _, _ = self._run()
        prims = _prims_of(gltf, "DECOR__rooftop_TB")
        self.assertEqual(len(prims), 2)
        mats = {gltf["materials"][p["material"]]["name"] for p in prims}
        self.assertIn("m_facade", mats)
        shell = _prims_of(gltf, "BLDG__TA__SHELL")
        self.assertEqual(len(shell), 2)

    def test_viewer_hook_nodes_never_merge_across_nodes(self):
        gltf, _, stats = self._run()
        names = _names(gltf)
        for hook in ("DECOR__ground", "DECOR__life_static", "DECOR__rooftop_TA", "DECOR__trees", "DECOR__amenities", "DECOR__lamp_named",
                     "BLDG__TA__SHELL", "FLOOR__TA__F01", "UNIT__TA-01-01"):
            self.assertIn(hook, names)
        self.assertEqual(len(_prims_of(gltf, "DECOR__ground")), 1)
        self.assertEqual(len(_prims_of(gltf, "DECOR__rooftop_TA")), 1)
        self.assertEqual(len(_prims_of(gltf, "DECOR__lamp_named")), 1)
        self.assertEqual(len(_prims_of(gltf, "DECOR__trees")), 2)
        self.assertNotIn("DECOR__bench_a", names)
        self.assertNotIn("DECOR__bench_b", names)
        self.assertIn("DECOR__batched", names)
        self.assertEqual(len(_prims_of(gltf, "DECOR__batched")), 1)
        self.assertEqual(gltf["accessors"][_prims_of(gltf, "DECOR__batched")[0]["attributes"]["POSITION"]]["count"], 2 * 24)
        self.assertEqual(sorted(stats["nodes_merged"]), ["DECOR__bench_a", "DECOR__bench_b"])
        for name in names:
            self.assertEqual(names.count(name), 1, name)

    def test_hidden_floor_and_unit_untouched_without_color0(self):
        gltf, _, _ = self._run()
        self.assertEqual(len(_prims_of(gltf, "FLOOR__TA__F01")), 2)
        for name in ("FLOOR__TA__F01", "UNIT__TA-01-01"):
            for p in _prims_of(gltf, name):
                self.assertNotIn("COLOR_0", p["attributes"])
            node = next(n for n in gltf["nodes"] if n.get("name") == name)
            self.assertIs(node["extras"]["visible"], False)

    def test_tangent_only_when_normal_texture_and_no_extensions(self):
        gltf, binary, _ = self._run()
        for mesh in gltf["meshes"]:
            for p in mesh["primitives"]:
                has_nm = "normalTexture" in gltf["materials"][p["material"]]
                self.assertEqual("TANGENT" in p["attributes"], has_nm)
        self.assertEqual(gltf.get("extensionsUsed", []), [])
        self.assertEqual(gltf.get("extensionsRequired", []), [])
        self.assertEqual(gltf["buffers"][0]["byteLength"], len(binary))
        for bv in gltf["bufferViews"]:
            self.assertLessEqual(bv.get("byteOffset", 0) + bv["byteLength"], len(binary))

    def test_deterministic_and_validator_counts_fewer_draws(self):
        g1, b1, _ = self._run()
        g2, b2, _ = self._run()
        self.assertEqual(_glb_bytes(g1, b1), _glb_bytes(g2, b2))
        before = vb.analyze_glb(copy.deepcopy(self.fx.gltf), self.fx.binary, len(self.fx.binary))["draw_calls"]
        after = vb.analyze_glb(g1, b1, len(b1))["draw_calls"]
        self.assertLess(after, before)
        self.assertEqual(after, 4 + 1 + 1 + 1 + 2 + 2 + 1 + 1 + 2)


class TestBatchDrawsOnGeneratedBundle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-batch-gen-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_example_highrise_rebatch_is_idempotent(self):
        src = os.path.join(SKILL_DIR, "references", "example-highrise", "project.glb")
        gltf, binary, _ = vb.read_glb(src)
        g1, b1, s1 = batch_draws.batch_node_primitives(copy.deepcopy(gltf), binary)
        g2, b2, s2 = batch_draws.batch_node_primitives(copy.deepcopy(g1), b1)
        self.assertEqual(s2["primitives_after"], s1["primitives_after"])
        self.assertEqual(_glb_bytes(g1, b1), _glb_bytes(g2, b2))
        out = os.path.join(self.tmp, "project.glb")
        vb.write_glb(out, g2, b2)
        self.assertTrue(os.path.getsize(out) <= os.path.getsize(src) + 4096)


if __name__ == "__main__":
    unittest.main()
