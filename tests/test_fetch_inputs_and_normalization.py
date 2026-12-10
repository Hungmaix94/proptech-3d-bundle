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

import fetch_project_inputs as fpi


class TestFetchInputsAndNormalization(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-fetch-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_01_normalize_unit_code_and_canonical_key(self):
        self.assertEqual(fpi.normalize_unit_code("  hh3a-0501 "), "HH3A-0501")
        self.assertEqual(fpi.canonical_unit_key("HH3A-0501"), fpi.canonical_unit_key("HH3-A501"))
        self.assertEqual(fpi.canonical_unit_key("HH3A-0501"), "HH3A501")
        self.assertEqual(fpi.canonical_unit_key("lk1 - 01"), "LK101")

    def test_02_resolve_bh_code_and_unit_number(self):
        raw = [
            {"code": "BH00912", "unit_number": "HH3A-0501", "building_code": "HH3-A", "floor": "5", "axis": "01", "status": "available", "listed_price": 4500000000},
            {"code": "HH3-A502", "unit_number": "HH3-A502", "building_code": "HH3-A", "floor": "5", "axis": "02"},
        ]
        norm, dropped = fpi.normalize_units(raw, typology="highrise")
        self.assertEqual(len(dropped), 0)
        self.assertEqual(norm[0]["unit_code"], "HH3A-0501")
        self.assertEqual(norm[0]["erp_code"], "BH00912")
        self.assertEqual(norm[0]["canonical_key"], "HH3A501")
        self.assertNotIn("status", norm[0])
        self.assertNotIn("listed_price", norm[0])

    def test_03_filter_units_missing_building_floor_axis(self):
        raw = [
            {"code": "HH3A-0501", "building_code": "HH3-A", "floor": "5", "axis": "01"},
            {"code": "HH3A-0502", "building_code": "HH3-A", "floor": "", "axis": "02"},
            {"code": "HH3A-0503", "building_code": "", "floor": "5", "axis": "03"},
            {"code": "HH3A-0504", "building_code": "HH3-A", "floor": "5", "axis": None},
        ]
        norm, dropped = fpi.normalize_units(raw, typology="highrise")
        self.assertEqual(len(norm), 1)
        self.assertEqual(len(dropped), 3)

    def test_04_scrub_pii_and_live_keys(self):
        payload = {
            "slug": "lotus-towers",
            "contacts": [{"full_name": "Nguyen Van A", "phone": "0909123456", "email": "a@b.vn"}],
            "price": 5000000000,
            "status": "available",
            "available_count": 12,
        }
        cleaned = fpi.scrub_sensitive_fields(payload)
        self.assertNotIn("contacts", cleaned)
        self.assertNotIn("price", cleaned)
        self.assertNotIn("status", cleaned)
        self.assertNotIn("available_count", cleaned)
        self.assertEqual(cleaned["slug"], "lotus-towers")

    def test_05_build_intake_dir_from_mcp_fixtures(self):
        mcp_dir = os.path.join(self.tmp, "mcp")
        out_dir = os.path.join(self.tmp, "intake")
        os.makedirs(mcp_dir)
        for fn, obj in (
            ("project.json", {"slug": "demo-proj", "display_name": "Demo", "latitude": 21.0, "longitude": 105.8, "project_type": "high_rise", "contacts": [{"phone": "123"}]}),
            ("units.json", {"results": [{"code": "BH1", "unit_number": "TA-0101", "building_code": "TA", "floor": "1", "axis": "01", "price": 100}]}),
            ("buildings.json", [{"code": "TA", "name": "Toa A", "floors_above_ground": 10}]),
            ("osm.json", {"elements": [{"type": "way", "tags": {"building": "yes"}, "geometry": [{"lat": 21.002, "lon": 105.802}, {"lat": 21.0021, "lon": 105.802}, {"lat": 21.0021, "lon": 105.8021}]}]}),
        ):
            with open(os.path.join(mcp_dir, fn), "w", encoding="utf-8") as fh:
                json.dump(obj, fh)
        manifest = fpi.run_intake(slug="demo-proj", out_dir=out_dir, mcp_dir=mcp_dir, skip_osm=True)
        for fn in ("project.json", "units.json", "buildings.json", "map.json", "osm_context.json", "intake-manifest.json"):
            self.assertTrue(os.path.isfile(os.path.join(out_dir, fn)), f"Missing {fn}")
        self.assertEqual(manifest["unit_count"], 1)

    def test_06_lowrise_land_subdivision_name_and_code_prefix_zone_inference(self):
        raw = [
            {"code": "BH004862", "unit_number": "BT-1", "subdivision_name": "BT-1", "product_type": "land", "land_area": 168.0},
            {"code": "BH009048", "unit_number": "LK 01-01", "subdivision_name": "", "product_type": "other"},
            {"code": "BH009112", "unit_number": "SH 02-05", "subdivision_name": "SH 02", "product_type": "shophouse"},
        ]
        norm, dropped = fpi.normalize_units(raw, typology="lowrise")
        self.assertEqual(len(dropped), 0)
        self.assertEqual([u["zone"] for u in norm], ["BT", "LK01", "SH02"])
        self.assertEqual([u["kind"] for u in norm], ["villa", "townhouse", "shophouse"])

    def test_07_highrise_building_name_unit_axis_and_zero_padded_floor(self):
        bmap = {"168": "B", "Beta": "B"}
        raw = [
            {"code": "BH006907", "unit_number": "B0301", "building_id": 168, "building_name": "Beta", "floor": 3, "unit_axis": "A1"},
            {"code": "BH006908", "unit_number": "B0315", "building_id": 168, "building_name": "Beta", "floor": "03", "unit_axis": "A15"},
        ]
        norm, dropped = fpi.normalize_units(raw, typology="highrise", building_lookup=bmap)
        self.assertEqual(len(dropped), 0)
        self.assertEqual(norm[0]["building"], "B")
        self.assertEqual(norm[0]["floor"], "3")
        self.assertEqual(norm[1]["floor"], "3")
        self.assertEqual(norm[1]["axis"], "A15")

    def test_08_unwrap_three_key_api_envelope(self):
        from unittest import mock

        sample_resp = json.dumps({"success": True, "data": {"slug": "env-test", "latitude": 21.429572}, "error": None}).encode("utf-8")
        fake_cm = mock.MagicMock()
        fake_cm.__enter__.return_value = mock.MagicMock(read=lambda *a: sample_resp)
        with mock.patch("urllib.request.urlopen", return_value=fake_cm):
            with mock.patch("json.load", return_value={"success": True, "data": {"slug": "env-test", "latitude": 21.429572}, "error": None}):
                out = fpi._http_get_json("https://prod-api.corp.vn/public/projects/env-test/")
        self.assertEqual(out["slug"], "env-test")
        self.assertEqual(out["latitude"], 21.429572)

    def test_09_convert_osm_api_v06_nodes_and_ways_with_highway_tags(self):
        elements = [
            {"type": "node", "id": 1, "lat": 21.4305, "lon": 105.8662},
            {"type": "node", "id": 2, "lat": 21.4285, "lon": 105.8665},
            {"type": "way", "id": 10, "nodes": [1, 2], "tags": {"highway": "trunk", "name": "National Highway 3"}},
        ]
        ctx = fpi.convert_osm_elements(elements, 21.4295, 105.8661)
        self.assertEqual(len(ctx["roads"]), 1)
        self.assertEqual(ctx["roads"][0]["highway"], "trunk")
        self.assertEqual(ctx["roads"][0]["name"], "National Highway 3")
        self.assertEqual(ctx["roads"][0]["width_m"], 14.0)

    def test_10_convert_osm_waterway_ribbon_vs_closed_park_polygon(self):
        elements = [
            {"type": "node", "id": 1, "lat": 21.4300, "lon": 105.8620},
            {"type": "node", "id": 2, "lat": 21.4280, "lon": 105.8625},
            {"type": "way", "id": 11, "nodes": [1, 2], "tags": {"waterway": "drain"}},
            {"type": "node", "id": 3, "lat": 21.4310, "lon": 105.8650},
            {"type": "node", "id": 4, "lat": 21.4310, "lon": 105.8655},
            {"type": "node", "id": 5, "lat": 21.4306, "lon": 105.8655},
            {"type": "node", "id": 6, "lat": 21.4306, "lon": 105.8650},
            {"type": "way", "id": 12, "nodes": [3, 4, 5, 6, 3], "tags": {"leisure": "park"}},
        ]
        ctx = fpi.convert_osm_elements(elements, 21.4295, 105.8661)
        self.assertEqual(len(ctx["water"]), 1)
        self.assertIn("points_m", ctx["water"][0])
        self.assertNotIn("size_m", ctx["water"][0])
        self.assertEqual(len(ctx["park"]), 1)
        self.assertEqual(len(ctx["park"][0]["polygon_m"]), 4)
