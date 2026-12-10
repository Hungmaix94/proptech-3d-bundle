import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

SKILL_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPTS_DIR = os.path.join(SKILL_DIR, "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import build_example_bundle
import generate_bundle
import package_cms_zip
import validate_bundle as vb


class TestGenerateAndPackage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-gen-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _highrise_cfg(self):
        return {
            "slug": "lotus-towers-test",
            "name": "Skyline Tower Test",
            "developer": "PropTech",
            "typology": "highrise",
            "meta_kind": "production",
            "origin_geo": {"lat": 20.988, "lng": 105.829, "timezone": "Asia/Ho_Chi_Minh"},
            "parcel_polygon_lnglat": [
                [105.8275, 20.9865],
                [105.8305, 20.9865],
                [105.8305, 20.9895],
                [105.8275, 20.9895],
            ],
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
                        {"key": "01", "label": "Truc 01", "polygon_m": [[-14, -12], [-2, -12], [-2, -2], [-8, -2], [-8, -5], [-14, -5]], "look_direction_deg": 315},
                        {"key": "02", "label": "Truc 02", "polygon_m": [[2, -12], [14, -12], [14, -2], [2, -2]], "look_direction_deg": 45},
                    ],
                }
            ],
            "amenities": [
                {"key": "pool", "kind": "resort-pool", "label": "Be boi resort", "position_m": [35.0, 0.0, 15.0], "size_m": [20.0, 12.0, 1.5], "order": 1, "priority": 1},
                {"key": "park", "kind": "park-plaza", "label": "Cong vien trung tam", "position_m": [-35.0, 0.0, 18.0], "size_m": [22.0, 16.0, 3.0], "order": 2, "priority": 2},
            ],
            "trees": [
                {"species": "shade-broadleaf", "position_m": [-38.0, 0.0, 14.0], "scale": 1.1},
                {"species": "coastal-palm", "position_m": [32.0, 0.0, 12.0], "scale": 1.0},
            ],
            "osm_context": {
                "buildings": [
                    {"polygon_m": [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]], "height_m": 15.0},
                    {"polygon_m": [[240.0, 240.0], [260.0, 240.0], [260.0, 260.0], [240.0, 260.0]], "height_m": 18.0},
                ],
                "roads": [{"points_m": [[-220.0, -180.0], [220.0, -180.0]], "width_m": 10.0}],
                "water": [{"center_m": [-220.0, 200.0], "size_m": [80.0, 50.0]}],
                "park": [{"center_m": [200.0, -220.0], "size_m": [70.0, 60.0]}],
            },
        }

    def test_01_generate_highrise_e2e_standard_output_contract(self):
        out = os.path.join(self.tmp, "lotus-towers-test")
        cfg_path = os.path.join(self.tmp, "cfg.json")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(self._highrise_cfg(), fh)

        res = generate_bundle.generate_from_config(cfg_path, out)
        self.assertTrue(res["ok"])
        for rel in (
            "behavior.json",
            "project.glb",
            "context.glb",
            "build-report.json",
            "validation-report.json",
            "lotus-towers-test-bundle.zip",
        ):
            self.assertTrue(os.path.isfile(os.path.join(out, rel)), f"Missing {rel}")

        self.assertFalse(os.path.exists(os.path.join(out, "layouts")))
        self.assertFalse(os.path.exists(os.path.join(out, "amenities")))

        with open(os.path.join(out, "behavior.json"), encoding="utf-8") as fh:
            beh = json.load(fh)
        for fl in beh["buildings"][0]["floors"]:
            self.assertNotIn("layout_image", fl)
        for u in beh["units"]:
            self.assertNotIn("layout", u)
        for am in beh["amenities"]["items"]:
            self.assertNotIn("image", am)

        rep = vb.validate_zip(os.path.join(out, "lotus-towers-test-bundle.zip"), strict=True)
        self.assertEqual(rep.errors, [])
        self.assertEqual(rep.warnings, [])

        pa = vb.analyze_glb(*vb.read_glb(os.path.join(out, "project.glb")))
        for name, info in pa["nodes"].items():
            if name.startswith("UNIT__"):
                lo, hi = info["world_aabb"]
                self.assertLessEqual(hi[1] - lo[1], 0.151)
                self.assertLessEqual(info["triangles"], 12)
            elif name.startswith("FLOOR__"):
                lo, hi = info["world_aabb"]
                self.assertGreaterEqual(hi[1] - lo[1], 3.0)

        with zipfile.ZipFile(os.path.join(out, "lotus-towers-test-bundle.zip")) as zf:
            names = set(zf.namelist())
            self.assertEqual(names, {"behavior.json", "project.glb", "context.glb"})

    def test_02_generate_lowrise_e2e_strict_pass(self):
        out = os.path.join(self.tmp, "lowrise-test")
        cfg = {
            "slug": "lowrise-test",
            "name": "Lowrise Test",
            "developer": "PropTech",
            "typology": "lowrise",
            "meta_kind": "production",
            "origin_geo": {"lat": 10.7769, "lng": 106.7009, "timezone": "Asia/Ho_Chi_Minh"},
            "zones": [
                {
                    "key": "LK1",
                    "label": "Lien ke 1",
                    "center_m": [-40.0, 0.0],
                    "units": [
                        {"unit_code": "LK1-01", "kind": "townhouse", "center_m": [-50.0, -8.0], "size_m": [8.0, 12.0, 7.5]},
                        {"unit_code": "LK1-02", "kind": "townhouse", "center_m": [-40.0, -8.0], "size_m": [8.0, 12.0, 7.5]},
                    ],
                }
            ],
        }
        cfg_path = os.path.join(self.tmp, "lo.json")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        res = generate_bundle.generate_from_config(cfg_path, out)
        self.assertTrue(res["ok"])
        self.assertFalse(os.path.exists(os.path.join(out, "layouts")))
        self.assertFalse(os.path.exists(os.path.join(out, "amenities")))
        with zipfile.ZipFile(os.path.join(out, "lowrise-test-bundle.zip")) as zf:
            self.assertEqual(set(zf.namelist()), {"behavior.json", "project.glb", "context.glb"})
        rep = vb.validate_zip(os.path.join(out, "lowrise-test-bundle.zip"), strict=True)
        self.assertEqual(rep.errors, [])
        self.assertEqual(rep.warnings, [])

    def test_03_package_cms_zip_strips_junk_and_enforces_flat_root(self):
        src = os.path.join(self.tmp, "pkg_src")
        shutil.copytree(os.path.join(SKILL_DIR, "references", "example-lowrise"), src)
        with open(os.path.join(src, ".DS_Store"), "wb") as fh:
            fh.write(b"junk")
        os.makedirs(os.path.join(src, "__MACOSX"), exist_ok=True)
        with open(os.path.join(src, "__MACOSX", "._behavior.json"), "wb") as fh:
            fh.write(b"junk")
        os.makedirs(os.path.join(src, "layouts"), exist_ok=True)
        with open(os.path.join(src, "layouts", "stale.png"), "wb") as fh:
            fh.write(b"png")
        out_zip = os.path.join(self.tmp, "out-bundle.zip")
        package_cms_zip.package_bundle_zip(src, out_zip)
        with zipfile.ZipFile(out_zip) as zf:
            names = set(zf.namelist())
            self.assertEqual(names, {"behavior.json", "project.glb", "context.glb"})
            self.assertFalse(any(".DS_Store" in n or "__MACOSX" in n for n in names))
        rep = vb.validate_zip(out_zip, strict=True)
        self.assertEqual(rep.errors, [])
        self.assertEqual(rep.warnings, [])

    def test_04_build_example_bundle_backward_compatible(self):
        dst = os.path.join(self.tmp, "ex_hi")
        shutil.copytree(os.path.join(SKILL_DIR, "references", "example-highrise"), dst)
        rc = build_example_bundle.main([dst])
        self.assertEqual(rc, 0)
        rep = vb.validate_bundle(os.path.join(dst, "behavior.json"))
        self.assertEqual(rep.errors, [])
        self.assertEqual(rep.warnings, [])
        with zipfile.ZipFile(os.path.join(dst, "example-highrise-bundle.zip")) as zf:
            self.assertEqual(set(zf.namelist()), {"behavior.json", "project.glb", "context.glb"})

    def test_05_with_preview_media_flag_generates_and_packages_media(self):
        out = os.path.join(self.tmp, "lotus-towers-media")
        cfg_path = os.path.join(self.tmp, "cfg_media.json")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(self._highrise_cfg(), fh)

        rc = generate_bundle.main([cfg_path, "--out", out, "--with-preview-media"])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(os.path.join(out, "layouts", "HH3A-F01.png")))
        self.assertTrue(os.path.isfile(os.path.join(out, "amenities", "pool.png")))

        with open(os.path.join(out, "behavior.json"), encoding="utf-8") as fh:
            beh = json.load(fh)
        self.assertEqual(beh["buildings"][0]["floors"][0]["layout_image"], "layouts/HH3A-F01.png")
        self.assertEqual(beh["amenities"]["items"][0]["image"], "amenities/pool.png")

        with zipfile.ZipFile(os.path.join(out, "lotus-towers-test-bundle.zip")) as zf:
            names = set(zf.namelist())
            self.assertIn("layouts/HH3A-F01.png", names)
            self.assertIn("amenities/pool.png", names)
            self.assertTrue({"behavior.json", "project.glb", "context.glb"}.issubset(names))

        rep = vb.validate_zip(os.path.join(out, "lotus-towers-test-bundle.zip"), strict=True)
        self.assertEqual(rep.errors, [])
        self.assertEqual(rep.warnings, [])

        core_only_zip = os.path.join(self.tmp, "core-only.zip")
        package_cms_zip.package_bundle_zip(out, core_only_zip)
        with zipfile.ZipFile(core_only_zip) as zf:
            self.assertEqual(set(zf.namelist()), {"behavior.json", "project.glb", "context.glb"})

    def test_06_curved_polygon_tower_axis_footprints_and_amenity_pick_metadata(self):
        import lint_io

        out = os.path.join(self.tmp, "petal-tower")
        cfg = self._highrise_cfg()
        cfg["slug"] = "petal-tower-test"
        cfg["buildings"][0]["polygon_m"] = [
            [-14.0, -10.0],
            [0.0, -15.0],
            [14.0, -10.0],
            [16.0, 2.0],
            [10.0, 14.0],
            [-10.0, 14.0],
            [-16.0, 2.0],
        ]
        cfg["buildings"][0]["axes"][0]["floor_keys"] = ["F01", "F02"]
        cfg_path = os.path.join(self.tmp, "petal.json")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)

        res = generate_bundle.generate_from_config(cfg_path, out)
        self.assertTrue(res["ok"], res["validation_report"])
        with open(os.path.join(out, "behavior.json"), encoding="utf-8") as fh:
            beh = json.load(fh)

        b0 = beh["buildings"][0]
        self.assertEqual(len(b0["footprint_xz_m"]), 7)
        for ax in b0["axes"]:
            self.assertGreaterEqual(len(ax.get("footprint_xz_m", [])), 3)
            self.assertTrue(ax.get("floor_keys"))
        self.assertEqual(b0["axes"][0]["floor_keys"], ["F01", "F02"])
        self.assertEqual(len(beh["units"]), 4)

        am0 = beh["amenities"]["items"][0]
        self.assertEqual(am0["kind"], "resort-pool")
        self.assertIn("focus_camera", am0)
        self.assertIn("pick_aabb_m", am0)
        self.assertEqual(len(am0["pick_aabb_m"]), 2)
        for c in range(3):
            self.assertLess(am0["pick_aabb_m"][0][c], am0["pick_aabb_m"][1][c])

        rep = lint_io.lint_output(out, input_path=cfg_path, strict=True)
        self.assertTrue(rep.ok(strict=True), rep.findings)

    def test_07_lowrise_intake_auto_rotates_and_sets_back_from_trunk_highway(self):
        import lint_io

        intake = os.path.join(self.tmp, "intake-trunk")
        os.makedirs(intake, exist_ok=True)
        with open(os.path.join(intake, "project.json"), "w", encoding="utf-8") as fh:
            json.dump({"slug": "highway-west-township", "display_name": "Highway West", "latitude": 21.429572, "longitude": 105.866108, "project_type": "low_rise"}, fh)
        with open(os.path.join(intake, "units.json"), "w", encoding="utf-8") as fh:
            json.dump([
                {"unit_code": f"LK01-0{i}", "canonical_key": f"LK010{i}", "kind": "townhouse", "zone": "LK01"}
                for i in range(1, 7)
            ] + [
                {"unit_code": f"LK02-0{i}", "canonical_key": f"LK020{i}", "kind": "shophouse", "zone": "LK02"}
                for i in range(1, 7)
            ], fh)
        with open(os.path.join(intake, "osm_context.json"), "w", encoding="utf-8") as fh:
            json.dump({
                "buildings": [],
                "roads": [{"points_m": [[-34.0, -147.0], [67.0, 158.0]], "width_m": 13.0, "highway": "trunk", "name": "Highway 3"}],
                "water": [],
                "park": [],
            }, fh)
        with open(os.path.join(intake, "intake-manifest.json"), "w", encoding="utf-8") as fh:
            json.dump({"slug": "highway-west-township", "typology": "lowrise", "origin_geo": {"lat": 21.429572, "lng": 105.866108}}, fh)

        out = os.path.join(self.tmp, "out-trunk")
        res = generate_bundle.generate_from_config(intake, out)
        self.assertTrue(res["ok"], res["validation_report"])
        rep = lint_io.lint_output(out, input_path=intake, strict=True)
        self.assertTrue(rep.ok(strict=True), rep.findings)
        ca = vb.analyze_glb(*vb.read_glb(os.path.join(out, "context.glb")))
        self.assertNotIn("CONTEXT__park", ca["nodes"])
        self.assertNotIn("CONTEXT__water", ca["nodes"])
        self.assertIn("CONTEXT__trees", ca["nodes"])
        self.assertIn("CONTEXT__buildings", ca["nodes"])
