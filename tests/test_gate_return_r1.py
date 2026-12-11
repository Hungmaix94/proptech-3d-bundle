import json
import math
import os
import shutil
import sys
import tempfile
import unittest

SKILL_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPTS_DIR = os.path.join(SKILL_DIR, "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import generate_bundle
import lint_io_selfcheck
import material_recipes
import validate_bundle as vb

BEIGE_STYLE = {
    "wall_rgb": [230, 225, 216],
    "trim_rgb": [240, 236, 229],
    "ground_floor_rgb": [234, 224, 206],
    "window_rgb": [54, 80, 106],
    "mullion_rgb": [214, 206, 190],
    "frame_rgb": [124, 88, 59],
}


def _decode(png: bytes) -> tuple[int, int, list[tuple[int, int, int]]]:
    w, h, ch, data = vb.png_decode_rgb(png)
    px = [(data[i], data[i + 1], data[i + 2]) for i in range(0, len(data), ch)]
    return w, h, px


def _mean(px: list[tuple[int, int, int]]) -> tuple[float, float, float]:
    n = float(len(px))
    return (sum(p[0] for p in px) / n, sum(p[1] for p in px) / n, sum(p[2] for p in px) / n)


def _dist(a, b) -> float:
    return math.sqrt(sum((float(x) - float(y)) ** 2 for x, y in zip(a, b)))


def _near(px: tuple[int, int, int], target, tol: int = 10) -> bool:
    return all(abs(int(a) - int(b)) <= tol for a, b in zip(px, target))


class TestGateReturnR1(unittest.TestCase):
    def test_facade_beige_stone_dominant_with_frames(self):
        png = generate_bundle.make_clean_png(1024, 1024, "facade", arch_style=BEIGE_STYLE, facade_bays=4, facade_floors=4)
        w, h, px = _decode(png)
        inner = [p for y in range(8, h - 8) for p in px[y * w + 8: y * w + w - 8]]
        mean = _mean(inner)
        self.assertGreaterEqual(mean[0], mean[2])
        self.assertLess(_dist(mean, BEIGE_STYLE["wall_rgb"]), _dist(mean, BEIGE_STYLE["window_rgb"]))
        total = float(len(inner))
        stone = sum(1 for p in inner if _near(p, BEIGE_STYLE["wall_rgb"]) or _near(p, BEIGE_STYLE["trim_rgb"]) or _near(p, BEIGE_STYLE["ground_floor_rgb"]))
        glass = sum(1 for p in inner if p[2] > p[0] + 10 and p[2] >= p[1])
        frame = sum(1 for p in inner if _near(p, BEIGE_STYLE["frame_rgb"], 14))
        mullion = sum(1 for p in inner if _near(p, BEIGE_STYLE["mullion_rgb"], 6))
        self.assertGreaterEqual(stone / total, 0.45)
        self.assertLessEqual(glass / total, 0.40)
        self.assertGreaterEqual(glass / total, 0.12)
        self.assertGreaterEqual(frame / total, 0.02)
        self.assertGreaterEqual(mullion / total, 0.01)
        glass_rows = [y for y in range(8, h - 8) if sum(1 for p in px[y * w + 8: y * w + w - 8] if p[2] > p[0] + 10) > (w - 16) * 0.3]
        self.assertTrue(glass_rows)
        islands = 0
        for y in glass_rows:
            row = px[y * w: y * w + w]
            is_glass = [p[2] > p[0] + 10 for p in row]
            for x in range(8, w - 8):
                if not _near(row[x], BEIGE_STYLE["wall_rgb"]):
                    continue
                left = any(is_glass[k] for k in range(max(0, x - 6), x))
                right = any(is_glass[k] for k in range(x + 1, min(w, x + 7)))
                if left and right:
                    islands += 1
        self.assertLessEqual(islands / float(len(glass_rows) * (w - 16)), 0.02)
        distinct = len(set(inner))
        self.assertGreaterEqual(distinct, 24)

    def test_ground_png_rgb_embedded_as_jpeg_and_rgba_kept(self):
        tmp = tempfile.mkdtemp(prefix="test-gate-r1-")
        try:
            rgb_png = os.path.join(tmp, "ground-rgb.png")
            with open(rgb_png, "wb") as fh:
                fh.write(generate_bundle.make_clean_png(256, 256, "ground"))
            cfg = lint_io_selfcheck.good_highrise_cfg()
            cfg["ground_plan_image"] = rgb_png
            cfg_path = os.path.join(tmp, "cfg.json")
            with open(cfg_path, "w", encoding="utf-8") as fh:
                json.dump(cfg, fh)
            out = os.path.join(tmp, "out-rgb")
            res = generate_bundle.generate_from_config(cfg_path, out, lint_input=False)
            self.assertEqual(res["validation_report"]["errors"], [])
            self.assertFalse([wn for wn in res["validation_report"]["warnings"] if wn["code"] == "GROUND_IMAGE_UNCHECKED"])
            gltf, binary, _ = vb.read_glb(os.path.join(out, "project.glb"))
            ground = next(n for n in gltf["nodes"] if n.get("name") == "DECOR__ground")
            prim = gltf["meshes"][ground["mesh"]]["primitives"][0]
            tex = gltf["materials"][prim["material"]]["pbrMetallicRoughness"]["baseColorTexture"]["index"]
            img = gltf["images"][gltf["textures"][tex]["source"]]
            self.assertEqual(img["mimeType"], "image/jpeg")
            bv = gltf["bufferViews"][img["bufferView"]]
            blob = binary[bv.get("byteOffset", 0): bv.get("byteOffset", 0) + bv["byteLength"]]
            info = material_recipes.jpeg_info(blob)
            self.assertEqual(info["subsampling"], "4:4:4")
            self.assertGreaterEqual(info["quality"], 90)
            decoded = material_recipes.decode_jpeg_rgb(blob)
            self.assertEqual((decoded[0], decoded[1]), (256, 256))

            rgba_png = os.path.join(tmp, "ground-rgba.png")
            w, h, ch, data = vb.png_decode_rgb(generate_bundle.make_clean_png(64, 64, "ground"))
            rgba = bytearray()
            for i in range(0, len(data), 3):
                rgba += data[i: i + 3] + (b"\x00" if i < 64 * 3 * 4 else b"\xff")
            with open(rgba_png, "wb") as fh:
                fh.write(material_recipes.encode_png(w, h, bytes(rgba), 4))
            cfg["ground_plan_image"] = rgba_png
            with open(cfg_path, "w", encoding="utf-8") as fh:
                json.dump(cfg, fh)
            out2 = os.path.join(tmp, "out-rgba")
            generate_bundle.generate_from_config(cfg_path, out2, lint_input=False)
            gltf2, _, _ = vb.read_glb(os.path.join(out2, "project.glb"))
            ground2 = next(n for n in gltf2["nodes"] if n.get("name") == "DECOR__ground")
            prim2 = gltf2["meshes"][ground2["mesh"]]["primitives"][0]
            tex2 = gltf2["materials"][prim2["material"]]["pbrMetallicRoughness"]["baseColorTexture"]["index"]
            self.assertEqual(gltf2["images"][gltf2["textures"][tex2]["source"]]["mimeType"], "image/png")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
