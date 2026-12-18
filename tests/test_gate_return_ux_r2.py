import json
import os
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import generate_bundle  # noqa: E402
from test_buildings_layout import _write_intake  # noqa: E402

GROUND_UV = [[-60.0, -50.0], [60.0, -50.0], [60.0, 50.0], [-60.0, 50.0]]
TOWER_TOP_M = 18.3 + 3.3


def _read_glb_json(path: str) -> dict:
    with open(path, "rb") as fh:
        blob = fh.read()
    json_len = struct.unpack_from("<I", blob, 12)[0]
    return json.loads(blob[20:20 + json_len])


def _nodes_by_name(gltf: dict) -> dict:
    return {n.get("name"): n for n in gltf.get("nodes", [])}


def _node_bbox(gltf: dict, node: dict) -> tuple[list, list]:
    mesh = gltf["meshes"][node["mesh"]]
    mins, maxs = [1e9] * 3, [-1e9] * 3
    for prim in mesh["primitives"]:
        acc = gltf["accessors"][prim["attributes"]["POSITION"]]
        for i in range(3):
            mins[i] = min(mins[i], acc["min"][i])
            maxs[i] = max(maxs[i], acc["max"][i])
    tr = node.get("translation", [0.0, 0.0, 0.0])
    return [mins[i] + tr[i] for i in range(3)], [maxs[i] + tr[i] for i in range(3)]


def _node_triangles(gltf: dict, node: dict) -> int:
    mesh = gltf["meshes"][node["mesh"]]
    return sum(gltf["accessors"][p["indices"]]["count"] // 3 for p in mesh["primitives"] if "indices" in p)


def _prim_alpha_modes(gltf: dict, node: dict) -> list[str]:
    mesh = gltf["meshes"][node["mesh"]]
    return [gltf["materials"][p["material"]].get("alphaMode", "OPAQUE") for p in mesh["primitives"] if "material" in p]


def _parent_name(gltf: dict, node_name: str) -> str | None:
    for n in gltf.get("nodes", []):
        for c in n.get("children", []):
            if gltf["nodes"][c].get("name") == node_name:
                return n.get("name")
    return None


def _write_ground_png(intake: str) -> str:
    media = os.path.join(intake, "media")
    os.makedirs(media, exist_ok=True)
    png_path = os.path.join(media, "ground_plan_clean.png")
    with open(png_path, "wb") as fh:
        fh.write(generate_bundle.make_clean_png(96, 80, "ground"))
    return "media/ground_plan_clean.png"


def _patch_site_plan(intake: str, **extra) -> None:
    sp_path = os.path.join(intake, "site_plan.json")
    with open(sp_path, encoding="utf-8") as fh:
        site_plan = json.load(fh)
    layout_patch = extra.pop("buildings_layout_patch", None)
    if layout_patch:
        site_plan["buildings_layout"]["HH3-A"].update(layout_patch)
    site_plan.update(extra)
    with open(sp_path, "w", encoding="utf-8") as fh:
        json.dump(site_plan, fh)


def _generate(intake: str, out: str) -> dict:
    res = generate_bundle.generate_from_config(intake, out, lint_input=False)
    assert res["ok"], res.get("validation_report")
    return _read_glb_json(os.path.join(out, "project.glb"))


class TestF1HighriseFacadeDetail(unittest.TestCase):
    def test_f1_highrise_facade_builds_ribbon_ledge_balcony_glass_and_rooftop_node(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            _patch_site_plan(
                intake,
                highrise_facade={"ribbon_every_floors": 2, "balcony_glass": True, "piers": 4, "crown_floors": 1, "mast_m": 6.0},
                buildings_layout_patch={"rooftop": {"garden": True, "pergola": True, "solar": True, "trees": 4, "water": True}},
            )
            gltf = _generate(intake, os.path.join(tmp, "out"))
            nodes = _nodes_by_name(gltf)
            shell = nodes["BLDG__HH3-A__SHELL"]
            modes = _prim_alpha_modes(gltf, shell)
            self.assertGreaterEqual(len(modes), 3, modes)
            self.assertIn("BLEND", modes)
            shell_min, shell_max = _node_bbox(gltf, shell)
            self.assertGreater(shell_max[1], TOWER_TOP_M + 3.0)
            podium = nodes.get("DECOR__tower_podiums")
            total_tower_tris = _node_triangles(gltf, shell) + (_node_triangles(gltf, podium) if podium else 0)
            self.assertGreater(total_tower_tris, 1100)

            self.assertIn("DECOR__rooftop_HH3-A", nodes)
            roof = nodes["DECOR__rooftop_HH3-A"]
            self.assertEqual(_parent_name(gltf, "DECOR__rooftop_HH3-A"), "BLDG__HH3-A")
            self.assertGreater(_node_triangles(gltf, roof), 60)
            roof_min, roof_max = _node_bbox(gltf, roof)
            self.assertGreaterEqual(roof_min[1], TOWER_TOP_M - 0.1)
            self.assertGreaterEqual(roof_min[0], -12.5)
            self.assertLessEqual(roof_max[0], 12.5)
            self.assertGreaterEqual(roof_min[2], -10.5)
            self.assertLessEqual(roof_max[2], 10.5)

    def test_f1_without_highrise_facade_keeps_single_shell_primitive_and_no_rooftop(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            gltf = _generate(intake, os.path.join(tmp, "out"))
            nodes = _nodes_by_name(gltf)
            self.assertNotIn("DECOR__rooftop_HH3-A", nodes)
            self.assertEqual(len(_prim_alpha_modes(gltf, nodes["BLDG__HH3-A__SHELL"])), 1)


class TestF1PodiumBlocksAndLowriseRows(unittest.TestCase):
    def test_f1_podium_blocks_build_decor_podium_base_with_glass_blend_and_stone_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            _patch_site_plan(
                intake,
                podium_blocks_m=[
                    {"key": "P1", "label": "Toa thap P1", "center_m": [60.0, 10.0], "size_m": [30.0, 34.0, 95.7], "yaw_deg": -8.0},
                    {"key": "P2", "label": "Toa thap P2", "center_m": [60.0, 60.0], "size_m": [28.0, 40.0, 88.0]},
                ],
            )
            gltf = _generate(intake, os.path.join(tmp, "out"))
            nodes = _nodes_by_name(gltf)
            self.assertIn("DECOR__podium_base", nodes)
            pod = nodes["DECOR__podium_base"]
            modes = _prim_alpha_modes(gltf, pod)
            self.assertIn("BLEND", modes)
            self.assertIn("OPAQUE", modes)
            pod_min, pod_max = _node_bbox(gltf, pod)
            self.assertAlmostEqual(pod_max[1], 95.7, delta=1.5)
            self.assertGreater(pod_min[0], 60.0 - 30.0)
            self.assertLess(pod_max[0], 60.0 + 30.0)
            self.assertLess(pod_min[2], 10.0)
            self.assertGreater(pod_max[2], 60.0)

    def test_f1_decor_buildings_bars_build_lowrise_rows_without_decor_houses(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            _patch_site_plan(
                intake,
                contiguous_rows=True,
                decor_buildings_m=[[-45.0, 0.0, 0.0, 51.6, 14.4, 16.6, 0.0], [-45.0, 0.0, 24.0, 51.6, 14.4, 16.6, 0.0]],
            )
            gltf = _generate(intake, os.path.join(tmp, "out"))
            nodes = _nodes_by_name(gltf)
            self.assertIn("DECOR__site_mass", nodes)
            mass = nodes["DECOR__site_mass"]
            self.assertGreater(_node_triangles(gltf, mass), 800)
            mass_min, mass_max = _node_bbox(gltf, mass)
            self.assertGreater(mass_max[1], 14.4 + 2.0)
            self.assertLess(mass_max[0], -10.0)


class TestF2GroundPlanKeepsFootprintTight(unittest.TestCase):
    def test_f2_ground_plan_image_suppresses_default_cross_road_and_keeps_bbox_inside_ground(self):
        with tempfile.TemporaryDirectory() as tmp:
            intake = _write_intake(tmp)
            ground_rel = _write_ground_png(intake)
            _patch_site_plan(intake, ground_plan_image=ground_rel, ground_uv_corners_m=GROUND_UV)
            gltf = _generate(intake, os.path.join(tmp, "out"))
            nodes = _nodes_by_name(gltf)
            if "DECOR__internal_road" in nodes:
                r_min, r_max = _node_bbox(gltf, nodes["DECOR__internal_road"])
                self.assertGreaterEqual(r_min[0], GROUND_UV[0][0] - 0.5)
                self.assertLessEqual(r_max[0], GROUND_UV[1][0] + 0.5)
                self.assertGreaterEqual(r_min[2], GROUND_UV[0][1] - 0.5)
                self.assertLessEqual(r_max[2], GROUND_UV[2][1] + 0.5)
            for name, node in nodes.items():
                if "mesh" not in node or name.startswith(("UNIT__", "FLOOR__")):
                    continue
                n_min, n_max = _node_bbox(gltf, node)
                self.assertGreaterEqual(n_min[0], GROUND_UV[0][0] - 0.5, name)
                self.assertLessEqual(n_max[0], GROUND_UV[1][0] + 0.5, name)
                self.assertGreaterEqual(n_min[2], GROUND_UV[0][1] - 0.5, name)
                self.assertLessEqual(n_max[2], GROUND_UV[2][1] + 0.5, name)


if __name__ == "__main__":
    unittest.main()
