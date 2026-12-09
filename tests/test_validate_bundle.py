import copy
import json
import os
import shutil
import stat
import struct
import sys
import tempfile
import unittest
import zipfile

SKILL_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPTS_DIR = os.path.join(SKILL_DIR, "scripts")
REFS_DIR = os.path.join(SKILL_DIR, "references")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import validate_bundle as vb


class TestValidateBundle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-vb-")
        self.hi_src = os.path.join(REFS_DIR, "example-highrise")
        self.lo_src = os.path.join(REFS_DIR, "example-lowrise")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _copy_hi(self, name="bundle"):
        dst = os.path.join(self.tmp, name)
        shutil.copytree(self.hi_src, dst)
        return dst

    def _copy_lo(self, name="bundle_lo"):
        dst = os.path.join(self.tmp, name)
        shutil.copytree(self.lo_src, dst)
        return dst

    def _edit_json(self, d, fn):
        bp = os.path.join(d, "behavior.json")
        with open(bp, encoding="utf-8") as fh:
            data = json.load(fh)
        fn(data)
        with open(bp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)

    def _edit_glb(self, d, layer, fn):
        p = os.path.join(d, f"{layer}.glb")
        gltf, binary, _ = vb.read_glb(p)
        buf = bytearray(binary)
        ret = fn(gltf, buf)
        vb.write_glb(p, gltf, bytes(ret if ret is not None else buf))
        vb._refresh_assets(d)

    def test_01_public_api_backward_compatibility(self):
        for symbol in (
            "_refresh_assets",
            "png_decode_rgb",
            "write_glb",
            "read_glb",
            "validate_bundle",
            "analyze_glb",
            "GlbBuilder",
            "Report",
        ):
            self.assertTrue(hasattr(vb, symbol), f"Missing public symbol: {symbol}")

    def test_02_examples_pass_strict(self):
        for ex in (self.hi_src, self.lo_src):
            rep = vb.validate_bundle(os.path.join(ex, "behavior.json"))
            self.assertEqual(rep.errors, [], f"{ex} errors: {rep.errors}")
            self.assertEqual(rep.warnings, [], f"{ex} warnings: {rep.warnings}")

    def test_03_selfcheck_passes(self):
        import io, contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            rc = vb.cmd_selfcheck(None, vb.DEFAULT_SCHEMA)
        self.assertEqual(rc, 0)

    def test_04_png_decode_rgb_roundtrip(self):
        png = vb.make_png(8, 6)
        dec = vb.png_decode_rgb(png)
        self.assertIsNotNone(dec)
        w, h, ch, data = dec
        self.assertEqual((w, h, ch), (8, 6, 3))
        self.assertEqual(len(data), 8 * 6 * 3)

    def test_05_glb_magic_invalid(self):
        d = self._copy_hi()
        p = os.path.join(d, "project.glb")
        with open(p, "rb") as fh:
            raw = bytearray(fh.read())
        raw[:4] = b"BAD!"
        with open(p, "wb") as fh:
            fh.write(raw)
        vb._refresh_assets(d)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("GLB_MAGIC", rep.codes())

    def test_06_glb_version_and_chunk_order(self):
        d = self._copy_hi()
        p = os.path.join(d, "project.glb")
        gltf, binary, _ = vb.read_glb(p)
        jb = vb._pad(json.dumps(gltf, separators=(",", ":")).encode("utf-8"), 4, b" ")
        bb = vb._pad(binary, 4, b"\x00")
        with open(p, "wb") as fh:
            fh.write(struct.pack("<III", vb.GLB_MAGIC, 2, 12 + 8 + len(bb) + 8 + len(jb)))
            fh.write(struct.pack("<II", len(bb), vb.CHUNK_BIN))
            fh.write(bb)
            fh.write(struct.pack("<II", len(jb), vb.CHUNK_JSON))
            fh.write(jb)
        vb._refresh_assets(d)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("GLB_CHUNK_ORDER", rep.codes())

    def test_07_budget_draw_calls_exceeded(self):
        d = self._copy_hi()
        def add_nodes(gltf, buf):
            mesh_idx = next(n["mesh"] for n in gltf["nodes"] if n.get("name", "").endswith("__SHELL"))
            for i in range(55):
                gltf["nodes"].append({"name": f"DECOR__extra_{i}", "mesh": mesh_idx, "translation": [i * 2.0, 0, 80]})
                gltf["scenes"][0]["nodes"].append(len(gltf["nodes"]) - 1)
        self._edit_glb(d, "project", add_nodes)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("BUDGET_DRAW_CALLS", rep.codes())

    def test_08_budget_project_triangles_and_total(self):
        d = self._copy_hi()
        def add_tris(gltf, buf):
            gb = vb.GlbBuilder()
            gb.material([0.5, 0.5, 0.5, 1])
            gb.node("DECOR__heavy", [(i % 130, 1, i // 130, 0.5, 0.5, 0.5) for i in range(17000)], 0)
            tmp_glb = os.path.join(d, "_tmp.glb")
            gb.write(tmp_glb)
            g2, b2, _ = vb.read_glb(tmp_glb)
            os.remove(tmp_glb)
            while len(buf) % 4:
                buf.append(0)
            base_off = len(buf)
            bv0, acc0, mesh0 = len(gltf["bufferViews"]), len(gltf["accessors"]), len(gltf["meshes"])
            for bv in g2["bufferViews"]:
                nbv = dict(bv)
                nbv["byteOffset"] = nbv.get("byteOffset", 0) + base_off
                gltf["bufferViews"].append(nbv)
            for acc in g2["accessors"]:
                nacc = dict(acc)
                nacc["bufferView"] += bv0
                gltf["accessors"].append(nacc)
            for m in g2["meshes"]:
                nm = copy.deepcopy(m)
                for prim in nm["primitives"]:
                    prim["attributes"]["POSITION"] += acc0
                    prim["indices"] += acc0
                    prim["material"] = 0
                gltf["meshes"].append(nm)
            gltf["nodes"].append({"name": "DECOR__heavy", "mesh": mesh0})
            gltf["scenes"][0]["nodes"].append(len(gltf["nodes"]) - 1)
            buf.extend(b2)
            gltf["buffers"][0]["byteLength"] = len(buf)
        self._edit_glb(d, "project", add_tris)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("BUDGET_TRIANGLES", rep.codes())
        self.assertIn("BUDGET_TOTAL_TRIANGLES", rep.codes())

    def test_09_extensions_forbidden(self):
        d = self._copy_hi()
        def add_ext(gltf, buf):
            gltf["extensionsRequired"] = ["KHR_draco_mesh_compression"]
            gltf["extensionsUsed"] = ["KHR_draco_mesh_compression"]
        self._edit_glb(d, "project", add_ext)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("GLB_EXTENSION_REQUIRED", rep.codes())
        self.assertIn("GLB_EXTENSION_USED", rep.codes())

    def test_10_unit_max_12_triangles(self):
        d = self._copy_hi()
        def bloat_unit(gltf, buf):
            u_node = next(n for n in gltf["nodes"] if n.get("name", "").startswith("UNIT__"))
            gb = vb.GlbBuilder()
            gb.material([0.2, 0.6, 0.9, 0.5])
            gb.node("TMP", [(0, 1, 0, 2, 0.1, 2), (0, 1.1, 0, 1, 0.1, 1)], 0)
            tmp_glb = os.path.join(d, "_u.glb")
            gb.write(tmp_glb)
            g2, b2, _ = vb.read_glb(tmp_glb)
            os.remove(tmp_glb)
            while len(buf) % 4:
                buf.append(0)
            base_off = len(buf)
            bv0, acc0 = len(gltf["bufferViews"]), len(gltf["accessors"])
            for bv in g2["bufferViews"]:
                nbv = dict(bv); nbv["byteOffset"] = nbv.get("byteOffset", 0) + base_off
                gltf["bufferViews"].append(nbv)
            for acc in g2["accessors"]:
                nacc = dict(acc); nacc["bufferView"] += bv0
                gltf["accessors"].append(nacc)
            nm = copy.deepcopy(g2["meshes"][0])
            for prim in nm["primitives"]:
                prim["attributes"]["POSITION"] += acc0
                prim["indices"] += acc0
                prim["material"] = 0
            gltf["meshes"].append(nm)
            u_node["mesh"] = len(gltf["meshes"]) - 1
            buf.extend(b2)
            gltf["buffers"][0]["byteLength"] = len(buf)
        self._edit_glb(d, "project", bloat_unit)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("UNIT_NODE_TRIANGLES", rep.codes())

    def test_11_unit_floor_parallax_box_detected_for_thick_highrise_unit(self):
        d = self._copy_hi()
        def make_thick_unit(gltf, buf):
            u_node = next(n for n in gltf["nodes"] if n.get("name", "").startswith("UNIT__"))
            gb = vb.GlbBuilder()
            gb.material([0.2, 0.6, 0.9, 0.5])
            gb.node("TMP", [(-20.0, 1.5, -5.0, 8.0, 2.8, 8.0)], 0)
            tmp_glb = os.path.join(d, "_thick.glb")
            gb.write(tmp_glb)
            g2, b2, _ = vb.read_glb(tmp_glb)
            os.remove(tmp_glb)
            while len(buf) % 4:
                buf.append(0)
            base_off = len(buf)
            bv0, acc0 = len(gltf["bufferViews"]), len(gltf["accessors"])
            for bv in g2["bufferViews"]:
                nbv = dict(bv); nbv["byteOffset"] = nbv.get("byteOffset", 0) + base_off
                gltf["bufferViews"].append(nbv)
            for acc in g2["accessors"]:
                nacc = dict(acc); nacc["bufferView"] += bv0
                gltf["accessors"].append(nacc)
            nm = copy.deepcopy(g2["meshes"][0])
            for prim in nm["primitives"]:
                prim["attributes"]["POSITION"] += acc0
                prim["indices"] += acc0
                prim["material"] = 0
            gltf["meshes"].append(nm)
            u_node["mesh"] = len(gltf["meshes"]) - 1
            buf.extend(b2)
            gltf["buffers"][0]["byteLength"] = len(buf)
        self._edit_glb(d, "project", make_thick_unit)
        self._edit_json(d, lambda b: b["units"][0].__setitem__("pick_aabb_m", [[-24.0, 0.1, -9.0], [-16.0, 2.9, -1.0]]))
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("UNIT_FLOOR_PARALLAX_BOX", rep.codes())

    def test_12_highrise_flat_unit_passes_without_parallax_error(self):
        d = self._copy_hi()
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertNotIn("UNIT_FLOOR_PARALLAX_BOX", rep.codes())
        pa = vb.analyze_glb(*vb.read_glb(os.path.join(d, "project.glb")))
        for name, info in pa["nodes"].items():
            if name.startswith("UNIT__"):
                lo, hi = info["world_aabb"]
                self.assertLessEqual(hi[1] - lo[1], 0.151)

    def test_13_floor_no_exterior_facade_detected(self):
        d = self._copy_hi()
        def strip_floor_mesh(gltf, buf):
            fn = next(n for n in gltf["nodes"] if n.get("name", "").startswith("FLOOR__"))
            fn.pop("mesh", None)
        self._edit_glb(d, "project", strip_floor_mesh)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("FLOOR_NO_EXTERIOR_FACADE", rep.codes())

    def test_14_floor_thin_slab_warns_no_exterior_facade(self):
        d = self._copy_hi()
        def make_thin_floor(gltf, buf):
            fn = next(n for n in gltf["nodes"] if n.get("name", "").startswith("FLOOR__"))
            gb = vb.GlbBuilder()
            gb.material([0.9, 0.9, 0.85, 1])
            gb.node("TMP", [(-40.0, 0.15, 0.0, 30.0, 0.3, 30.0)], 0)
            tmp_glb = os.path.join(d, "_fl.glb")
            gb.write(tmp_glb)
            g2, b2, _ = vb.read_glb(tmp_glb)
            os.remove(tmp_glb)
            while len(buf) % 4:
                buf.append(0)
            base_off = len(buf)
            bv0, acc0 = len(gltf["bufferViews"]), len(gltf["accessors"])
            for bv in g2["bufferViews"]:
                nbv = dict(bv); nbv["byteOffset"] = nbv.get("byteOffset", 0) + base_off
                gltf["bufferViews"].append(nbv)
            for acc in g2["accessors"]:
                nacc = dict(acc); nacc["bufferView"] += bv0
                gltf["accessors"].append(nacc)
            nm = copy.deepcopy(g2["meshes"][0])
            for prim in nm["primitives"]:
                prim["attributes"]["POSITION"] += acc0
                prim["indices"] += acc0
                prim["material"] = 0
            gltf["meshes"].append(nm)
            fn["mesh"] = len(gltf["meshes"]) - 1
            buf.extend(b2)
            gltf["buffers"][0]["byteLength"] = len(buf)
        self._edit_glb(d, "project", make_thin_floor)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("FLOOR_NO_EXTERIOR_FACADE", rep.codes())

    def test_15_floor_base_mismatch_warning(self):
        d = self._copy_hi()
        self._edit_json(d, lambda b: b["buildings"][0]["floors"][0].__setitem__("base_m", 1.2))
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("FLOOR_BASE_MISMATCH", {w["code"] for w in rep.warnings})

    def test_16_pick_aabb_mismatch_and_missing(self):
        d = self._copy_hi()
        self._edit_json(d, lambda b: b["units"][0].__setitem__("pick_aabb_m", [[500, 500, 500], [501, 501, 501]]))
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("UNIT_PICK_AABB_MISMATCH", rep.codes())
        d2 = self._copy_hi("b2")
        self._edit_json(d2, lambda b: b["units"][0].pop("pick_aabb_m"))
        rep2 = vb.validate_bundle(os.path.join(d2, "behavior.json"))
        self.assertIn("UNIT_PICK_AABB_MISSING", rep2.codes())

    def test_17_forbidden_live_keys_every_level(self):
        for key in ("price", "status", "available_count", "unit_price", "price_vnd", "sold", "inventory"):
            d = self._copy_hi(f"live_{key}")
            self._edit_json(d, lambda b, k=key: b["units"][0].__setitem__(k, 1))
            rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
            self.assertIn("FORBIDDEN_LIVE_KEY", rep.codes())

    def test_18_forbidden_slice_and_route_keys(self):
        d = self._copy_hi()
        self._edit_json(d, lambda b: b["buildings"][0]["floors"][0].__setitem__("slice_y_m", 3.3))
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("FORBIDDEN_SLICE_KEY", rep.codes())

        d2 = self._copy_hi("route")
        self._edit_json(d2, lambda b: b["connectivity"]["groups"][0]["points"][0].__setitem__("polyline", "abc"))
        rep2 = vb.validate_bundle(os.path.join(d2, "behavior.json"))
        self.assertIn("FORBIDDEN_ROUTE_KEY", rep2.codes())

    def test_19_ground_border_text_detected(self):
        d = self._copy_hi()
        png = vb._png_rgb(64, 64, lambda x, y: (250, 250, 250) if y < 8 else (100, 120, 80))
        vb._add_ground_node(d, png)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("GROUND_IMAGE_BORDER_TEXT", rep.codes())

    def test_20_ground_border_clean_passes(self):
        d = self._copy_hi()
        png = vb._png_rgb(64, 64, lambda x, y: (100, 120, 80))
        vb._add_ground_node(d, png)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertNotIn("GROUND_IMAGE_BORDER_TEXT", rep.codes())

    def test_21_map_base_checks(self):
        d = self._copy_hi()
        def setup_bad_mb(b):
            o = b["origin_geo"]
            b["schema_version"] = "1.1"
            b["map_base"] = {
                "style_url": "https://tiles.openfreemap.org/styles/liberty",
                "parcel_polygon_lnglat": [[o["lng"] + 0.02, o["lat"] + 0.02], [o["lng"] + 0.03, o["lat"] + 0.02], [o["lng"] + 0.03, o["lat"] + 0.03]],
                "map_camera": {"center_lnglat": [o["lng"], o["lat"] + 0.05], "zoom": 16, "pitch": 60, "bearing": 0},
            }
        self._edit_json(d, setup_bad_mb)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("MAP_BASE_ORIGIN_OUTSIDE_PARCEL", rep.codes())
        self.assertIn("MAP_BASE_CAMERA_TOO_FAR", rep.codes())

    def test_22_node_name_charset_and_duplicate(self):
        d = self._copy_hi()
        def rename_colon(gltf, buf):
            for n in gltf["nodes"]:
                if n.get("name", "").startswith("BLDG__") and not n["name"].endswith("__SHELL"):
                    n["name"] = "tower:" + n["name"][6:]
                    break
        self._edit_glb(d, "project", rename_colon)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("NODE_NAME_CHARSET", rep.codes())

    def test_23_unit_node_missing_and_orphan(self):
        d = self._copy_hi()
        self._edit_json(d, lambda b: b["units"].append(dict(b["units"][0], unit_code="GHOST-99", node="UNIT__GHOST-99")))
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("UNIT_NODE_MISSING", rep.codes())

        d2 = self._copy_hi("orphan")
        self._edit_json(d2, lambda b: b["units"].pop())
        rep2 = vb.validate_bundle(os.path.join(d2, "behavior.json"))
        self.assertIn("UNIT_NODE_ORPHAN", rep2.codes())

    def test_24_schema_version_checks(self):
        d = self._copy_hi()
        self._edit_json(d, lambda b: b.__setitem__("schema_version", "2.0"))
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("SCHEMA_VERSION_UNSUPPORTED", rep.codes())

        d2 = self._copy_hi("sv_fmt")
        self._edit_json(d2, lambda b: b.__setitem__("schema_version", 1))
        rep2 = vb.validate_bundle(os.path.join(d2, "behavior.json"))
        self.assertIn("SCHEMA_VERSION_FORMAT", rep2.codes())

    def test_25_hidden_unsupported_prefix(self):
        d = self._copy_hi()
        def hide_decor(gltf, buf):
            for n in gltf["nodes"]:
                if n.get("name", "").startswith("DECOR__"):
                    n.setdefault("extras", {})["visible"] = False
        self._edit_glb(d, "project", hide_decor)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("NODE_HIDDEN_UNSUPPORTED", rep.codes())

    def test_26_shell_facade_required_for_production(self):
        d = self._copy_hi()
        def strip_shell_tex(gltf, buf):
            for n in gltf["nodes"]:
                if str(n.get("name", "")).endswith("__SHELL") and "mesh" in n:
                    for prim in gltf["meshes"][n["mesh"]].get("primitives", []):
                        mi = prim.get("material")
                        if mi is not None:
                            gltf["materials"][mi].get("pbrMetallicRoughness", {}).pop("baseColorTexture", None)
        self._edit_glb(d, "project", strip_shell_tex)
        self._edit_json(d, lambda b: b.setdefault("meta", {}).__setitem__("kind", "production"))
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("BLDG_SHELL_NO_FACADE", rep.codes())

    def test_27_camera_pose_and_constraints(self):
        d = self._copy_hi()
        self._edit_json(d, lambda b: b["camera"]["initial"].__setitem__("bearing_deg", 123))
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("CAMERA_POSE_INCONSISTENT", rep.codes())

    def test_28_context_optional_and_node_prefix(self):
        d = self._copy_hi()
        def bad_ctx(gltf, buf):
            gltf["nodes"][0]["name"] = "UNIT__LEAK"
        self._edit_glb(d, "context", bad_ctx)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("CONTEXT_NODE_PREFIX", rep.codes())
        self.assertIn("CONTEXT_NODE_FORBIDDEN_PREFIX", rep.codes())

    def test_29_lowrise_zone_validation(self):
        d = self._copy_lo()
        self._edit_json(d, lambda b: b["units"][0].pop("zone"))
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertIn("UNIT_LOWRISE_FIELDS", rep.codes())

    def test_37_axis_footprint_xz_m_and_floor_keys_optional(self):
        d = self._copy_hi()

        def add_fields(data):
            ax = data["buildings"][0]["axes"][0]
            ax["footprint_xz_m"] = [[0.0, 0.0], [12.5, 0.0], [12.5, 9.25], [0.0, 9.25]]
            ax["floor_keys"] = [fl["key"] for fl in data["buildings"][0]["floors"]]

        self._edit_json(d, add_fields)
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertEqual(rep.errors, [], rep.errors)
        self.assertEqual(rep.warnings, [], rep.warnings)

    def test_38_axis_footprint_xz_m_rejects_degenerate_polygon(self):
        d = self._copy_hi()
        self._edit_json(d, lambda data: data["buildings"][0]["axes"][0].update({"footprint_xz_m": [[0.0, 0.0], [1.0, 1.0]]}))
        rep = vb.validate_bundle(os.path.join(d, "behavior.json"))
        self.assertTrue(any("footprint_xz_m" in e["message"] and "additionalProperties" not in e["message"] for e in rep.errors), rep.errors)
        d2 = self._copy_hi("bundle2")
        self._edit_json(d2, lambda data: data["buildings"][0]["axes"][0].update({"floor_keys": []}))
        rep2 = vb.validate_bundle(os.path.join(d2, "behavior.json"))
        self.assertTrue(any("floor_keys" in e["message"] and "additionalProperties" not in e["message"] for e in rep2.errors), rep2.errors)

    def test_30_zip_validation_valid_archive(self):
        d = self._copy_hi()
        zp = os.path.join(self.tmp, "valid.zip")
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as zf:
            for root, _, files in os.walk(d):
                for fn in sorted(files):
                    if fn.endswith(".zip"):
                        continue
                    full = os.path.join(root, fn)
                    rel = os.path.relpath(full, d).replace(os.sep, "/")
                    zf.write(full, rel)
        rep = vb.validate_zip(zp)
        self.assertEqual(rep.errors, [])

    def test_31_zip_validation_rejects_path_traversal(self):
        zp = os.path.join(self.tmp, "traversal.zip")
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr("../evil.json", "{}")
        rep = vb.validate_zip(zp)
        self.assertIn("ZIP_UNSAFE_PATH", rep.codes())

    def test_32_zip_validation_rejects_absolute_and_backslash(self):
        zp = os.path.join(self.tmp, "abs.zip")
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr("/abs/behavior.json", "{}")
        rep = vb.validate_zip(zp)
        self.assertIn("ZIP_UNSAFE_PATH", rep.codes())

    def test_33_zip_validation_rejects_symlink(self):
        zp = os.path.join(self.tmp, "symlink.zip")
        with zipfile.ZipFile(zp, "w") as zf:
            zi = zipfile.ZipInfo("behavior.json")
            zi.create_system = 3
            zi.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(zi, "/etc/passwd")
        rep = vb.validate_zip(zp)
        self.assertIn("ZIP_SYMLINK", rep.codes())

    def test_34_zip_validation_rejects_bad_extension(self):
        zp = os.path.join(self.tmp, "badext.zip")
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr("evil.py", "print(1)")
        rep = vb.validate_zip(zp)
        self.assertIn("ZIP_INVALID_EXTENSION", rep.codes())

    def test_35_zip_validation_rejects_oversize(self):
        zp = os.path.join(self.tmp, "big.zip")
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("huge.json", b" " * (31 * 1024 * 1024))
        rep = vb.validate_zip(zp)
        self.assertIn("ZIP_TOO_LARGE", rep.codes())

    def test_36_zip_validation_rejects_missing_core_files(self):
        zp = os.path.join(self.tmp, "missing.zip")
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr("behavior.json", "{}")
        rep = vb.validate_zip(zp)
        self.assertIn("ZIP_MISSING_FILES", rep.codes())

    def test_37_cli_zip_flag(self):
        d = self._copy_hi()
        zp = os.path.join(self.tmp, "cli.zip")
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as zf:
            for root, _, files in os.walk(d):
                for fn in sorted(files):
                    if fn.endswith(".zip"):
                        continue
                    full = os.path.join(root, fn)
                    rel = os.path.relpath(full, d).replace(os.sep, "/")
                    zf.write(full, rel)
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = vb.main(["--zip", zp, "--strict", "--json"])
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
