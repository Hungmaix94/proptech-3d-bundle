import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import generate_bundle  # noqa: E402

SQUARE = [(-6.0, -4.0), (6.0, -4.0), (6.0, 4.0), (-6.0, 4.0)]


def _winding_mismatches(mesh_data) -> list[tuple[int, float]]:
    positions, normals, _uvs, indices = mesh_data[:4]
    bad = []
    for k in range(0, len(indices) - 2, 3):
        a, b, c = (positions[indices[k + j]] for j in range(3))
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        gx, gy, gz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        n = normals[indices[k]]
        dot = gx * n[0] + gy * n[1] + gz * n[2]
        if dot <= 0:
            bad.append((k // 3, dot))
    return bad


class TestFrontFaceWindingMatchesNormals(unittest.TestCase):
    def test_polygon_prism_side_faces_wind_outward_for_ccw_footprint(self):
        gb = generate_bundle.RichGlbBuilder()
        poly = generate_bundle._ensure_ccw_xz(SQUARE)
        bad = _winding_mismatches(gb.polygon_prism_to_mesh_data(poly, 1.8, 30.0, uv_scale=(4.0, 5.0)))
        self.assertEqual(bad, [])

    def test_polygon_prism_side_faces_wind_outward_for_cw_input_footprint(self):
        gb = generate_bundle.RichGlbBuilder()
        bad = _winding_mismatches(gb.polygon_prism_to_mesh_data(list(reversed(SQUARE)), 0.0, 12.0))
        self.assertEqual(bad, [])

    def test_polygon_prism_caps_wind_up_and_down(self):
        gb = generate_bundle.RichGlbBuilder()
        poly = generate_bundle._ensure_ccw_xz(SQUARE)
        data = gb.polygon_prism_to_mesh_data(poly, 0.0, 3.0)
        positions, normals, _uvs, indices = data[:4]
        cap_tris = [k // 3 for k in range(0, len(indices), 3) if abs(normals[indices[k]][1]) > 0.5]
        self.assertGreaterEqual(len(cap_tris), 4)
        bad = {t for t, _ in _winding_mismatches(data)}
        self.assertEqual(sorted(bad & set(cap_tris)), [])

    def test_boxes_wind_outward(self):
        gb = generate_bundle.RichGlbBuilder()
        self.assertEqual(_winding_mismatches(gb.boxes_to_mesh_data([(0.0, 2.0, 0.0, 4.0, 4.0, 2.0, 0.0), (10.0, 1.0, 3.0, 1.0, 2.0, 1.0, 35.0)])), [])
        self.assertEqual(_winding_mismatches(gb.boxes_uv_rect_to_mesh_data([(0.0, 2.0, 0.0, 4.0, 4.0, 2.0, 20.0)], generate_bundle.UV_STONE_TRIM)), [])


if __name__ == "__main__":
    unittest.main()
