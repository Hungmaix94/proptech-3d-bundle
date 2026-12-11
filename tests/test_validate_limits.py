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


if __name__ == "__main__":
    unittest.main()
