#!/usr/bin/env python3
"""lint_io_selfcheck.py: bộ tự kiểm cho lint_io.py (gọi qua `lint_io.py --selfcheck`).

Kiểm ví dụ chuẩn đạt, mọi mã INPUT_* / OUTPUT_* / IO_* bắt được từ tệp lỗi dựng sẵn,
chức năng --fix (sửa tất định + đóng gói lại + chạy lại không đổi) và độ phủ agent_fix_hint.
"""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import generate_bundle as gb  # noqa: E402
import lint_io  # noqa: E402
import validate_bundle as vb  # noqa: E402

REFS = os.path.normpath(os.path.join(HERE, "..", "references"))


def good_highrise_cfg() -> dict:
    return {
        "slug": "demo-highrise", "name": "Demo Highrise", "developer": "Demo Developer", "typology": "highrise", "meta_kind": "production",
        "origin_geo": {"lat": 20.988, "lng": 105.829, "timezone": "Asia/Ho_Chi_Minh"},
        "buildings": [{
            "key": "HH3A", "label": "Tower A", "center_m": [0.0, 0.0], "width_m": 32.0, "depth_m": 28.0,
            "floors": [{"key": "F01", "label": "Floor 1", "base_m": 0.0, "height_m": 3.3}, {"key": "F02", "label": "Floor 2", "base_m": 3.3, "height_m": 3.3}, {"key": "F03", "label": "Floor 3", "base_m": 6.6, "height_m": 3.3}, {"key": "F04", "label": "Floor 4", "base_m": 9.9, "height_m": 3.3}],
            "axes": [
                {"key": "01", "label": "Axis 01", "polygon_m": [[-14, -12], [-2, -12], [-2, -2], [-8, -2], [-8, -5], [-14, -5]], "look_direction_deg": 315},
                {"key": "02", "label": "Axis 02", "polygon_m": [[2, -12], [14, -12], [14, -2], [2, -2]], "look_direction_deg": 45},
            ],
        }],
        "trees": [{"position_m": [24.0, 0.0, -26.0], "species": "shade-broadleaf", "scale": 1.0}, {"position_m": [-26.0, 0.0, -24.0], "species": "blossom-tree", "scale": 0.9}],
        "amenities": [
            {"key": "pool", "kind": "resort-pool", "label": "Pool", "position_m": [35.0, 0.0, 15.0], "size_m": [20.0, 12.0, 1.5], "order": 1, "priority": 1},
            {"key": "park", "kind": "park-plaza", "label": "Park", "position_m": [-35.0, 0.0, 18.0], "size_m": [22.0, 16.0, 3.0], "order": 2, "priority": 2},
        ],
    }


def good_lowrise_cfg() -> dict:
    return {
        "slug": "demo-lowrise", "name": "Demo Lowrise", "developer": "Demo Developer", "typology": "lowrise", "meta_kind": "production",
        "origin_geo": {"lat": 10.7769, "lng": 106.7009, "timezone": "Asia/Ho_Chi_Minh"},
        "zones": [{"key": "LK1", "label": "Zone 1", "center_m": [-40.0, 0.0], "units": [
            {"unit_code": "LK1-01", "kind": "townhouse", "center_m": [-50.0, -8.0], "size_m": [8.0, 12.0, 7.5]},
            {"unit_code": "LK1-02", "kind": "townhouse", "center_m": [-40.0, -8.0], "size_m": [8.0, 12.0, 7.5]},
        ]}],
    }


def _set(path: list, value):
    def fn(cfg):
        node = cfg
        for p in path[:-1]:
            node = node[p]
        node[path[-1]] = value
    return fn


def _pop(key: str):
    return lambda cfg: cfg.pop(key)


def _overlap_axis(cfg):
    cfg["buildings"][0]["axes"][1]["polygon_m"] = [[-13, -12], [-3, -12], [-3, -2], [-13, -2]]


def _dup_units(cfg):
    cfg["zones"][0]["units"][1]["unit_code"] = "lk1-01"


INPUT_CASES = [
    ("thiếu slug", "hi", _pop("slug"), "INPUT_MISSING_REQUIRED", True),
    ("thiếu origin_geo", "hi", _pop("origin_geo"), "INPUT_MISSING_REQUIRED", True),
    ("thiếu typology", "hi", _pop("typology"), "INPUT_MISSING_REQUIRED", True),
    ("thiếu buildings", "hi", _set(["buildings"], []), "INPUT_MISSING_REQUIRED", True),
    ("thiếu zones", "lo", _set(["zones"], []), "INPUT_MISSING_REQUIRED", True),
    ("slug sai ký tự", "hi", _set(["slug"], "bad slug/x"), "INPUT_SLUG_INVALID", False),
    ("toạ độ ngoài miền", "hi", lambda c: c["origin_geo"].update(lat=200, lng=500), "INPUT_COORD_INVALID", False),
    ("toạ độ không phải số", "hi", lambda c: c["origin_geo"].update(lat="abc"), "INPUT_COORD_INVALID", False),
    ("toạ độ đảo lat/lng", "hi", lambda c: c["origin_geo"].update(lat=106.7, lng=10.77), "INPUT_COORD_SWAPPED", False),
    ("toạ độ (0,0)", "hi", lambda c: c["origin_geo"].update(lat=0, lng=0), "INPUT_COORD_ZERO_ISLAND", True),
    ("toạ độ làm tròn thô <= 2 số lẻ", "hi", lambda c: c["origin_geo"].update(lat=21.41, lng=105.85), "INPUT_COORD_LOW_PRECISION", True),
    ("nguồn kéo dữ liệu non-prod", "hi", _set(["source_base_url"], "https://demo-staging.up.railway.app/api/public"), "INPUT_NON_PROD_SOURCE", True),
    ("placeholder TODO", "hi", _set(["name"], "TODO fill me"), "INPUT_PLACEHOLDER_HALLUCINATION", False),
    ("placeholder <slug>", "hi", _set(["developer"], "<slug> Corp"), "INPUT_PLACEHOLDER_HALLUCINATION", False),
    ("placeholder example.com", "hi", _set(["name"], "see example.com"), "INPUT_PLACEHOLDER_HALLUCINATION", False),
    ("rò khoá price", "hi", lambda c: c["buildings"][0]["axes"][0].update(price=1), "INPUT_PII_OR_LIVE_LEAK", False),
    ("rò số điện thoại", "hi", _set(["developer"], "Call 0901234567"), "INPUT_PII_OR_LIVE_LEAK", False),
    ("rò email", "hi", _set(["developer"], "sales@demo-corp.vn"), "INPUT_PII_OR_LIVE_LEAK", False),
    ("tầng cao 0", "hi", lambda c: c["buildings"][0]["floors"][0].update(height_m=0), "INPUT_FLOOR_GEOMETRY_INVALID", False),
    ("tầng trùng key", "hi", lambda c: c["buildings"][0]["floors"][1].update(key="F01"), "INPUT_FLOOR_GEOMETRY_INVALID", False),
    ("tầng chồng trục Y", "hi", lambda c: c["buildings"][0]["floors"][1].update(base_m=1.0), "INPUT_FLOOR_GEOMETRY_INVALID", False),
    ("đa giác 2 đỉnh", "hi", _set(["buildings", 0, "axes", 1, "polygon_m"], [[0, 0], [1, 1]]), "INPUT_POLYGON_INVALID", False),
    ("đa giác tự cắt", "hi", _set(["buildings", 0, "axes", 1, "polygon_m"], [[2, -12], [14, -2], [14, -12], [2, -2]]), "INPUT_POLYGON_INVALID", False),
    ("đa giác tràn tòa", "hi", _set(["buildings", 0, "axes", 1, "polygon_m"], [[2, -12], [40, -12], [40, -2], [2, -2]]), "INPUT_POLYGON_INVALID", False),
    ("trục căn đè nhau", "hi", _overlap_axis, "INPUT_AXIS_OVERLAP_2D", False),
    ("mã căn trùng", "lo", _dup_units, "INPUT_DUPLICATE_UNIT_CODE", False),
]


def write_intake(d: str, project: dict, units: list) -> str:
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "project.json"), "w", encoding="utf-8") as fh:
        json.dump(project, fh)
    with open(os.path.join(d, "units.json"), "w", encoding="utf-8") as fh:
        json.dump(units, fh)
    return d


def _json_write(path: str, obj) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)


def _mutate_behavior(d: str, fn) -> None:
    vb._mutate_json(d, fn)


def _stale_metadata(b: dict) -> None:
    b["assets"]["project"].update(sha256="0" * 64, bytes=1, triangles=1)
    b["units"][0]["pick_aabb_m"] = [[0, 0, 0], [1, 1, 1]]
    b["camera"]["initial"]["pitch_deg"] = float(b["camera"]["initial"]["pitch_deg"]) + 20.0
    b["units"][0]["price"] = 1
    b["units"][1]["phone"] = "0901234567"


def _label_collision(b: dict) -> None:
    b["amenities"]["items"][0]["position_m"] = list(b["buildings"][0]["label_anchor_m"])


def _unit_overlap_glb(d: str) -> None:
    def fn(gltf, buf):
        nodes = vb.analyze_glb(gltf, bytes(buf), 0)["nodes"]
        a, b = nodes["UNIT__LK1-01"], nodes["UNIT__LK1-02"]
        ca = [(a["world_aabb"][0][k] + a["world_aabb"][1][k]) / 2 for k in range(3)]
        cb = [(b["world_aabb"][0][k] + b["world_aabb"][1][k]) / 2 for k in range(3)]
        node = gltf["nodes"][b["index"]]
        t = node.get("translation", [0.0, 0.0, 0.0])
        node["translation"] = [t[0] + ca[0] - cb[0], t[1], t[2] + ca[2] - cb[2]]
    vb._mutate_glb(d, "project", fn)


IO_CASES = [
    ("IO_SLUG_MISMATCH", "hi", lambda b: b["project_ref"].update(slug="other-slug")),
    ("IO_ORIGIN_DRIFT", "hi", lambda b: b["origin_geo"].update(lat=b["origin_geo"]["lat"] + 0.01)),
    ("IO_BUILDING_MISSING", "hi", lambda b: b["buildings"].pop()),
    ("IO_BUILDING_HALLUCINATED", "hi", lambda b: b["buildings"].append({**copy.deepcopy(b["buildings"][0]), "key": "ZZ"})),
    ("IO_FLOOR_COUNT_MISMATCH", "hi", lambda b: b["buildings"][0]["floors"].pop()),
    ("IO_UNIT_DROPPED", "hi", lambda b: b["units"].pop()),
    ("IO_UNIT_HALLUCINATED", "hi", lambda b: b["units"].append({**copy.deepcopy(b["units"][0]), "unit_code": "ZZ-99"})),
    ("IO_AMENITY_DROPPED", "hi", lambda b: b["amenities"]["items"].pop(0)),
]


class Runner:
    def __init__(self) -> None:
        self.failed = 0

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        print("  %-52s %s%s" % (name, "ĐẠT" if ok else "LỖI", ("  <- " + detail) if (detail and not ok) else ""))
        self.failed += 0 if ok else 1


def _codes(rep) -> set:
    return {f["code"] for f in rep.findings}


def check_hint_coverage(r: Runner) -> None:
    print("== Độ phủ agent_fix_hint ==")
    codes: set[str] = set()
    for fn in ("validate_bundle.py", "package_cms_zip.py", "lint_io.py"):
        with open(os.path.join(HERE, fn), encoding="utf-8") as fh:
            codes |= set(re.findall(r'"((?:[A-Z]+_)+[A-Z0-9]+)"', fh.read()))
    codes = {c for c in codes if re.match(r"^(INPUT|OUTPUT|IO|ASSET|BLDG|BUDGET|CAMERA|CONTEXT|FLOOR|FORBIDDEN|GLB|GROUND|MAP_BASE|NODE|REF|SCHEMA|SUN|TYPOLOGY|UNIT|ZIP|ZONE|BEHAVIOR|LOCALHOST)_", c)}
    missing = sorted(c for c in codes if lint_io.hint_for(c) == lint_io.DEFAULT_HINT)
    r.check("mọi mã (%d) có gợi ý riêng" % len(codes), not missing, ", ".join(missing))


def check_good_inputs(r: Runner, tmp: str) -> None:
    print("== Đầu vào chuẩn (phải ĐẠT) ==")
    for name, cfg in (("highrise", good_highrise_cfg()), ("lowrise", good_lowrise_cfg())):
        rep = lint_io.lint_input(cfg)
        r.check("config %s" % name, rep.ok(True), json.dumps(rep.findings)[:200])
    d = write_intake(os.path.join(tmp, "intake-ok"), {"slug": "demo-intake", "latitude": 10.7769, "longitude": 106.7009},
                     [{"unit_code": "A-01", "building": "A", "floor": "1", "axis": "01"}, {"unit_code": "A-02", "building": "A", "floor": "1", "axis": "02"}])
    rep = lint_io.lint_input(d)
    r.check("thư mục intake", rep.ok(True), json.dumps(rep.findings)[:200])


def check_bad_inputs(r: Runner, tmp: str) -> None:
    print("== Đầu vào lỗi (phải BẮT ĐÚNG mã) ==")
    for name, base, mutate, code, needs_ask in INPUT_CASES:
        cfg = good_highrise_cfg() if base == "hi" else good_lowrise_cfg()
        mutate(cfg)
        rep = lint_io.lint_input(cfg)
        found = [f for f in rep.findings if f["code"] == code]
        ok = bool(found) and all(f["agent_fix_hint"] for f in rep.findings) and (not needs_ask or all(f.get("ask_user_prompt") for f in found))
        r.check("%s -> %s" % (name, code), ok, "codes=%s" % sorted(_codes(rep)))
    bad = os.path.join(tmp, "bad.json")
    with open(bad, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    r.check("JSON hỏng -> INPUT_JSON_PARSE", "INPUT_JSON_PARSE" in _codes(lint_io.lint_input(bad)))
    d = write_intake(os.path.join(tmp, "intake-bad"), {"slug": "x", "latitude": 10.7, "longitude": 106.7},
                     [{"unit_code": "A-01", "building": "A", "floor": "1", "axis": "01", "price": 5}, {"unit_code": "A-01", "building": "A", "floor": "2", "axis": "01"}, {"unit_code": "Z"}])
    codes = _codes(lint_io.lint_input(d))
    r.check("intake: căn mồ côi, trùng mã, giá", {"INPUT_MISSING_REQUIRED", "INPUT_DUPLICATE_UNIT_CODE", "INPUT_PII_OR_LIVE_LEAK"} <= codes, str(sorted(codes)))


def check_gate(r: Runner, tmp: str) -> None:
    print("== Cổng lint_input trong generate_bundle ==")
    cfg = good_highrise_cfg()
    cfg.pop("slug")
    p = os.path.join(tmp, "gate.json")
    _json_write(p, cfg)
    try:
        gb.generate_from_config(p, os.path.join(tmp, "gate-out"))
        blocked = False
    except lint_io.InputLintError:
        blocked = True
    r.check("đầu vào thiếu slug bị chặn trước khi dựng", blocked and not os.path.exists(os.path.join(tmp, "gate-out")))
    try:
        res = gb.generate_from_config(p, os.path.join(tmp, "gate-out-skip"), lint_input=False)
        r.check("--skip-input-lint bỏ qua cổng", "ok" in res)
    except lint_io.InputLintError:
        r.check("--skip-input-lint bỏ qua cổng", False)
    except (KeyError, TypeError, ValueError):
        r.check("--skip-input-lint bỏ qua cổng", True)


def build_bundles(tmp: str) -> dict:
    out = {}
    for key, cfg in (("hi", good_highrise_cfg()), ("lo", good_lowrise_cfg())):
        cp = os.path.join(tmp, "cfg-%s.json" % key)
        _json_write(cp, cfg)
        d = os.path.join(tmp, "bundle-%s" % key)
        gb.generate_from_config(cp, d)
        out[key] = (cfg, cp, d)
    return out


def check_good_outputs(r: Runner, bundles: dict) -> None:
    print("== Đầu ra chuẩn (phải ĐẠT) ==")
    for key, (cfg, cp, d) in bundles.items():
        rep = lint_io.lint_output(d, input_path=cp, strict=True)
        r.check("gói %s + --input --strict" % cfg["slug"], rep.ok(True), json.dumps(rep.findings)[:300])
        rep = lint_io.lint_output(os.path.join(d, "%s-bundle.zip" % cfg["slug"]), input_path=cp, strict=True)
        r.check("zip %s + --input --strict" % cfg["slug"], rep.ok(True), json.dumps(rep.findings)[:300])
    for name in ("example-highrise", "example-lowrise"):
        rep = lint_io.lint_output(os.path.join(REFS, name), strict=True)
        r.check("ví dụ mẫu %s --strict" % name, rep.ok(True), json.dumps(rep.findings)[:300])


def _copy(src: str, tmp: str, name: str) -> str:
    dst = os.path.join(tmp, name)
    shutil.copytree(src, dst)
    return dst


def check_bad_outputs(r: Runner, bundles: dict, tmp: str) -> None:
    print("== Đầu ra lỗi (phải BẮT ĐÚNG mã) ==")
    hi_dir, lo_dir = bundles["hi"][2], bundles["lo"][2]
    d = _copy(hi_dir, tmp, "bad-ctx")
    os.remove(os.path.join(d, "context.glb"))
    rep = lint_io.lint_output(d)
    r.check("thiếu context.glb -> OUTPUT_CONTRACT_MISSING_FILE", any(f["code"] == "OUTPUT_CONTRACT_MISSING_FILE" and f["level"] == "error" for f in rep.findings))
    d = _copy(hi_dir, tmp, "bad-zip")
    os.remove(os.path.join(d, "demo-highrise-bundle.zip"))
    rep = lint_io.lint_output(d)
    r.check("thiếu zip -> cảnh báo, --strict thì rớt", rep.ok(False) and not rep.ok(True))
    d = _copy(hi_dir, tmp, "bad-label")
    _mutate_behavior(d, _label_collision)
    r.check("nhãn chồng -> OUTPUT_LABEL_ANCHOR_COLLISION", "OUTPUT_LABEL_ANCHOR_COLLISION" in _codes(lint_io.lint_output(d)))
    d = _copy(lo_dir, tmp, "bad-overlap")
    _unit_overlap_glb(d)
    r.check("căn đè nhau -> OUTPUT_UNIT_OVERLAP_2D", "OUTPUT_UNIT_OVERLAP_2D" in _codes(lint_io.lint_output(d)))
    d = _copy(hi_dir, tmp, "bad-fp")
    _mutate_behavior(d, lambda b: b["buildings"][0]["axes"][0].pop("footprint_xz_m", None))
    rep_fp = lint_io.lint_output(d, strict=True)
    r.check("thiếu footprint_xz_m -> OUTPUT_AXIS_FOOTPRINT_MISSING", "OUTPUT_AXIS_FOOTPRINT_MISSING" in _codes(rep_fp) and not rep_fp.ok(True))
    d = _copy(hi_dir, tmp, "bad-ax-floor")
    _mutate_behavior(d, lambda b: b["buildings"][0]["axes"][0].__setitem__("floor_keys", ["F99"]))
    r.check("floor_keys lạ -> REF_AXIS_FLOOR_MISSING", "REF_AXIS_FLOOR_MISSING" in _codes(lint_io.lint_output(d)))
    d = _copy(hi_dir, tmp, "bad-am-aabb")
    _mutate_behavior(d, lambda b: b["amenities"]["items"][0].__setitem__("pick_aabb_m", [[5, 5, 5], [1, 1, 1]]))
    r.check("amenity pick_aabb_m ngược -> AMENITY_PICK_AABB_INVALID", "AMENITY_PICK_AABB_INVALID" in _codes(lint_io.lint_output(d)))
    d = _copy(lo_dir, tmp, "bad-trunk-cross")
    bad_lo_cfg = copy.deepcopy(bundles["lo"][0])
    bad_lo_cfg["osm_context"] = {"roads": [{"points_m": [[0.0, -140.0], [0.0, 140.0]], "width_m": 13.0, "highway": "trunk", "name": "National Highway 3"}]}
    bad_lo_cp = os.path.join(tmp, "cfg-bad-trunk.json")
    _json_write(bad_lo_cp, bad_lo_cfg)
    rep_trunk = lint_io.lint_output(d, input_path=bad_lo_cp)
    r.check("lô đất đè qua đường trục lớn -> OUTPUT_PARCEL_CROSSES_TRUNK_ROAD", "OUTPUT_PARCEL_CROSSES_TRUNK_ROAD" in _codes(rep_trunk))
    d = _copy(lo_dir, tmp, "bad-synth-slab")
    def _inject_fake_park(gltf, binary):
        mesh_idx = next(n["mesh"] for n in gltf["nodes"] if "mesh" in n)
        gltf["nodes"].append({"name": "CONTEXT__park", "mesh": mesh_idx})
        gltf["scenes"][0]["nodes"].append(len(gltf["nodes"]) - 1)
    vb._mutate_glb(d, "context", _inject_fake_park)
    vb._refresh_assets(d)
    synth_cfg = copy.deepcopy(bundles["lo"][0])
    synth_cfg["osm_context"] = {"buildings": [], "roads": [{"points_m": [[-220.0, 0.0], [220.0, 0.0]], "width_m": 8.0, "highway": "residential"}], "water": [], "park": []}
    synth_cp = os.path.join(tmp, "cfg-synth.json")
    _json_write(synth_cp, synth_cfg)
    rep_synth = lint_io.lint_output(d, input_path=synth_cp)
    r.check("mảng vuông công viên giả -> OUTPUT_CONTEXT_SYNTHETIC_SLAB", "OUTPUT_CONTEXT_SYNTHETIC_SLAB" in _codes(rep_synth))
    d = _copy(lo_dir, tmp, "bad-lo-cam")
    _mutate_behavior(d, lambda b: b["units"][0].pop("view_override", None))
    rep_locam = lint_io.lint_output(d)
    r.check("căn thấp tầng thiếu view_override -> OUTPUT_LOWRISE_UNIT_CAMERA_MISSING", "OUTPUT_LOWRISE_UNIT_CAMERA_MISSING" in _codes(rep_locam))
    def _drop_mr(gltf, binary):
        for m in gltf["materials"]:
            m["pbrMetallicRoughness"].pop("metallicRoughnessTexture", None)

    def _drop_ao(gltf, binary):
        for mesh in gltf["meshes"]:
            for pr in mesh["primitives"]:
                pr["attributes"].pop("COLOR_0", None)

    def _tree_blend(gltf, binary):
        for m in gltf["materials"]:
            if m.get("alphaMode") == "MASK":
                m["alphaMode"] = "BLEND"

    def _ctx_blend(gltf, binary):
        for m in gltf["materials"]:
            m["alphaMode"] = "BLEND"

    for label, layer, fn, code in (("vỏ thiếu MR", "project", _drop_mr, "OUTPUT_SHELL_NO_MR_TEXTURE"), ("thiếu COLOR_0", "project", _drop_ao, "OUTPUT_NO_VERTEX_AO"),
                                   ("cây BLEND", "project", _tree_blend, "OUTPUT_TREE_BLEND_NOT_MASK"), ("context toàn BLEND", "context", _ctx_blend, "OUTPUT_CONTEXT_ALL_BLEND"),
                                   ("context toàn BLEND (GLB)", "context", _ctx_blend, "GLB_CONTEXT_ALL_BLEND")):
        d = _copy(hi_dir, tmp, "bad-pr-" + code.lower())
        vb._mutate_glb(d, layer, fn)
        vb._refresh_assets(d)
        rep_pr = lint_io.lint_output(d)
        r.check("%s -> %s (warning)" % (label, code), any(f["code"] == code and f["level"] == "warning" for f in rep_pr.findings), str(sorted(_codes(rep_pr))))
    rep = lint_io.lint_output(os.path.join(hi_dir, "demo-highrise-bundle.zip"), fix=True)
    r.check("--fix trên .zip bị từ chối có gợi ý", any(f["agent_fix_hint"] and f["level"] == "error" for f in rep.findings))
    cfg, cp, _ = bundles["hi"]
    for code, base, mutate in IO_CASES:
        with open(os.path.join(bundles[base][2], "behavior.json"), encoding="utf-8") as fh:
            beh = json.load(fh)
        mutate(beh)
        rep = lint_io.LintReport()
        lint_io.check_io(lint_io.load_input(bundles[base][1])["cfg"], beh, rep)
        r.check("%s" % code, code in _codes(rep) and all(f["agent_fix_hint"] for f in rep.findings), str(sorted(_codes(rep))))


def check_fix(r: Runner, bundles: dict, tmp: str) -> None:
    print("== --fix tất định ==")
    d = _copy(bundles["hi"][2], tmp, "fix-hi")
    _mutate_behavior(d, _stale_metadata)
    before = lint_io.lint_output(d, strict=True)
    want = {"ASSET_SHA256_MISMATCH", "ASSET_BYTES_MISMATCH", "UNIT_PICK_AABB_MISMATCH", "CAMERA_POSE_INCONSISTENT", "FORBIDDEN_LIVE_KEY"}
    r.check("trước --fix: bắt đủ lỗi metadata", want <= _codes(before) and all(f["agent_fix_hint"] for f in before.findings), str(sorted(_codes(before))))
    fixed = lint_io.lint_output(d, input_path=bundles["hi"][1], fix=True, strict=True)
    kinds = {x["fix"] for x in fixed.applied_fixes}
    r.check("--fix ghi applied_fixes", {"asset_metadata", "pick_aabb_m", "camera_pitch_deg", "remove_leak_key"} <= kinds, str(sorted(kinds)))
    r.check("sau --fix: đạt --strict", fixed.ok(True), json.dumps(fixed.findings)[:300])
    zp = os.path.join(d, "demo-highrise-bundle.zip")
    with open(os.path.join(d, "behavior.json"), "rb") as bfh:
        beh_bytes = bfh.read()
    with zipfile.ZipFile(zp) as zf:
        same = zf.read("behavior.json") == beh_bytes
    r.check("zip được đóng gói lại khớp behavior.json", same)
    with open(os.path.join(d, "validation-report.json"), encoding="utf-8") as vfh:
        vr = json.load(vfh)
    r.check("validation-report.json được làm mới", vr["ok"] is True)
    again = lint_io.lint_output(d, fix=True, strict=True)
    r.check("chạy --fix lần 2 không đổi gì", not again.applied_fixes and again.ok(True))


def run() -> int:
    r = Runner()
    check_hint_coverage(r)
    with tempfile.TemporaryDirectory(prefix="lint-io-selfcheck-") as tmp:
        check_good_inputs(r, tmp)
        check_bad_inputs(r, tmp)
        check_gate(r, tmp)
        bundles = build_bundles(tmp)
        check_good_outputs(r, bundles)
        check_bad_outputs(r, bundles, tmp)
        check_fix(r, bundles, tmp)
    print("== %s (%d lỗi) ==" % ("ĐẠT TOÀN BỘ" if not r.failed else "CÓ LỖI", r.failed))
    return 0 if not r.failed else 1


if __name__ == "__main__":
    sys.exit(run())
