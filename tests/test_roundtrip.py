import hashlib
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
import zipfile

SKILL_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPTS_DIR = os.path.join(SKILL_DIR, "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import generate_bundle
import lint_io_selfcheck
import material_recipes
import validate_bundle as vb


def _sha(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _prims(gltf: dict, prefix: str):
    for node in gltf["nodes"]:
        name = node.get("name", "")
        if name.startswith(prefix) and "mesh" in node:
            for prim in gltf["meshes"][node["mesh"]]["primitives"]:
                yield name, prim


class TestRoundtrip(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-rt-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _generate(self, cfg: dict, name: str) -> tuple[dict, str]:
        cfg_path = os.path.join(self.tmp, name + ".json")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        out = os.path.join(self.tmp, name)
        res = generate_bundle.generate_from_config(cfg_path, out)
        self.assertTrue(res["ok"], res["validation_report"])
        return res, out

    def test_zip_roundtrip(self):
        cfg = lint_io_selfcheck.good_highrise_cfg()
        res, out = self._generate(cfg, "hi")
        _, out2 = self._generate(cfg, "hi2")
        self.assertEqual(_sha(os.path.join(out, "project.glb")), _sha(os.path.join(out2, "project.glb")))
        unpacked = os.path.join(self.tmp, "unpacked")
        with zipfile.ZipFile(res["zip_path"]) as zf:
            zf.extractall(unpacked)
        rep_first = vb.validate_bundle(os.path.join(out, "behavior.json"))
        rep_again = vb.validate_bundle(os.path.join(unpacked, "behavior.json"))
        self.assertEqual(rep_first.errors, [])
        self.assertEqual(rep_first.warnings, [])
        self.assertEqual(sorted(rep_first.codes()), sorted(rep_again.codes()))
        self.assertEqual(rep_first.measurements["total"], rep_again.measurements["total"])
        g1, _, _ = vb.read_glb(os.path.join(out, "project.glb"))
        g2, _, _ = vb.read_glb(os.path.join(unpacked, "project.glb"))
        self.assertEqual([n.get("name") for n in g1["nodes"]], [n.get("name") for n in g2["nodes"]])

    def test_generated_pbr_contract(self):
        res, out = self._generate(lint_io_selfcheck.good_highrise_cfg(), "pbr-hi")
        gltf, binary, _ = vb.read_glb(os.path.join(out, "project.glb"))
        self.assertEqual(gltf.get("extensionsUsed", []), [])
        shells = list(_prims(gltf, "BLDG__"))
        self.assertTrue(shells)
        for name, prim in shells:
            acc = gltf["accessors"][prim["attributes"]["COLOR_0"]]
            self.assertEqual((acc["componentType"], acc["type"], acc.get("normalized")), (5121, "VEC4", True))
            self.assertNotIn("TEXCOORD_1", prim["attributes"])
            mat = gltf["materials"][prim["material"]]
            if name.endswith("__SHELL"):
                self.assertIn("metallicRoughnessTexture", mat["pbrMetallicRoughness"])
                self.assertIn("normalTexture", mat)
                self.assertIn("emissiveTexture", mat)
                self.assertIn("TANGENT", prim["attributes"])
                self.assertEqual(gltf["accessors"][prim["attributes"]["TANGENT"]]["type"], "VEC4")
        for _, prim in list(_prims(gltf, "UNIT__")) + list(_prims(gltf, "FLOOR__")):
            self.assertNotIn("COLOR_0", prim["attributes"])
        for img in gltf["images"]:
            bv = gltf["bufferViews"][img["bufferView"]]
            blob = binary[bv.get("byteOffset", 0): bv.get("byteOffset", 0) + bv["byteLength"]]
            if img["mimeType"] == "image/png":
                self.assertEqual(blob[25], 6, "PNG chỉ cho ảnh có alpha")
            else:
                info = material_recipes.jpeg_info(blob)
                self.assertEqual(info["subsampling"], "4:4:4")
                self.assertGreaterEqual(info["quality"], 90)
        res_lo, out_lo = self._generate(lint_io_selfcheck.good_lowrise_cfg(), "pbr-lo")
        g_lo, b_lo, _ = vb.read_glb(os.path.join(out_lo, "project.glb"))
        masses = [(n, p) for n, p in _prims(g_lo, "ZONE__") if n.endswith("__MASS")]
        self.assertTrue(masses)
        for name, prim in masses:
            self.assertIn("COLOR_0", prim["attributes"])
            self.assertIn("TANGENT", prim["attributes"])
            mat = g_lo["materials"][prim["material"]]
            self.assertIn("metallicRoughnessTexture", mat["pbrMetallicRoughness"])
            self.assertIn("normalTexture", mat)
            self.assertIn("emissiveTexture", mat)
            acc = g_lo["accessors"][prim["attributes"]["COLOR_0"]]
            bv = g_lo["bufferViews"][acc["bufferView"]]
            off = bv.get("byteOffset", 0)
            pos = vb._read_positions(g_lo, b_lo, prim["attributes"]["POSITION"])
            ys = [p[1] for p in pos]
            lo_y, hi_y = min(ys), max(ys)
            reds = [struct.unpack_from("<B", b_lo, off + 4 * i)[0] for i in range(acc["count"])]
            base = [r for p, r in zip(pos, reds) if p[1] <= lo_y + 0.2]
            roof = [r for p, r in zip(pos, reds) if p[1] >= hi_y - 0.2]
            self.assertLess(sum(base) / len(base), 0.85 * sum(roof) / len(roof), name)
        self.assertEqual(res["validation_report"]["measurements"]["total"]["draw_calls_visible"],
                         res["build_report"]["measurements"]["total"]["draw_calls_visible"])

    def _color0_rows(self, gltf, binary, prim):
        acc = gltf["accessors"][prim["attributes"]["COLOR_0"]]
        off = gltf["bufferViews"][acc["bufferView"]].get("byteOffset", 0)
        return [struct.unpack_from("<BBBB", binary, off + 4 * i) for i in range(acc["count"])]

    def test_v23_draw_budget_tree_tint_and_floor_mesh_share(self):
        cfg = lint_io_selfcheck.good_highrise_cfg()
        cfg["trees"] = [
            {"position_m": [24.0, 0.0, -26.0], "species": "shade-broadleaf", "scale": 1.0},
            {"position_m": [-26.0, 0.0, -24.0], "species": "blossom-tree", "scale": 0.9},
            {"position_m": [30.0, 0.0, 30.0], "species": "coastal-palm", "scale": 1.0},
            {"position_m": [-30.0, 0.0, 30.0], "species": "purple-blossom", "scale": 1.0},
            {"position_m": [-34.0, 0.0, 34.0], "species": "mountain-conifer", "scale": 1.0},
        ]
        res, out = self._generate(cfg, "v23-hi")
        total = res["validation_report"]["measurements"]["total"]
        self.assertLessEqual(total["draw_calls_visible"], 42)
        self.assertGreaterEqual(total["draw_calls_headroom"], 8)
        self.assertIn("batch_draws", res["build_report"])
        self.assertLess(res["build_report"]["batch_draws"]["primitives_after"], res["build_report"]["batch_draws"]["primitives_before"])
        gltf, binary, _ = vb.read_glb(os.path.join(out, "project.glb"))
        tree_prims = [p for n, p in _prims(gltf, "DECOR__trees")]
        self.assertEqual(len(tree_prims), 2)
        crown = [p for p in tree_prims if gltf["materials"][p["material"]].get("alphaMode") == "MASK"]
        self.assertEqual(len(crown), 1)
        rows = self._color0_rows(gltf, binary, crown[0])
        tints = {(r // 16, g // 16, b // 16) for r, g, b, _ in rows}
        self.assertGreaterEqual(len(tints), 4)
        self.assertTrue(any(r > g for r, g, _, _ in rows))
        self.assertTrue(any(g > r for r, g, _, _ in rows))
        floors = [(n, node) for node in gltf["nodes"] for n in [node.get("name", "")] if n.startswith("FLOOR__") and "mesh" in node]
        self.assertGreaterEqual(len(floors), 4)
        self.assertLess(len({node["mesh"] for _, node in floors}), len(floors))
        for _, node in floors:
            self.assertIs(node["extras"]["visible"], False)
        an = vb.analyze_glb(gltf, binary, len(binary))
        aabbs = [an["nodes"][n]["world_aabb"] for n, _ in floors]
        self.assertEqual(len({tuple(round(v, 2) for v in a[0] + a[1]) for a in aabbs}), len(aabbs))
        for mesh in gltf["meshes"]:
            for prim in mesh["primitives"]:
                self.assertEqual("TANGENT" in prim["attributes"], "normalTexture" in gltf["materials"][prim["material"]])
                if gltf["accessors"][prim["attributes"]["POSITION"]]["count"] <= 65535:
                    self.assertEqual(gltf["accessors"][prim["indices"]]["componentType"], 5123)
        _, out2 = self._generate(cfg, "v23-hi-2")
        self.assertEqual(_sha(os.path.join(out, "project.glb")), _sha(os.path.join(out2, "project.glb")))
        self.assertEqual(_sha(os.path.join(out, "context.glb")), _sha(os.path.join(out2, "context.glb")))
        res_lo, _ = self._generate(lint_io_selfcheck.good_lowrise_cfg(), "v23-lo")
        self.assertLessEqual(res_lo["validation_report"]["measurements"]["total"]["draw_calls_visible"], 42)

    def test_v23_amenity_styles_and_context_roofs(self):
        cfg = lint_io_selfcheck.good_highrise_cfg()
        cfg["amenities"] = list(cfg.get("amenities") or []) + [
            {"key": "clock", "label": "Tháp đồng hồ", "kind": "park-plaza", "style": "clock-tower", "position_m": [40.0, 0.0, 40.0], "size_m": [8.0, 8.0]},
            {"key": "fountain", "label": "Đài phun nhạc nước", "kind": "park-plaza", "style": "fountain", "position_m": [-40.0, 0.0, 40.0], "size_m": [14.0, 14.0]},
            {"key": "lamps", "label": "Đèn đường", "kind": "street-lamps", "position_m": [0.0, 0.0, 44.0], "size_m": [60.0, 4.0]},
            {"key": "benches", "label": "Ghế và xe", "kind": "street-life", "position_m": [0.0, 0.0, -44.0], "size_m": [40.0, 6.0]},
        ]
        res, out = self._generate(cfg, "v23-am")
        gltf, binary, _ = vb.read_glb(os.path.join(out, "project.glb"))
        names = [n.get("name") for n in gltf["nodes"]]
        self.assertIn("DECOR__amenities", names)
        self.assertIn("DECOR__life_static", names)
        node = next(n for n in gltf["nodes"] if n.get("name") == "DECOR__amenities")
        self.assertTrue({"clock", "fountain"} <= set(node["extras"]["amenity_keys"]))
        self.assertLessEqual(res["validation_report"]["measurements"]["total"]["draw_calls_visible"], 42)
        ctx, cbin, _ = vb.read_glb(os.path.join(out, "context.glb"))
        bld = next(n for n in ctx["nodes"] if n.get("name") == "CONTEXT__buildings")
        prims = ctx["meshes"][bld["mesh"]]["primitives"]
        self.assertLessEqual(len(prims), 2)
        roof_prims = [p for p in prims if "COLOR_0" in p["attributes"]]
        self.assertTrue(roof_prims)
        rows = self._color0_rows(ctx, cbin, roof_prims[0])
        self.assertGreaterEqual(len({(r // 24, g // 24, b // 24) for r, g, b, _ in rows}), 3)
        self.assertLessEqual(len(ctx["materials"]), 8)


if __name__ == "__main__":
    unittest.main()
