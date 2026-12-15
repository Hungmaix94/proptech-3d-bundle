import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

SKILL_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPTS_DIR = os.path.join(SKILL_DIR, "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import blender_build_bundle
import blender_postprocess
import validate_bundle as vb


class TestBlenderPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-blender-")
        self.bundle = os.path.join(self.tmp, "example-highrise")
        shutil.copytree(os.path.join(SKILL_DIR, "references", "example-highrise"), self.bundle)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_dry_run_plan_targets_shells_and_masses_only(self):
        plan = blender_build_bundle.plan(self.bundle, 0.12, 0.8, None)
        self.assertTrue(plan["relief_targets"])
        for name in plan["relief_targets"]:
            self.assertTrue(name.endswith(("__SHELL", "__MASS")), name)
            self.assertFalse(name.startswith(("UNIT__", "FLOOR__", "DECOR__")), name)
        out = subprocess.run([sys.executable, os.path.join(SCRIPTS_DIR, "blender_build_bundle.py"), "--bundle", self.bundle, "--dry-run"],
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("ProptechFacadeRelief", out.stdout)
        self.assertTrue(os.path.isfile(os.path.join(SKILL_DIR, "references", "blender-geometry-nodes.md")))
        self.assertTrue(os.path.isfile(os.path.join(SKILL_DIR, "evals", "photoreal_capture.json")))

    def test_resolve_blender_bin_order(self):
        env_bin = os.path.join(self.tmp, "env-blender")
        open(env_bin, "w").close()
        self.assertEqual(blender_build_bundle.resolve_blender_bin({"PROPTECH_BLENDER_BIN": env_bin}, which=lambda _n: None, isfile=os.path.isfile), env_bin)
        self.assertEqual(blender_build_bundle.resolve_blender_bin({}, which=lambda _n: "/x/path-blender", isfile=lambda _p: False), "/x/path-blender")
        self.assertEqual(blender_build_bundle.BLENDER_CANDIDATES[:3], (
            "/Applications/Blender.app/Contents/MacOS/Blender", "/opt/homebrew/bin/blender", "/usr/local/bin/blender"))
        self.assertEqual(blender_build_bundle.resolve_blender_bin({}, which=lambda _n: None, isfile=lambda p: p == "/opt/homebrew/bin/blender"), "/opt/homebrew/bin/blender")
        self.assertIsNone(blender_build_bundle.resolve_blender_bin({}, which=lambda _n: None, isfile=lambda _p: False))

    def test_missing_blender_binary_exits_cleanly(self):
        env = dict(os.environ, PROPTECH_BLENDER_BIN=os.path.join(self.tmp, "no-such-blender"), PATH=self.tmp)
        out = subprocess.run([sys.executable, os.path.join(SCRIPTS_DIR, "blender_build_bundle.py"), "--bundle", self.bundle],
                             capture_output=True, text=True, timeout=120, env=env)
        self.assertNotEqual(out.returncode, 0)
        self.assertNotIn("Traceback", out.stderr)
        self.assertNotIn("FileNotFoundError", out.stderr)
        self.assertIn("PROPTECH_BLENDER_BIN", out.stderr + out.stdout)

    def test_postprocess_restores_names_extras_images_and_strips_extensions(self):
        src = os.path.join(self.bundle, "project.glb")
        src_gltf, src_bin, _ = vb.read_glb(src)
        gltf, binary, _ = vb.read_glb(src)
        for n in gltf["nodes"]:
            if n.get("name", "").startswith("UNIT__"):
                n["name"] = n["name"] + ".001"
                n.pop("extras", None)
        gltf["extensionsUsed"] = ["KHR_materials_specular"]
        gltf["materials"][0]["extensions"] = {"KHR_materials_specular": {}}
        first_img = gltf["images"][0]
        bv = gltf["bufferViews"][first_img["bufferView"]]
        off = bv.get("byteOffset", 0)
        mutated = bytearray(binary)
        mutated[off: off + bv["byteLength"]] = b"\x00" * bv["byteLength"]
        out_gltf, out_bin, stats = blender_postprocess.restore_from_source(gltf, bytes(mutated), src_gltf, src_bin)
        self.assertEqual([n.get("name") for n in out_gltf["nodes"]], [n.get("name") for n in src_gltf["nodes"]])
        self.assertEqual([n.get("extras") for n in out_gltf["nodes"]], [n.get("extras") for n in src_gltf["nodes"]])
        self.assertNotIn("extensionsUsed", out_gltf)
        self.assertFalse(any("extensions" in m for m in out_gltf["materials"]))
        for img, src_img in zip(out_gltf["images"], src_gltf["images"]):
            b1 = out_gltf["bufferViews"][img["bufferView"]]
            b0 = src_gltf["bufferViews"][src_img["bufferView"]]
            self.assertEqual(out_bin[b1["byteOffset"]: b1["byteOffset"] + b1["byteLength"]], src_bin[b0.get("byteOffset", 0): b0.get("byteOffset", 0) + b0["byteLength"]])
        for mesh in out_gltf["meshes"]:
            for prim in mesh["primitives"]:
                self.assertEqual("TANGENT" in prim["attributes"], "normalTexture" in out_gltf["materials"][prim["material"]])
        self.assertGreaterEqual(stats["nodes_renamed"], 1)
        self.assertGreaterEqual(stats["images_restored"], 1)

    def test_python_only_path_reports_blender_version(self):
        rep = blender_postprocess.postprocess_bundle(self.bundle, source_glb=os.path.join(self.bundle, "project.glb"), ao_strength=0.0, blender_version=None)
        self.assertEqual(rep["validation"]["errors"], [])
        with open(os.path.join(self.bundle, "build-report.json"), encoding="utf-8") as fh:
            report = json.load(fh)
        self.assertIn("blender_version", report)
        self.assertIsNone(report["blender_version"])
        self.assertIn("batch_draws", report)

    @unittest.skipUnless(blender_build_bundle.resolve_blender_bin(), "cần Blender thật")
    def test_real_blender_zero_relief_zero_ao_keeps_bundle_valid_and_deterministic(self):
        def run(bundle):
            out = subprocess.run([sys.executable, os.path.join(SCRIPTS_DIR, "blender_build_bundle.py"), "--bundle", bundle,
                                  "--relief-m", "0", "--ao-strength", "0"], capture_output=True, text=True, timeout=900)
            self.assertEqual(out.returncode, 0, out.stdout[-2000:] + out.stderr[-2000:])
            with open(os.path.join(bundle, "project.glb"), "rb") as fh:
                import hashlib
                return hashlib.sha256(fh.read()).hexdigest()
        second = os.path.join(self.tmp, "example-highrise-2")
        shutil.copytree(os.path.join(SKILL_DIR, "references", "example-highrise"), second)
        self.assertEqual(run(self.bundle), run(second))
        rep = vb.validate_bundle(os.path.join(self.bundle, "behavior.json"))
        self.assertEqual(rep.errors, [])
        self.assertEqual(rep.warnings, [])
        with open(os.path.join(self.bundle, "build-report.json"), encoding="utf-8") as fh:
            report = json.load(fh)
        self.assertTrue(str(report["blender_version"]).startswith("5."), report["blender_version"])
        gltf, _, _ = vb.read_glb(os.path.join(self.bundle, "project.glb"))
        self.assertEqual(gltf.get("extensionsUsed", []), [])
        names = [n.get("name") for n in gltf["nodes"]]
        self.assertIn("BLDG__TA__SHELL", names)
        self.assertFalse([n for n in names if n and n.endswith(".001")])
        self.assertLessEqual(rep.measurements["total"]["draw_calls_visible"], 42)


if __name__ == "__main__":
    unittest.main()
