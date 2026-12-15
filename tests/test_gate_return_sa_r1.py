import copy
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

import pytest

SKILL_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPTS_DIR = os.path.join(SKILL_DIR, "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import blender_build_bundle
import blender_postprocess
import generate_bundle
import validate_bundle as vb
import vertex_ao

TREE_SPECIES = ("shade-broadleaf", "coastal-palm", "mountain-conifer", "flamboyant")
RELIEF_SUFFIXES = ("__SHELL", "__MASS")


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


def _first_shell_prim(gltf: dict) -> dict:
    node = next(n for n in gltf["nodes"] if str(n.get("name", "")).endswith("__SHELL") and "mesh" in n)
    return gltf["meshes"][node["mesh"]]["primitives"][0]


def _shell_mean_red(path: str) -> float:
    gltf, binary, _ = vb.read_glb(path)
    rows = _color0_rows(gltf, binary, _first_shell_prim(gltf))
    return sum(r for r, _, _ in rows) / float(len(rows))


def _fresh_shell_ao_mean_red(path: str) -> float:
    gltf, binary, _ = vb.read_glb(path)
    for node in gltf["nodes"]:
        if "mesh" in node and str(node.get("name", "")).endswith(RELIEF_SUFFIXES):
            for prim in gltf["meshes"][node["mesh"]]["primitives"]:
                prim["attributes"].pop("COLOR_0", None)
    baked, baked_bin, _ = vertex_ao.apply_vertex_ao(gltf, binary, strength=0.8)
    rows = _color0_rows(baked, baked_bin, _first_shell_prim(baked))
    return sum(r for r, _, _ in rows) / float(len(rows))


def _sha256(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _strip_color0_and_rename_like_blender(gltf: dict) -> dict:
    out = copy.deepcopy(gltf)
    for mesh in out["meshes"]:
        for prim in mesh["primitives"]:
            prim["attributes"].pop("COLOR_0", None)
    for node in out["nodes"]:
        if str(node.get("name", "")).startswith("DECOR__"):
            node["name"] = node["name"] + ".001"
    return out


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

    def _example_copy(self, name: str) -> str:
        bundle = os.path.join(self.tmp, name)
        shutil.copytree(os.path.join(SKILL_DIR, "references", "example-highrise"), bundle)
        return bundle

    def test_p1_1_restore_from_source_rebuilds_non_relief_meshes_with_color0(self):
        out = self._generate_tree_bundle()
        project = os.path.join(out, "project.glb")
        expected = _tree_mask_tint(project)
        src_gltf, src_bin, _ = vb.read_glb(project)
        blender_like = _strip_color0_and_rename_like_blender(src_gltf)
        out_gltf, out_bin, stats = blender_postprocess.restore_from_source(blender_like, src_bin, src_gltf, src_bin)
        restored = os.path.join(self.tmp, "restored.glb")
        vb.write_glb(restored, out_gltf, out_bin)
        self.assertEqual(_tree_mask_tint(restored), expected)
        self.assertGreaterEqual(stats["meshes_restored"], 1)
        self.assertNotIn("COLOR_0", _first_shell_prim(out_gltf)["attributes"])
        self.assertEqual(len(out_gltf["meshes"]), len({n["mesh"] for n in out_gltf["nodes"] if "mesh" in n}))

    def test_p1_1_postprocess_bakes_ao_only_on_relief_targets_and_keeps_tree_tint(self):
        out = self._generate_tree_bundle()
        project = os.path.join(out, "project.glb")
        pre = os.path.join(out, "project.pre-blender.glb")
        shutil.copyfile(project, pre)
        expected = _tree_mask_tint(project)
        src_gltf, src_bin, _ = vb.read_glb(project)
        vb.write_glb(project, _strip_color0_and_rename_like_blender(src_gltf), src_bin)
        res = blender_postprocess.postprocess_bundle(out, source_glb=pre, ao_strength=0.8, blender_version="5.3.1")
        self.assertEqual(res["validation"]["errors"], [])
        self.assertEqual(_tree_mask_tint(project), expected)
        self.assertTrue(res["vertex_ao"]["nodes"])
        for name in res["vertex_ao"]["nodes"]:
            self.assertTrue(name.endswith(RELIEF_SUFFIXES), name)
        gltf, _, _ = vb.read_glb(project)
        self.assertIn("COLOR_0", _first_shell_prim(gltf)["attributes"])

    def test_p2_1_postprocess_without_blender_is_idempotent_and_does_not_stack_ao(self):
        bundle = self._example_copy("example-highrise")
        project = os.path.join(bundle, "project.glb")
        mean_single_bake = _fresh_shell_ao_mean_red(project)
        blender_postprocess.postprocess_bundle(bundle, source_glb=None, ao_strength=0.8, blender_version=None)
        first = _sha256(project)
        mean_once = _shell_mean_red(project)
        blender_postprocess.postprocess_bundle(bundle, source_glb=None, ao_strength=0.8, blender_version=None)
        self.assertEqual(first, _sha256(project))
        self.assertLessEqual(abs(mean_once - mean_single_bake), 1.0, (mean_single_bake, mean_once))
        self.assertLessEqual(abs(_shell_mean_red(project) - mean_single_bake), 1.0)

    def test_p2_3_build_report_warns_when_blender_version_is_not_5_3(self):
        bundle = self._example_copy("example-highrise-old")
        blender_postprocess.postprocess_bundle(bundle, source_glb=os.path.join(bundle, "project.glb"), ao_strength=0.0, blender_version="4.2.0")
        with open(os.path.join(bundle, "build-report.json"), encoding="utf-8") as fh:
            report = json.load(fh)
        self.assertTrue(report["warnings"], report)
        self.assertIn("5.3", report["warnings"][0])
        self.assertIn("4.2.0", report["warnings"][0])
        bundle_ok = self._example_copy("example-highrise-ok")
        blender_postprocess.postprocess_bundle(bundle_ok, source_glb=os.path.join(bundle_ok, "project.glb"), ao_strength=0.0, blender_version="5.3.1")
        with open(os.path.join(bundle_ok, "build-report.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["warnings"], [])

    def test_p1_1_real_blender_keeps_tree_species_tint(self):
        if not blender_build_bundle.resolve_blender_bin():
            pytest.skip("cần Blender thật (D-7)")
        out = self._generate_tree_bundle()
        project = os.path.join(out, "project.glb")
        expected = _tree_mask_tint(project)
        run = subprocess.run([sys.executable, os.path.join(SCRIPTS_DIR, "blender_build_bundle.py"), "--bundle", out],
                             capture_output=True, text=True, timeout=900)
        self.assertEqual(run.returncode, 0, run.stdout[-2000:] + run.stderr[-2000:])
        verts, tinted, hues = _tree_mask_tint(project)
        self.assertGreater(tinted, 0)
        self.assertGreaterEqual(hues, len(TREE_SPECIES))
        self.assertEqual((verts, tinted, hues), expected)
        rep = vb.validate_bundle(os.path.join(out, "behavior.json"))
        self.assertEqual(rep.errors, [])
        self.assertEqual(rep.warnings, [])
        with open(os.path.join(out, "build-report.json"), encoding="utf-8") as fh:
            report = json.load(fh)
        self.assertEqual(report["warnings"], [])
        self.assertTrue(str(report["blender_version"]).startswith("5.3."), report["blender_version"])


if __name__ == "__main__":
    unittest.main()
