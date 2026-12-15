import contextlib
import io
import json
import os
import shutil
import tempfile
import sys
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_DIR / "scripts"))

import generate_bundle  # noqa: E402
import lint_io  # noqa: E402
import lint_io_selfcheck  # noqa: E402
import lint_io_selfcheck as sc  # noqa: E402
import validate_bundle as vb  # noqa: E402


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


class TestLintPhotorealCodes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-lint-pr-")
        cfg = lint_io_selfcheck.good_highrise_cfg()
        tallest = max(cfg["buildings"], key=lambda b: b["floors"][-1]["base_m"] + b["floors"][-1]["height_m"])
        self.tallest_key = tallest["key"]
        self.cfg_path = os.path.join(self.tmp, "cfg.json")
        with open(self.cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        self.out = os.path.join(self.tmp, "bundle")
        generate_bundle.generate_from_config(self.cfg_path, self.out)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _codes(self, d: str) -> set:
        return {f["code"] for f in lint_io.lint_output(d).findings}

    def _strip(self, fn, name: str) -> str:
        d = os.path.join(self.tmp, name)
        shutil.copytree(self.out, d)
        path = os.path.join(d, "project.glb")
        gltf, binary, _ = vb.read_glb(path)
        fn(gltf)
        vb.write_glb(path, gltf, binary)
        vb._refresh_assets(d)
        return d

    def test_last_floor_and_long_report(self):
        clean = self._codes(self.out)
        for code in ("OUTPUT_SHELL_NO_MR_TEXTURE", "OUTPUT_NO_VERTEX_AO", "OUTPUT_TREE_BLEND_NOT_MASK", "OUTPUT_CONTEXT_ALL_BLEND", "GLB_CONTEXT_ALL_BLEND"):
            self.assertNotIn(code, clean)
            self.assertIn(code, lint_io.HINTS)

        def drop_mr(g):
            for m in g["materials"]:
                m["pbrMetallicRoughness"].pop("metallicRoughnessTexture", None)

        def drop_ao(g):
            for mesh in g["meshes"]:
                for p in mesh["primitives"]:
                    p["attributes"].pop("COLOR_0", None)

        def tree_blend(g):
            for m in g["materials"]:
                if m.get("alphaMode") == "MASK":
                    m["alphaMode"] = "BLEND"

        self.assertIn("OUTPUT_SHELL_NO_MR_TEXTURE", self._codes(self._strip(drop_mr, "no-mr")))
        self.assertIn("OUTPUT_NO_VERTEX_AO", self._codes(self._strip(drop_ao, "no-ao")))
        self.assertIn("OUTPUT_TREE_BLEND_NOT_MASK", self._codes(self._strip(tree_blend, "tree-blend")))
        ctx_dir = os.path.join(self.tmp, "ctx-blend")
        shutil.copytree(self.out, ctx_dir)
        cpath = os.path.join(ctx_dir, "context.glb")
        cg, cb, _ = vb.read_glb(cpath)
        for m in cg["materials"]:
            m["alphaMode"] = "BLEND"
        vb.write_glb(cpath, cg, cb)
        vb._refresh_assets(ctx_dir)
        rep = lint_io.lint_output(ctx_dir)
        codes = {f["code"] for f in rep.findings}
        self.assertTrue({"OUTPUT_CONTEXT_ALL_BLEND", "GLB_CONTEXT_ALL_BLEND"} <= codes)
        self.assertTrue(all(f["level"] == "warning" for f in rep.findings if f["code"].endswith("CONTEXT_ALL_BLEND")))

        gltf, binary, _ = vb.read_glb(os.path.join(self.out, "project.glb"))
        shell = next(n for n in gltf["nodes"] if n.get("name") == "BLDG__%s__SHELL" % self.tallest_key)
        prim = gltf["meshes"][shell["mesh"]]["primitives"][0]
        acc = gltf["accessors"][prim["attributes"]["COLOR_0"]]
        off = gltf["bufferViews"][acc["bufferView"]].get("byteOffset", 0)
        pos = vb._read_positions(gltf, binary, prim["attributes"]["POSITION"])
        top = max(p[1] for p in pos)
        top_ao = [binary[off + 4 * i] for i, p in enumerate(pos) if p[1] >= top - 0.2]
        self.assertTrue(top_ao)
        self.assertTrue(all(0 <= v <= 255 for v in top_ao))
        self.assertGreater(sum(top_ao) / len(top_ao), 200)

        long_rep = lint_io.LintReport()
        for i in range(200):
            long_rep.warn("OUTPUT_LONG_%03d" % i, "dòng %d" % i, "$.x[%d]" % i)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            lint_io.print_report(long_rep, "output", self.out, False)
        lines = buf.getvalue().splitlines()
        self.assertIn("OUTPUT_LONG_199", "\n".join(lines[-3:]))
        self.assertEqual(sum(1 for ln in lines if "OUTPUT_LONG_" in ln), 200)

    def test_last_floor_and_last_lot_keep_nodes_and_pbr(self):
        gltf, _, _ = vb.read_glb(os.path.join(self.out, "project.glb"))
        names = [n.get("name") for n in gltf["nodes"]]
        with open(self.cfg_path, encoding="utf-8") as fh:
            cfg = json.load(fh)
        for b in cfg["buildings"]:
            last = b["floors"][-1]
            self.assertIn("FLOOR__%s__%s" % (b["key"], last["key"]), names)
        with open(os.path.join(self.out, "behavior.json"), encoding="utf-8") as fh:
            behavior = json.load(fh)
        unit_nodes = {u["node"] for u in behavior["units"]}
        self.assertTrue(unit_nodes <= set(names))
        rep = lint_io.lint_output(self.out, strict=True)
        self.assertTrue(rep.ok(strict=True), [f["code"] for f in rep.findings])
        lo_cfg = lint_io_selfcheck.good_lowrise_cfg()
        lo_path = os.path.join(self.tmp, "lo.json")
        with open(lo_path, "w", encoding="utf-8") as fh:
            json.dump(lo_cfg, fh)
        lo_out = os.path.join(self.tmp, "lo")
        generate_bundle.generate_from_config(lo_path, lo_out)
        lg, _, _ = vb.read_glb(os.path.join(lo_out, "project.glb"))
        masses = [n for n in lg["nodes"] if n.get("name", "").startswith("ZONE__") and n.get("name", "").endswith("__MASS")]
        self.assertTrue(masses)
        last_mass = masses[-1]
        for prim in lg["meshes"][last_mass["mesh"]]["primitives"]:
            mat = lg["materials"][prim["material"]]
            self.assertIn("metallicRoughnessTexture", mat["pbrMetallicRoughness"])
            self.assertIn("normalTexture", mat)
            self.assertIn("TANGENT", prim["attributes"])
            self.assertIn("COLOR_0", prim["attributes"])
        self.assertTrue(lint_io.lint_output(lo_out, strict=True).ok(strict=True))
