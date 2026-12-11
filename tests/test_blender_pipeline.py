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


if __name__ == "__main__":
    unittest.main()
