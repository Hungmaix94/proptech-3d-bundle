import json
import os
import shutil
import sys
import tempfile
import unittest

SKILL_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPTS_DIR = os.path.join(SKILL_DIR, "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import generate_bundle
import lint_io_selfcheck
import validate_bundle as vb


class TestGenerateEmpty(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-empty-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_no_buildings(self):
        cfg = lint_io_selfcheck.good_highrise_cfg()
        cfg["buildings"] = []
        cfg["zones"] = []
        cfg["trees"] = []
        cfg.pop("render_style", None)
        cfg_path = os.path.join(self.tmp, "cfg.json")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        out = os.path.join(self.tmp, "out")
        res = generate_bundle.generate_from_config(cfg_path, out, lint_input=False)
        self.assertEqual(res["validation_report"]["errors"], [])
        gltf, binary, _ = vb.read_glb(os.path.join(out, "project.glb"))
        names = [n.get("name", "") for n in gltf["nodes"]]
        self.assertFalse([n for n in names if n.startswith(("BLDG__", "ZONE__", "UNIT__", "FLOOR__"))])
        for node in gltf["nodes"]:
            if "mesh" not in node:
                continue
            for prim in gltf["meshes"][node["mesh"]]["primitives"]:
                self.assertNotIn("TEXCOORD_1", prim["attributes"])
        self.assertEqual(gltf.get("extensionsUsed", []), [])
        with open(os.path.join(out, "behavior.json"), encoding="utf-8") as fh:
            behavior = json.load(fh)
        self.assertNotIn("render_style", behavior)
        self.assertEqual(behavior["units"], [])


if __name__ == "__main__":
    unittest.main()
