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

import generate_bundle
import validate_bundle as vb

TREE_SPECIES = ("shade-broadleaf", "coastal-palm", "mountain-conifer", "flamboyant")


def _tree_cfg() -> dict:
    trees = []
    for k, species in enumerate(TREE_SPECIES):
        for j in range(3):
            trees.append({"species": species, "position_m": [-42.0 + 9.0 * k, 0.0, 22.0 + 7.0 * j], "scale": 1.0 + 0.1 * j})
    return {
        "slug": "tint-test",
        "name": "Tint Test",
        "developer": "PropTech",
        "typology": "highrise",
        "meta_kind": "production",
        "origin_geo": {"lat": 20.988, "lng": 105.829, "timezone": "Asia/Ho_Chi_Minh"},
        "parcel_polygon_lnglat": [[105.8275, 20.9865], [105.8305, 20.9865], [105.8305, 20.9895], [105.8275, 20.9895]],
        "buildings": [
            {
                "key": "HH3A",
                "label": "Toa HH3A",
                "center_m": [0.0, 0.0],
                "width_m": 32.0,
                "depth_m": 28.0,
                "floors": [
                    {"key": "F01", "label": "Tang 1", "base_m": 0.0, "height_m": 3.3},
                    {"key": "F02", "label": "Tang 2", "base_m": 3.3, "height_m": 3.3},
                ],
                "axes": [
                    {"key": "01", "label": "Truc 01", "polygon_m": [[-14, -12], [-2, -12], [-2, -2], [-14, -2]], "look_direction_deg": 315},
                    {"key": "02", "label": "Truc 02", "polygon_m": [[2, -12], [14, -12], [14, -2], [2, -2]], "look_direction_deg": 45},
                ],
            }
        ],
        "amenities": [
            {"key": "park", "kind": "park-plaza", "label": "Cong vien", "position_m": [-35.0, 0.0, 18.0], "size_m": [22.0, 16.0, 3.0], "order": 1, "priority": 1},
        ],
        "trees": trees,
        "osm_context": {
            "buildings": [{"polygon_m": [[240.0, 240.0], [260.0, 240.0], [260.0, 260.0], [240.0, 260.0]], "height_m": 18.0}],
            "roads": [{"points_m": [[-220.0, -180.0], [220.0, -180.0]], "width_m": 10.0}],
            "water": [],
            "park": [],
        },
    }


def _color0_rows(gltf: dict, binary: bytes, prim: dict) -> list[tuple[int, int, int]]:
    acc = gltf["accessors"][prim["attributes"]["COLOR_0"]]
    bv = gltf["bufferViews"][acc["bufferView"]]
    comps = 4 if acc["type"] == "VEC4" else 3
    stride = bv.get("byteStride", comps)
    off = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    return [struct.unpack_from("<BBB", binary, off + stride * i) for i in range(acc["count"])]


def _tree_mask_tint(path: str) -> tuple[int, int, int]:
    gltf, binary, _ = vb.read_glb(path)
    for node in gltf["nodes"]:
        if node.get("name") != "DECOR__trees" or "mesh" not in node:
            continue
        for prim in gltf["meshes"][node["mesh"]]["primitives"]:
            if gltf["materials"][prim["material"]].get("alphaMode") != "MASK":
                continue
            if "COLOR_0" not in prim["attributes"]:
                return gltf["accessors"][prim["attributes"]["POSITION"]]["count"], 0, 0
            rows = _color0_rows(gltf, binary, prim)
            tinted = sum(1 for r, g, b in rows if r != g or g != b)
            return len(rows), tinted, len(set(rows))
    raise AssertionError("không có prim MASK của DECOR__trees")


class TestGateReturnSaR1(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-gate-sa-r1-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _generate_tree_bundle(self) -> str:
        out = os.path.join(self.tmp, "tint-test")
        cfg_path = os.path.join(self.tmp, "cfg.json")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(_tree_cfg(), fh)
        res = generate_bundle.generate_from_config(cfg_path, out)
        self.assertTrue(res["ok"], res)
        verts, tinted, hues = _tree_mask_tint(os.path.join(out, "project.glb"))
        self.assertGreater(tinted, 0)
        self.assertGreaterEqual(hues, len(TREE_SPECIES))
        return out

    def test_generated_trees_keep_species_tint(self):
        out = self._generate_tree_bundle()
        self.assertTrue(os.path.isfile(os.path.join(out, "project.glb")))


if __name__ == "__main__":
    unittest.main()
