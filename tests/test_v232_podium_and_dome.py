import math
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

from test_buildings_layout import _write_intake  # noqa: E402
from test_gate_return_ux_r2 import (  # noqa: E402
    _generate,
    _nodes_by_name,
    _patch_site_plan,
)
from test_v231_floorcut_and_facade import (  # noqa: E402
    _read_accessor_vec,
    _read_glb,
)


def _node_y_bounds(gltf: dict, node: dict) -> tuple[float, float]:
    mins, maxs = [], []
    ty = float((node.get("translation") or [0.0, 0.0, 0.0])[1])
    for prim in gltf["meshes"][node["mesh"]]["primitives"]:
        acc = gltf["accessors"][prim["attributes"]["POSITION"]]
        mins.append(float(acc["min"][1]) + ty)
        maxs.append(float(acc["max"][1]) + ty)
    return min(mins), max(maxs)


class TestV232PodiumGroundingAndGlassDome(unittest.TestCase):
    def test_highrise_podium_stays_grounded_when_shell_hidden(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            _patch_site_plan(
                intake,
                highrise_facade={
                    "ribbon_every_floors": 2,
                    "balcony_glass": True,
                    "piers": 4,
                    "crown_floors": 1,
                    "podium_canopy": True,
                    "podium_greenery": True,
                },
            )
            out = os.path.join(tmp, "out")
            _generate(intake, out)
            gltf, _ = _read_glb(os.path.join(out, "project.glb"))
            nodes = _nodes_by_name(gltf)

            self.assertIn(
                "DECOR__tower_podiums",
                nodes,
                "High-rise towers with F02 base_m > 0.5 must emit a dedicated always-visible DECOR__tower_podiums node",
            )
            podium = nodes["DECOR__tower_podiums"]
            pod_min_y, pod_max_y = _node_y_bounds(gltf, podium)
            self.assertLessEqual(pod_min_y, 0.05, f"Tower podium must rest on ground (y=0), got {pod_min_y:.2f}")
            self.assertGreaterEqual(pod_max_y, 8.39, f"Tower podium must reach F02 base_m=8.4, got {pod_max_y:.2f}")

            shell = nodes["BLDG__HH3-A__SHELL"]
            shell_min_y, _ = _node_y_bounds(gltf, shell)
            self.assertGreaterEqual(
                shell_min_y,
                8.0,
                f"BLDG__HH3-A__SHELL shaft must start cleanly at podium top (~8.4m), got {shell_min_y:.2f}",
            )

    def test_glass_dome_ribs_hug_hemisphere_without_spikes(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            w, d, h = 20.0, 20.0, 7.6
            r = max(5.0, min(w, d) * 0.48)
            dh = max(6.2, float(h))
            _patch_site_plan(
                intake,
                amenities=[
                    {
                        "key": "crystal-dome",
                        "label": "Vom kinh",
                        "kind": "park-plaza",
                        "style": "glass-dome",
                        "position_m": [0.0, 0.0, 0.0],
                        "size_m": [w, d, h],
                    }
                ],
            )
            out = os.path.join(tmp, "out")
            _generate(intake, out)
            gltf, binary = _read_glb(os.path.join(out, "project.glb"))
            amenities = _nodes_by_name(gltf)["DECOR__amenities"]
            max_rho_all = 0.0
            max_rho_above = 0.0
            max_y = 0.0
            max_ellip = 0.0
            for prim in gltf["meshes"][amenities["mesh"]]["primitives"]:
                for x, y, z in _read_accessor_vec(gltf, binary, prim["attributes"]["POSITION"], 3):
                    rho = math.hypot(x, z)
                    max_rho_all = max(max_rho_all, rho)
                    max_y = max(max_y, y)
                    if y > 0.65:
                        max_rho_above = max(max_rho_above, rho)
                        ey = max(0.0, y - 0.32)
                        ellip = math.hypot(rho / r, ey / dh)
                        max_ellip = max(max_ellip, ellip)
            self.assertLessEqual(max_rho_all, r * 1.15, f"Plinth exceeds r*1.15: {max_rho_all:.2f} vs {r * 1.15:.2f}")
            self.assertLessEqual(max_rho_above, r * 1.04, f"Dome rib protrudes radially: {max_rho_above:.2f} vs {r * 1.04:.2f}")
            self.assertLessEqual(max_y, dh + 0.65, f"Dome apex exceeds dh+0.65: {max_y:.2f} vs {dh + 0.65:.2f}")
            self.assertLessEqual(
                max_ellip,
                1.08,
                f"Dome rib spikes outside hemisphere ellipse (max normalized radius={max_ellip:.3f})",
            )


if __name__ == "__main__":
    unittest.main()
