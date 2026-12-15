import math
import os
import struct
import sys
import tempfile
import unittest

SKILL_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPTS_DIR = os.path.join(SKILL_DIR, "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import validate_bundle as vb
import vertex_ao


def _box_gltf(boxes: list[tuple[str, float, float, float, float, float, float]]) -> tuple[dict, bytes]:
    gb = vb.GlbBuilder()
    mat = gb.material([1.0, 1.0, 1.0, 1.0])
    for name, cx, cy, cz, w, h, d in boxes:
        gb.node(name, boxes=[(cx, cy, cz, w, h, d)], material=mat)
    with tempfile.TemporaryDirectory(prefix="test-ao-") as tmp:
        path = os.path.join(tmp, "project.glb")
        gb.write(path)
        gltf, binary, _ = vb.read_glb(path)
    return gltf, binary


def _color0(gltf: dict, binary: bytes, node_name: str) -> list[tuple[int, int, int, int]] | None:
    node = next(n for n in gltf["nodes"] if n.get("name") == node_name)
    prim = gltf["meshes"][node["mesh"]]["primitives"][0]
    if "COLOR_0" not in prim["attributes"]:
        return None
    acc = gltf["accessors"][prim["attributes"]["COLOR_0"]]
    assert acc["componentType"] == 5121 and acc["type"] == "VEC4" and acc.get("normalized") is True
    bv = gltf["bufferViews"][acc["bufferView"]]
    off = bv.get("byteOffset", 0)
    return [struct.unpack_from("<BBBB", binary, off + 4 * i) for i in range(acc["count"])]


class TestVertexAo(unittest.TestCase):
    def test_zero_height_and_zero_strength(self):
        gltf, binary = _box_gltf([
            ("BLDG__T1__SHELL", 0.0, 10.0, 0.0, 20.0, 20.0, 20.0),
            ("ZONE__LK01__MASS", 40.0, 0.0, 0.0, 10.0, 0.0, 10.0),
            ("UNIT__A01", 0.0, 3.0, 0.0, 5.0, 0.1, 5.0),
        ])
        gltf2, binary2, stats = vertex_ao.apply_vertex_ao(gltf, binary, strength=0.0)
        self.assertIn("ZONE__LK01__MASS", stats["degenerate"])
        colors = _color0(gltf2, binary2, "BLDG__T1__SHELL")
        self.assertIsNotNone(colors)
        self.assertTrue(all(c == (255, 255, 255, 255) for c in colors))
        self.assertIsNone(_color0(gltf2, binary2, "UNIT__A01"))
        self.assertIsNone(_color0(gltf2, binary2, "ZONE__LK01__MASS"))
        ao = vertex_ao.compute_vertex_ao([(0.0, 0.0, 0.0)], [(0.0, 1.0, 0.0)], [], strength=0.0)
        self.assertEqual(ao, [1.0])
        self.assertFalse(any(math.isnan(v) for v in ao))

    def test_quantize(self):
        self.assertEqual(vertex_ao.quantize_ao(0.5004), 128)
        self.assertEqual(vertex_ao.quantize_ao(0.4996), 127)
        self.assertEqual(vertex_ao.quantize_ao(-0.2), 0)
        self.assertEqual(vertex_ao.quantize_ao(1.7), 255)
        self.assertEqual(vertex_ao.quantize_ao(float("nan")), 255)

    def test_base_darker_than_roof_and_deterministic(self):
        boxes = [("BLDG__T1__SHELL", 0.0, 15.0, 0.0, 20.0, 30.0, 20.0), ("DECOR__pad", 0.0, 0.5, 0.0, 60.0, 1.0, 60.0)]
        gltf, binary = _box_gltf(boxes)
        g1, b1, _ = vertex_ao.apply_vertex_ao(gltf, binary, strength=1.0)
        g2, b2, _ = vertex_ao.apply_vertex_ao(*_box_gltf(boxes), strength=1.0)
        self.assertEqual(b1, b2)
        node = next(n for n in g1["nodes"] if n["name"] == "BLDG__T1__SHELL")
        prim = g1["meshes"][node["mesh"]]["primitives"][0]
        pos = vb._read_positions(g1, b1, prim["attributes"]["POSITION"])
        colors = _color0(g1, b1, "BLDG__T1__SHELL")
        base = [c[0] for p, c in zip(pos, colors) if p[1] < 0.5]
        roof = [c[0] for p, c in zip(pos, colors) if p[1] > 29.5]
        self.assertTrue(base and roof)
        self.assertLess(sum(base) / len(base), 0.85 * (sum(roof) / len(roof)))
        self.assertEqual(len(vertex_ao.hemisphere_directions(16)), 16)
        self.assertEqual(vertex_ao.hemisphere_directions(16), vertex_ao.hemisphere_directions(16))

    def test_ao_multiplies_into_existing_color0_tint(self):
        gltf, binary = _box_gltf([("DECOR__trees", 0.0, 2.0, 0.0, 4.0, 4.0, 4.0), ("DECOR__pad", 0.0, 0.5, 0.0, 60.0, 1.0, 60.0)])
        node = next(n for n in gltf["nodes"] if n["name"] == "DECOR__trees")
        prim = gltf["meshes"][node["mesh"]]["primitives"][0]
        count = gltf["accessors"][prim["attributes"]["POSITION"]]["count"]
        tint = b"".join(struct.pack("<BBBB", 200, 60, 20, 255) for _ in range(count))
        binary = bytes(binary) + b"\x00" * ((4 - len(binary) % 4) % 4)
        gltf["bufferViews"].append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(tint), "target": 34962})
        binary += tint
        gltf["accessors"].append({"bufferView": len(gltf["bufferViews"]) - 1, "componentType": 5121, "normalized": True, "count": count, "type": "VEC4"})
        prim["attributes"]["COLOR_0"] = len(gltf["accessors"]) - 1
        gltf["buffers"] = [{"byteLength": len(binary)}]
        g2, b2, stats = vertex_ao.apply_vertex_ao(gltf, binary, strength=1.0)
        colors = _color0(g2, b2, "DECOR__trees")
        self.assertIn("DECOR__trees", stats["nodes"])
        for r, g, b, a in colors:
            self.assertEqual(a, 255)
            self.assertLessEqual(r, 200)
            self.assertLessEqual(g, 60)
            self.assertLessEqual(b, 20)
            self.assertGreaterEqual(r, g)
            self.assertGreaterEqual(g, b)
            if r:
                self.assertGreater(r, g)
        self.assertTrue(any(r < 200 for r, _, _, _ in colors))
        self.assertEqual(stats["tinted_nodes"], ["DECOR__trees"])


if __name__ == "__main__":
    unittest.main()
