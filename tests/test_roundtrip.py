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


if __name__ == "__main__":
    unittest.main()
