import sys
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_DIR / "scripts"))

import lint_io  # noqa: E402
import lint_io_selfcheck as sc  # noqa: E402


class TestLintIo(unittest.TestCase):
    def test_hint_coverage(self):
        r = sc.Runner()
        sc.check_hint_coverage(r)
        self.assertEqual(r.failed, 0)

    def test_input_good_bad_and_gate(self):
        import tempfile

        with tempfile.TemporaryDirectory(prefix="lint-io-ut-") as tmp:
            r = sc.Runner()
            sc.check_good_inputs(r, tmp)
            sc.check_bad_inputs(r, tmp)
            sc.check_gate(r, tmp)
            self.assertEqual(r.failed, 0)

    def test_output_good_bad_and_fix(self):
        import tempfile

        with tempfile.TemporaryDirectory(prefix="lint-io-ut-") as tmp:
            bundles = sc.build_bundles(tmp)
            r = sc.Runner()
            sc.check_good_outputs(r, bundles)
            sc.check_bad_outputs(r, bundles, tmp)
            sc.check_fix(r, bundles, tmp)
            self.assertEqual(r.failed, 0)

    def test_full_selfcheck_exit_zero(self):
        self.assertEqual(sc.run(), 0)

    def test_example_bundles_pass_strict(self):
        for name in ("example-highrise", "example-lowrise"):
            target = SKILL_DIR / "references" / name
            rep = lint_io.lint_output(str(target), strict=True)
            self.assertTrue(rep.ok(strict=True), name)


if __name__ == "__main__":
    unittest.main()
