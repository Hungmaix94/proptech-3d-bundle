import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import generate_bundle  # noqa: E402
from test_buildings_layout import _write_intake  # noqa: E402

PARCEL = [[-122.44, -92.99], [196.65, -92.99], [196.65, 98.3], [59.45, 156.9], [-122.44, 131.47]]
GROUND_UV = [[-131.48, -99.87], [211.72, -99.87], [211.72, 172.85], [-131.48, 172.85]]


class TestGroundCornersFollowGroundUv(unittest.TestCase):
    def test_map_base_ground_corners_match_decor_ground_when_ground_uv_corners_given(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            sp_path = os.path.join(intake, "site_plan.json")
            with open(sp_path, encoding="utf-8") as fh:
                site_plan = json.load(fh)
            site_plan["parcel_polygon_m"] = PARCEL
            site_plan["ground_uv_corners_m"] = GROUND_UV
            with open(sp_path, "w", encoding="utf-8") as fh:
                json.dump(site_plan, fh)
            out = os.path.join(tmp, "out")
            res = generate_bundle.generate_from_config(intake, out, lint_input=False)
            codes = [e.get("code") for e in (res.get("validation_report") or {}).get("errors", [])]
            self.assertNotIn("MAP_BASE_GROUND_CORNERS_MISMATCH", codes)
            self.assertTrue(res["ok"], res.get("validation_report"))
            with open(os.path.join(out, "behavior.json"), encoding="utf-8") as fh:
                behavior = json.load(fh)
            origin = {"lat": 20.986, "lng": 105.839}
            expected_nw = generate_bundle.xz_to_lnglat(-131.48, -99.87, origin)
            got_nw = behavior["map_base"]["ground_corners_lnglat"][0]
            self.assertAlmostEqual(got_nw[0], expected_nw[0], places=6)
            self.assertAlmostEqual(got_nw[1], expected_nw[1], places=6)


if __name__ == "__main__":
    unittest.main()
