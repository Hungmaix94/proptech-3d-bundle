import os
import re
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import generate_bundle  # noqa: E402
import lint_io  # noqa: E402
import package_cms_zip  # noqa: E402
import validate_bundle  # noqa: E402

VIEWER = SKILL_DIR / "assets" / "viewer-3d.html"
CORE_FILES = ["behavior.json", "context.glb", "project.glb"]


def zip_names(path):
    with zipfile.ZipFile(path) as archive:
        return sorted(archive.namelist())


class TestViewerDelivery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.temp.name)
        source = SKILL_DIR / "references" / "example-highrise" / "behavior.json"
        (cls.out / "behavior.json").write_bytes(source.read_bytes())
        cls.result = generate_bundle.rebuild_from_behavior_dir(str(cls.out))

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_viewer_is_copied_beside_the_zip(self):
        self.assertEqual((self.out / "viewer-3d.html").read_bytes(), VIEWER.read_bytes())
        self.assertEqual(self.result["build_report"]["viewer_file"], "viewer-3d.html")

    def test_generated_zip_keeps_three_core_files(self):
        self.assertEqual(zip_names(self.result["zip_path"]), CORE_FILES)

    def test_repackaging_does_not_pack_the_viewer(self):
        target = self.out / "again.zip"
        package_cms_zip.package_bundle_zip(str(self.out), str(target))
        self.assertEqual(zip_names(target), CORE_FILES)
        target.unlink()

    def test_validators_accept_the_output_folder(self):
        self.assertEqual(validate_bundle.main([str(self.out), "--strict"]), 0)
        self.assertEqual(lint_io.main(["output", str(self.out), "--strict"]), 0)


class TestViewerSafety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = VIEWER.read_text(encoding="utf-8")

    def test_policy_blocks_outbound_requests(self):
        policy = re.search(r'Content-Security-Policy" content="([^"]+)"', self.page).group(1)
        self.assertIn("default-src 'none'", policy)
        self.assertIn("connect-src blob: data:;", policy)
        self.assertNotRegex(policy, r"https?:|\*")
        self.assertLess(self.page.index("Content-Security-Policy"), self.page.index("<script"))

    def test_page_has_no_external_resources(self):
        markup = re.sub(r"<script[^>]*>.*?</script>", "", self.page, flags=re.S)
        self.assertNotRegex(markup, r"""(?:src|href)\s*=|url\(|@import""")
        self.assertNotRegex(self.page, r"<script[^>]+src\s*=")

    def test_embedded_libraries_have_notices(self):
        notices = (SKILL_DIR / "assets" / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        for name in ("model-viewer", "three.js", "lit", "gainmap-js", "fflate", "meshoptimizer", "ktx-parse"):
            self.assertIn(name, notices)


if __name__ == "__main__":
    unittest.main()
