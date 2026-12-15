import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import generate_bundle  # noqa: E402

TRI = [[-12.0, -10.0], [12.0, -10.0], [12.0, 10.0], [-12.0, 10.0]]
AX1 = [[-12.0, -10.0], [0.0, -10.0], [0.0, 10.0], [-12.0, 10.0]]
AX2 = [[0.0, -10.0], [12.0, -10.0], [12.0, 10.0], [0.0, 10.0]]


def _write_intake(root: str) -> str:
    intake = os.path.join(root, "intake")
    os.makedirs(intake)
    with open(os.path.join(intake, "project.json"), "w", encoding="utf-8") as fh:
        json.dump({"slug": "layout-demo", "name": "Layout Demo", "latitude": 20.986, "longitude": 105.839}, fh)
    with open(os.path.join(intake, "intake-manifest.json"), "w", encoding="utf-8") as fh:
        json.dump({"slug": "layout-demo", "typology": "highrise", "origin_geo": {"lat": 20.986, "lng": 105.839}}, fh)
    units = [
        {"unit_code": "HH3-A201", "kind": "apartment", "building": "HH3-A", "floor": "2", "axis": "1"},
        {"unit_code": "HH3-A302", "kind": "apartment", "building": "HH3-A", "floor": "3", "axis": "02"},
        {"unit_code": "HH3-A402", "kind": "apartment", "building": "HH3-A", "floor": "4", "axis": "2"},
    ]
    with open(os.path.join(intake, "units.json"), "w", encoding="utf-8") as fh:
        json.dump(units, fh)
    site_plan = {
        "buildings_layout": {
            "HH3-A": {
                "label": "Toa A canh Tay Nam",
                "footprint_xz_m": TRI,
                "floors": [
                    {"key": "F02", "label": "Tang 2", "base_m": 8.4, "height_m": 3.3, "unit_floor": "2"},
                    {"key": "F03", "label": "Tang 3", "base_m": 11.7, "height_m": 3.3, "unit_floor": "3"},
                    {"key": "F04", "label": "Tang 4", "base_m": 15.0, "height_m": 3.3, "unit_floor": "4"},
                    {"key": "F05", "label": "Tang 5", "base_m": 18.3, "height_m": 3.3, "unit_floor": "5"},
                ],
                "axes": [
                    {"key": "AX01", "label": "Truc 01", "footprint_xz_m": AX1, "unit_axis": ["01", "1"], "floor_keys": ["F02", "F03", "F04"]},
                    {"key": "AX02", "label": "Truc 02", "footprint_xz_m": AX2, "unit_axis": ["02", "2"], "floor_keys": ["F02", "F03", "F04"]},
                ],
            }
        }
    }
    with open(os.path.join(intake, "site_plan.json"), "w", encoding="utf-8") as fh:
        json.dump(site_plan, fh)
    return intake


class TestBuildingsLayout(unittest.TestCase):
    def test_site_plan_buildings_layout_overrides_tower_floors_axes_and_unit_aliases(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            out = os.path.join(tmp, "out")
            res = generate_bundle.generate_from_config(intake, out, lint_input=False)
            self.assertTrue(res["ok"], res.get("validation_report"))
            with open(os.path.join(out, "behavior.json"), encoding="utf-8") as fh:
                beh = json.load(fh)
            bld = beh["buildings"][0]
            self.assertEqual(bld["label"], "Toa A canh Tay Nam")
            self.assertEqual(bld["footprint_xz_m"], TRI)
            self.assertEqual([f["key"] for f in bld["floors"]], ["F02", "F03", "F04", "F05"])
            self.assertEqual(bld["floors"][0]["base_m"], 8.4)
            self.assertEqual([a["key"] for a in bld["axes"]], ["AX01", "AX02"])
            self.assertEqual(bld["axes"][0]["footprint_xz_m"], AX1)
            self.assertEqual(bld["axes"][0]["floor_keys"], ["F02", "F03", "F04"])
            by_code = {u["unit_code"]: u for u in beh["units"]}
            self.assertEqual(set(by_code), {"HH3-A201", "HH3-A302", "HH3-A402"})
            self.assertEqual((by_code["HH3-A201"]["floor"], by_code["HH3-A201"]["axis"]), ("F02", "AX01"))
            self.assertEqual((by_code["HH3-A302"]["floor"], by_code["HH3-A302"]["axis"]), ("F03", "AX02"))
            self.assertEqual((by_code["HH3-A402"]["floor"], by_code["HH3-A402"]["axis"]), ("F04", "AX02"))
            self.assertAlmostEqual(by_code["HH3-A402"]["pick_aabb_m"][0][1], 15.0 + 3.3, delta=0.3)
            self.assertNotIn("unit_floor", json.dumps(bld))
            self.assertNotIn("unit_axis", json.dumps(bld))


if __name__ == "__main__":
    unittest.main()


class TestBuildingsLayoutLintIo(unittest.TestCase):
    def test_lint_output_expects_layout_floor_count_not_unit_floor_count(self):
        import lint_io

        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            out = os.path.join(tmp, "out")
            res = generate_bundle.generate_from_config(intake, out, lint_input=False)
            self.assertTrue(res["ok"], res.get("validation_report"))
            rep = lint_io.lint_output(out, input_path=intake, strict=True)
            codes = [e["code"] for e in rep.errors]
            self.assertNotIn("IO_FLOOR_COUNT_MISMATCH", codes)
            self.assertEqual(rep.errors, [], codes)
