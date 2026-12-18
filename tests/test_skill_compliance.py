import json
import os
import re
import unittest
import zipfile
from pathlib import Path

SKILL_DIR = str(Path(__file__).resolve().parents[1])


class TestSkillCompliance(unittest.TestCase):
    def test_01_skill_md_frontmatter_and_word_budget(self):
        with open(os.path.join(SKILL_DIR, "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
        self.assertIsNotNone(m, "SKILL.md must have YAML frontmatter")
        fm, body = m.group(1), m.group(2)
        self.assertLessEqual(len(fm) + 8, 1024)
        self.assertIn("name: proptech-3d-bundle", fm)
        desc_m = re.search(r"description:\s*(.+)", fm)
        self.assertIsNotNone(desc_m)
        desc = desc_m.group(1).strip().strip('"').strip("'")
        self.assertTrue(desc.startswith("Use when"), f"Description must start with 'Use when': {desc}")
        self.assertLess(len(desc), 450)
        self.assertLess(len(body.split()), 500)
        for bad_char in ("\u2014", "\u2013", "\u00b7"):
            self.assertNotIn(bad_char, text)

    def test_02_skill_md_links_and_output_contract(self):
        with open(os.path.join(SKILL_DIR, "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        for expected in (
            "behavior.json",
            "project.glb",
            "context.glb",
            "build-report.json",
            "validation-report.json",
            "-bundle.zip",
            "--with-preview-media",
            "flutter_scene 0.24.6",
            "Flutter GPU",
        ):
            self.assertIn(expected, text)
        for link in re.findall(r"\[[^\]]+\]\(([^)]+)\)", text):
            if link.startswith(("http://", "https://", "#")):
                continue
            target = os.path.normpath(os.path.join(SKILL_DIR, link))
            self.assertTrue(os.path.exists(target), f"Broken relative link in SKILL.md: {link}")

    def test_03_required_references_and_scripts_exist(self):
        for rel in (
            "references/behavior-schema.json",
            "references/viewer-interaction-contract.md",
            "references/glb-conventions.md",
            "references/amenity-and-foliage-recipes.md",
            "references/intake-and-cms-packaging.md",
            "references/validation-checklist.md",
            "references/example-highrise/behavior.json",
            "references/example-highrise/example-highrise-bundle.zip",
            "references/example-lowrise/behavior.json",
            "references/example-lowrise/example-lowrise-bundle.zip",
            "scripts/fetch_project_inputs.py",
            "scripts/generate_bundle.py",
            "scripts/package_cms_zip.py",
            "scripts/validate_bundle.py",
            "scripts/lint_io.py",
            "scripts/lint_io_selfcheck.py",
            "scripts/build_example_bundle.py",
            "evals/trigger_eval.json",
            "evals/evals.json",
        ):
            self.assertTrue(os.path.exists(os.path.join(SKILL_DIR, rel)), f"Missing {rel}")

    def test_03b_skill_md_declares_lint_io_and_version(self):
        with open(os.path.join(SKILL_DIR, "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("version: 2.3.2", text)
        self.assertIn("viewer-interaction-contract.md", text)
        self.assertIn("footprint_xz_m", text)
        self.assertIn("focus_camera", text)
        self.assertIn("lint_io.py", text)

    def test_04_evals_valid_structure(self):
        with open(os.path.join(SKILL_DIR, "evals", "trigger_eval.json"), encoding="utf-8") as fh:
            trig = json.load(fh)
        self.assertGreaterEqual(len(trig.get("cases", [])), 20)
        self.assertTrue(any(c["should_trigger"] is True for c in trig["cases"]))
        self.assertTrue(any(c["should_trigger"] is False for c in trig["cases"]))
        with open(os.path.join(SKILL_DIR, "evals", "evals.json"), encoding="utf-8") as fh:
            ev = json.load(fh)
        self.assertGreaterEqual(len(ev.get("evals", [])), 6)

    def test_05_no_absolute_paths_and_no_broken_symlinks(self):
        skill_dir = Path(__file__).resolve().parents[1]
        self.assertTrue((skill_dir / "SKILL.md").is_file())
        for path in skill_dir.rglob("*"):
            if "__pycache__" in path.parts:
                continue
            if path.is_symlink():
                self.assertTrue(path.exists(), f"Broken symlink: {path}")
            if path.is_file() and path.suffix in (".md", ".json", ".py"):
                text = path.read_text(encoding="utf-8")
                for prefix in ("/Us" + "ers/", "/ho" + "me/", "C:\\Us" + "ers\\"):
                    self.assertNotIn(prefix, text, f"Machine-specific path {prefix!r} in {path}")

    def test_06_mobile_engine_is_flutter_scene_only(self):
        banned = ("ther" + "mion_flutter", "ther" + "mion", "fil" + "ament")
        for root, dirs, files in os.walk(SKILL_DIR):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for fn in sorted(files):
                if not fn.endswith((".md", ".json", ".py")):
                    continue
                full = os.path.join(root, fn)
                with open(full, encoding="utf-8") as fh:
                    low = fh.read().lower()
                for token in banned:
                    self.assertNotIn(token, low, f"Forbidden engine string {token!r} found in {full}")

    def test_07_examples_follow_a1_three_core_files(self):
        for name in ("example-highrise", "example-lowrise"):
            ex_dir = os.path.join(SKILL_DIR, "references", name)
            self.assertFalse(os.path.exists(os.path.join(ex_dir, "layouts")))
            self.assertFalse(os.path.exists(os.path.join(ex_dir, "amenities")))
            with open(os.path.join(ex_dir, "behavior.json"), encoding="utf-8") as fh:
                beh = json.load(fh)
            for b in beh.get("buildings") or []:
                for fl in b.get("floors") or []:
                    self.assertNotIn("layout_image", fl)
            for z in beh.get("zones") or []:
                self.assertNotIn("layout_image", z)
            for u in beh.get("units") or []:
                self.assertNotIn("layout", u)
            for am in (beh.get("amenities") or {}).get("items") or []:
                self.assertNotIn("image", am)
            zpath = os.path.join(ex_dir, f"{name}-bundle.zip")
            with zipfile.ZipFile(zpath) as zf:
                self.assertEqual(set(zf.namelist()), {"behavior.json", "project.glb", "context.glb"})

    def _read(self, rel):
        with open(os.path.join(SKILL_DIR, rel), encoding="utf-8") as fh:
            return fh.read()

    def test_08_contract_declares_amenity_occlusion(self):
        text = self._read("references/viewer-interaction-contract.md")
        self.assertIn("## 5. Amenity Occlusion", text)
        section = text.split("## 5. Amenity Occlusion", 1)[1].split("\n## ", 1)[0]
        for expected in ("BLDG__", "position_m", "pick_aabb_m", "hidden", "camera"):
            self.assertIn(expected, section)

    def test_09_contract_declares_unit_hover_prism(self):
        text = self._read("references/viewer-interaction-contract.md")
        self.assertIn("## 6. Unit Hover", text)
        section = text.split("## 6. Unit Hover", 1)[1].split("\n## ", 1)[0]
        for expected in ("0.75m", "0.95m", "translucent", "footprint_xz_m", "UNIT__", "runtime"):
            self.assertIn(expected, section)

    def test_10_contract_declares_life_layer_zero_gc(self):
        text = self._read("references/viewer-interaction-contract.md")
        self.assertIn("## 7. Life Layer", text)
        section = text.split("## 7. Life Layer", 1)[1].split("\n## ", 1)[0]
        for expected in ("castShadow = false", "InstancedMesh", "zero", "allocation", "dispose"):
            self.assertIn(expected, section)
        recipes = self._read("references/amenity-and-foliage-recipes.md")
        self.assertGreaterEqual(recipes.count("castShadow = false"), 2)

    def test_11_contract_declares_progressive_loading(self):
        text = self._read("references/viewer-interaction-contract.md")
        self.assertIn("## 8. Progressive Loading", text)
        section = text.split("## 8. Progressive Loading", 1)[1].split("\n## ", 1)[0]
        for expected in ("behavior.json", "project.glb", "context.glb", "first interactive", "cache", "quality=low"):
            self.assertIn(expected, section)

    def test_12_checklist_declares_per_action_tests(self):
        text = self._read("references/validation-checklist.md")
        self.assertIn("## 3. Per-Action Test Checklist", text)
        section = text.split("## 3. Per-Action Test Checklist", 1)[1]
        for expected in (
            "Tower click",
            "Floor hover",
            "Sold-out floor click",
            "Floor-cut",
            "Unit hover",
            "Sold-out unit click",
            "Amenity pill click",
            "Amenity occlusion",
            "Progressive load",
            "Unmount",
        ):
            self.assertIn(expected, section)

    def test_13_no_internal_strings_in_published_skill(self):
        banned = (
            "app" + "sale",
            "app-" + "sale",
            "vina" + "sat",
            "the-" + "queen",
            "_bm" + "ad",
            ".work" + "trees",
            "squ" + "ad",
            "glin" + "teco",
            "maiviet" + "land",
            "map3d-" + "ux",
            ".da" + "rt",
        )
        for root, dirs, files in os.walk(SKILL_DIR):
            # mvl-3d-pipeline is an optional auth-gated companion folder (still checked by test_05 and test_06).
            dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git", "mvl-3d-pipeline")]
            for fn in sorted(files):
                if not fn.endswith((".md", ".json", ".py")):
                    continue
                full = os.path.join(root, fn)
                with open(full, encoding="utf-8") as fh:
                    low = fh.read().lower()
                for token in banned:
                    self.assertNotIn(token, low, f"Internal string {token!r} found in {full}")


if __name__ == "__main__":
    unittest.main()
