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

import generate_bundle
import lint_io_selfcheck
import material_recipes
import validate_bundle as vb

EXAMPLE_HIGHRISE = os.path.join(SKILL_DIR, "references", "example-highrise")
TWELVE_MB = 12 * 1024 * 1024


def _bundle_bytes_with_project_size(bundle_dir: str, target_bytes: int) -> None:
    path = os.path.join(bundle_dir, "project.glb")
    gltf, binary, _ = vb.read_glb(path)
    base = len(binary)
    pad = 0
    for _ in range(8):
        vb.write_glb(path, gltf, binary[:base] + b"\x00" * pad)
        size = os.path.getsize(path)
        if size == target_bytes:
            break
        pad += target_bytes - size
    assert os.path.getsize(path) == target_bytes
    vb._refresh_assets(bundle_dir)


class TestValidateLimits(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-limits-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _example(self, name: str) -> str:
        dst = os.path.join(self.tmp, name)
        shutil.copytree(EXAMPLE_HIGHRISE, dst)
        return dst

    def _mutate(self, bundle_dir: str, fn) -> vb.Report:
        bp = os.path.join(bundle_dir, "behavior.json")
        with open(bp, encoding="utf-8") as fh:
            b = json.load(fh)
        fn(b)
        with open(bp, "w", encoding="utf-8") as fh:
            json.dump(b, fh, ensure_ascii=False, indent=2)
        return vb.validate_bundle(bp)

    def test_big_project_and_exposure(self):
        self.assertEqual(vb.BUDGET["project"]["bytes"], TWELVE_MB)
        self.assertEqual(vb.BUDGET["draw_calls"], 50)
        self.assertEqual(vb.ALLOWED_EXTENSIONS, set())
        rep = self._mutate(self._example("exp-huge"), lambda b: b.__setitem__("render_style", {"exposure": 1e9}))
        self.assertIn("SCHEMA", " ".join(rep.codes()))
        rep = self._mutate(self._example("fog-neg"), lambda b: b.__setitem__("render_style", {"fog_density": -1}))
        self.assertTrue(rep.errors)
        rep = self._mutate(self._example("rs-ok"), lambda b: b.__setitem__("render_style", {
            "exposure": 1.2, "env_intensity": 1.0, "sky_preset": "day", "ao_strength": 0.8, "fog_density": 0.004, "sun_color_temp_k": 5600}))
        self.assertEqual(rep.errors, [])
        rep = self._mutate(self._example("rs-none"), lambda b: b.pop("render_style", None))
        self.assertEqual(rep.errors, [])
        headroom = rep.measurements["total"]["draw_calls_headroom"]
        self.assertEqual(headroom, 50 - rep.measurements["total"]["draw_calls_visible"])
        self.assertFalse([f for f in rep.warnings if "DRAW" in f["code"]])
        with open(os.path.join(SKILL_DIR, "references", "behavior-schema.json"), encoding="utf-8") as fh:
            schema = json.load(fh)
        rs = schema["properties"]["render_style"]["properties"]
        self.assertEqual((rs["fog_density"]["minimum"], rs["fog_density"]["maximum"]), (0, 0.02))
        self.assertEqual((rs["exposure"]["minimum"], rs["exposure"]["maximum"]), (0.2, 3))
        self.assertIn("dựng", rs["ao_strength"]["description"])

    def test_exact_12mb(self):
        d = self._example("exact")
        _bundle_bytes_with_project_size(d, TWELVE_MB)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertNotIn("BUDGET_BYTES", rep.codes())
        d2 = self._example("plus-one")
        _bundle_bytes_with_project_size(d2, TWELVE_MB + 4)
        rep2 = vb.validate_bundle(os.path.join(d2, "behavior.json"))
        self.assertIn("BUDGET_BYTES", rep2.codes())

    def test_texel_density_and_docs(self):
        cfg_path = os.path.join(self.tmp, "cfg.json")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(lint_io_selfcheck.good_highrise_cfg(), fh)
        out = os.path.join(self.tmp, "gen")
        res = generate_bundle.generate_from_config(cfg_path, out)
        self.assertTrue(res["ok"], res["validation_report"])
        density = res["validation_report"]["measurements"]["project"]["texel_density_px_per_m"]
        self.assertTrue(density)
        for name, value in density.items():
            self.assertTrue(name.endswith("__SHELL"))
            self.assertGreaterEqual(value, 64)
        rep = res["build_report"]
        self.assertNotIn("context_bytes", rep)
        self.assertEqual(rep["measurements"]["context"]["bytes"], os.path.getsize(os.path.join(out, "context.glb")))
        for rel in ("SKILL.md", "references/validation-checklist.md", "references/glb-conventions.md"):
            with open(os.path.join(SKILL_DIR, rel), encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("12 MB", text.replace("12MB", "12 MB"), rel)
            self.assertNotIn("8 MB", text.replace("8MB", "8 MB"), rel)
        with open(os.path.join(SKILL_DIR, "references", "glb-conventions.md"), encoding="utf-8") as fh:
            conv = fh.read()
        self.assertNotIn("`mid`", conv)
        self.assertNotIn("GTAO", conv.split("## Roadmap")[0] if "## Roadmap" in conv else conv)
        self.assertTrue(os.path.isfile(os.path.join(SKILL_DIR, "references", "photoreal-material-recipes.md")))

    def test_normal_without_tangent_and_image_budget(self):
        self.assertEqual(vb.BUDGET["image_total_bytes"], int(1.5 * 1024 * 1024))
        d = self._example("no-tangent")
        path = os.path.join(d, "project.glb")
        gltf, binary, _ = vb.read_glb(path)
        stripped = 0
        for mesh in gltf["meshes"]:
            for prim in mesh["primitives"]:
                if "normalTexture" in gltf["materials"][prim["material"]] and "TANGENT" in prim["attributes"]:
                    prim["attributes"].pop("TANGENT")
                    stripped += 1
        self.assertGreaterEqual(stripped, 1)
        vb.write_glb(path, gltf, binary)
        vb._refresh_assets(d)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("GLB_NORMAL_WITHOUT_TANGENT", [f["code"] for f in rep.errors])
        clean = vb.validate_bundle(os.path.join(self._example("clean"), "behavior.json"))
        self.assertNotIn("GLB_NORMAL_WITHOUT_TANGENT", clean.codes())
        d2 = self._example("big-image")
        path2 = os.path.join(d2, "project.glb")
        gltf2, binary2, _ = vb.read_glb(path2)
        big = material_recipes.encode_png(1024, 1024, bytes(os.urandom(1024 * 1024 * 3)), 3)
        self.assertGreater(len(big), vb.BUDGET["image_total_bytes"])
        while len(binary2) % 4:
            binary2 += b"\x00"
        gltf2["bufferViews"].append({"buffer": 0, "byteOffset": len(binary2), "byteLength": len(big)})
        binary2 += big
        gltf2["buffers"] = [{"byteLength": len(binary2)}]
        gltf2["images"].append({"mimeType": "image/png", "bufferView": len(gltf2["bufferViews"]) - 1})
        vb.write_glb(path2, gltf2, binary2)
        vb._refresh_assets(d2)
        rep2 = vb.validate_bundle(os.path.join(d2, "behavior.json"))
        self.assertIn("BUDGET_IMAGE_BYTES", rep2.codes())
        with open(os.path.join(SCRIPTS_DIR, "validate_bundle.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn('case("p4_normal_without_tangent", ["GLB_NORMAL_WITHOUT_TANGENT"])', src)

    def test_build_report_declares_blender_version_and_budget_split_docs(self):
        cfg_path = os.path.join(self.tmp, "cfg-bv.json")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(lint_io_selfcheck.good_highrise_cfg(), fh)
        res = generate_bundle.generate_from_config(cfg_path, os.path.join(self.tmp, "gen-bv"))
        self.assertTrue(res["ok"], res["validation_report"])
        self.assertIn("blender_version", res["build_report"])
        self.assertIsNone(res["build_report"]["blender_version"])
        self.assertIn("batch_draws", res["build_report"])
        self.assertLessEqual(res["build_report"]["measurements"]["project"]["image_bytes"], vb.BUDGET["image_total_bytes"])
        with open(os.path.join(SKILL_DIR, "references", "glb-conventions.md"), encoding="utf-8") as fh:
            conv = fh.read()
        self.assertIn("8,5", conv)
        self.assertIn("1,5", conv)
        self.assertIn("0,6", conv)
        self.assertIn("1,4", conv)
        self.assertIn("GLB_NORMAL_WITHOUT_TANGENT", conv)
        with open(os.path.join(SKILL_DIR, "references", "blender-geometry-nodes.md"), encoding="utf-8") as fh:
            bgn = fh.read()
        self.assertIn("PROPTECH_BLENDER_BIN", bgn)
        self.assertIn("/Applications/Blender.app/Contents/MacOS/Blender", bgn)


if __name__ == "__main__":
    unittest.main()
