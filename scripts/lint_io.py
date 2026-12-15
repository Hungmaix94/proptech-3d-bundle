#!/usr/bin/env python3
"""lint_io.py: cổng kiểm Đầu vào / Đầu ra cho AI Agent dựng gói 3D (Python stdlib only).

  lint_io.py input  <config.json|intake_dir> [--strict] [--json]
  lint_io.py output <bundle_dir|zip> [--input <config_or_intake>] [--strict] [--fix] [--json]
  lint_io.py --selfcheck

Mỗi phát hiện có `agent_fix_hint` (cách sửa cho AI). Thiếu dữ liệu bắt buộc sinh thêm
`ask_user_prompt`: AI phải hỏi lại người dùng, tuyệt đối không tự bịa giá trị.
Exit code: 0 đạt, 1 có lỗi (hoặc cảnh báo khi --strict), 2 sai tham số / không đọc được.
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
import re
import shutil
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import package_cms_zip  # noqa: E402
import validate_bundle as vb  # noqa: E402

TYPOLOGIES = ("highrise", "lowrise", "mixed")
TOWER_DEFAULT_W = 30.0
TOWER_DEFAULT_D = 30.0
OVERLAP_MAX_RATIO = 0.05
LABEL_MIN_DISTANCE_M = 3.0
ORIGIN_DRIFT_DEG = 0.0001
SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
PLACEHOLDER_RE = re.compile(
    r"\b(?:TODO|TBD|FIXME)\b|\blorem\b|example\.(?:com|org|net)|<[A-Za-z_][A-Za-z0-9_ -]{0,30}>", re.I)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?<![\w.])(?:\+84|0084|0)(?:[\s.-]?\d){9,10}(?![\w.])|(?<![\w.])\+\d{1,3}(?:[\s.-]?\d){8,12}(?![\w.])")
PII_KEYS = {"contacts", "email", "phone", "phone_number", "mobile", "zalo", "full_name", "employee_id",
            "sales_staff", "customer_name", "customer_phone", "buyer", "buyer_name"}
LIVE_KEYS = set(vb.FORBIDDEN_LIVE_KEYS) | {"listed_price"}
LEAK_KEYS = PII_KEYS | LIVE_KEYS
SKIP_SCAN_KEYS = {"osm_context", "source_base_url"}
NON_PROD_SOURCE_RE = re.compile(
    r"(?:^|[/:.-])(?:localhost|127\.0\.0\.1|0\.0\.0\.0|staging|stg|dev)(?:$|[/:.-])"
    r"|\.(?:railway\.app|local|orb\.local|test|invalid|example\.(?:com|org|net))(?:$|[/:])"
    r"|://(?:[A-Za-z0-9-]+\.)?example\.(?:com|org|net)(?:$|[/:])",
    re.I,
)

# ---------------------------------------------------------------------------------------------
# Gợi ý sửa cho AI Agent (mọi mã đều phải có)
# ---------------------------------------------------------------------------------------------
HINTS = {
    "INPUT_JSON_PARSE": "Fix the JSON syntax of the input file. Do not replace unreadable data with invented content.",
    "INPUT_MISSING_REQUIRED": "STOP. Ask the user for the missing value (use ask_user_prompt). Never invent, default or copy it from another project.",
    "INPUT_SLUG_INVALID": "Use a slug of letters, digits, '-' or '_' only (it becomes the zip name). Ask the user if unsure.",
    "INPUT_COORD_INVALID": "lat must be a number in [-90, 90] and lng in [-180, 180]. Re-read the source map or ask the user for the real coordinates.",
    "INPUT_COORD_SWAPPED": "lat and lng look swapped (lat is outside [-90, 90]). Put the latitude in lat and the longitude in lng, then re-lint.",
    "INPUT_COORD_ZERO_ISLAND": "(0, 0) is a placeholder in the ocean, not a project location. Ask the user for the real origin coordinates.",
    "INPUT_COORD_LOW_PRECISION": "Origin lat/lng are rounded to <= 2 decimal places (> 1 km drift, typical of dev/staging placeholders). Pull exact coordinates (>= 4 decimals) from the Production API or ask the user.",
    "INPUT_NON_PROD_SOURCE": "Input data was pulled from a non-production or placeholder endpoint (dev/staging/localhost/railway.app/example.com). Always run read-only GET intake against the authoritative Production API, and reserve dev/staging/local strictly for uploading/testing the generated .zip.",
    "INPUT_PLACEHOLDER_HALLUCINATION": "Replace the placeholder text (TODO, TBD, lorem, example.com, <slug>) with real values from the user, or remove the field.",
    "INPUT_PII_OR_LIVE_LEAK": "Delete this key or value from the input. Personal data and live data (price, status, stock) never enter the bundle; the viewer reads them from your API at runtime. Do not rename the key to bypass the lint.",
    "INPUT_FLOOR_GEOMETRY_INVALID": "Give every floor a unique key, height_m > 0 and a base_m that starts at or above the top of the previous floor.",
    "INPUT_POLYGON_INVALID": "Use a simple polygon of at least 3 distinct [x, z] vertices that does not cross itself and stays inside width_m x depth_m of the building (coordinates relative to center_m).",
    "INPUT_AXIS_OVERLAP_2D": "Two axis polygons of one building overlap by more than 5%. Redraw them so they only share edges, or ask the user for the correct floorplan.",
    "INPUT_DUPLICATE_UNIT_CODE": "Unit codes must be unique (case-insensitive, after node-name normalisation). Rename or drop the duplicate; ask the user which one is right.",
    "OUTPUT_CONTRACT_MISSING_FILE": "Re-run generate_bundle.py (or package_cms_zip.py for the zip) so the bundle holds behavior.json, project.glb, context.glb (when declared) and the reports.",
    "OUTPUT_UNIT_OVERLAP_2D": "Two UNIT__ plates on the same floor or zone overlap by more than 5% in plan. Fix the axis polygons or lot sizes in the input and regenerate.",
    "OUTPUT_PARCEL_CROSSES_TRUNK_ROAD": "map_base.parcel_polygon_lnglat straddles across an OpenStreetMap motorway, trunk or primary highway. Rotate and offset the parcel onto the real site beside the highway (keeping origin_geo inside the entrance edge) and regenerate.",
    "OUTPUT_CONTEXT_SYNTHETIC_SLAB": "context.glb contains a fabricated CONTEXT__park or CONTEXT__water mesh when osm_context has zero parks or water bodies. Regenerate with generate_bundle.py v1.6+ so only real OSM polygons and waterway ribbons are emitted.",
    "OUTPUT_LOWRISE_UNIT_CAMERA_MISSING": "A low-rise unit in behavior.json is missing focus_camera or view_override (eye_m, look_direction_deg), so 'Bay toi' / 'View tu can' / direct 3D click cannot target the house. Regenerate with generate_bundle.py v1.6.1+.",
    "OUTPUT_LABEL_ANCHOR_COLLISION": "Two label anchors or amenity positions are closer than 3 m and the labels will stack. Move one of them in the input and regenerate.",
    "OUTPUT_SHELL_NO_MR_TEXTURE": "A BLDG__*__SHELL or ZONE__*__MASS material has no metallicRoughnessTexture, so glass and stone read as one flat surface. Regenerate with generate_bundle.py v2.2+ (material_recipes.derive_pbr_maps).",
    "OUTPUT_NO_VERTEX_AO": "A visible BLDG__*, DECOR__* or ZONE__*__MASS primitive has no COLOR_0 vertex AO, so building bases look as bright as roofs. Regenerate with generate_bundle.py v2.2+ or run scripts/vertex_ao.py <project.glb>.",
    "OUTPUT_TREE_BLEND_NOT_MASK": "DECOR__trees uses alphaMode BLEND; foliage must use MASK (alphaCutoff 0.5) so depth sorting and shadows stay correct. Regenerate with generate_bundle.py v2.2+.",
    "OUTPUT_CONTEXT_ALL_BLEND": "Every material in context.glb is alphaMode BLEND; surrounding buildings, roads and parks should be OPAQUE so they write depth and receive fog. Regenerate context.glb with generate_bundle.py v2.2+.",
    "GLB_CONTEXT_ALL_BLEND": "context.glb has only BLEND materials (transparent surroundings). Regenerate it with generate_bundle.py v2.2+ so materials are OPAQUE.",
    "OUTPUT_AXIS_FOOTPRINT_MISSING": "Every highrise building axis should declare footprint_xz_m (world XZ polygon) so floor-cut renders 0.16 grey sold-out overlays and locks raycast clicks. Regenerate with generate_bundle.py.",
    "REF_AXIS_FLOOR_MISSING": "Every key in buildings[].axes[].floor_keys must match a key in buildings[].floors[]. Fix floor_keys in the input and regenerate.",
    "AMENITY_PICK_AABB_INVALID": "amenities.items[].pick_aabb_m must be [[min_x,min_y,min_z],[max_x,max_y,max_z]] with min < max on all axes. Regenerate with generate_bundle.py.",
    "IO_SLUG_MISMATCH": "behavior.json project_ref.slug differs from the input slug. Regenerate from the input instead of editing the slug by hand.",
    "IO_ORIGIN_DRIFT": "origin_geo drifted more than 0.0001 degrees from the input. Regenerate; never retype coordinates.",
    "IO_BUILDING_MISSING": "A building or zone from the input is absent from the output. Regenerate from the input.",
    "IO_BUILDING_HALLUCINATED": "The output holds a building or zone that is not in the input. Remove it or add it to the input after asking the user.",
    "IO_FLOOR_COUNT_MISMATCH": "A building has a different number of floors than the input. Regenerate from the input.",
    "IO_UNIT_DROPPED": "A unit from the input is missing in the output. Regenerate and check the unit codes.",
    "IO_UNIT_HALLUCINATED": "The output holds a unit that is not in the input. Regenerate from the input.",
    "IO_AMENITY_DROPPED": "An amenity from the input is missing in the output. Regenerate and check the amenity keys.",
    "ASSET_SHA256_MISMATCH": "Metadata is stale. Run `lint_io.py output <bundle_dir> --fix` to rewrite sha256, bytes and triangles from the real .glb.",
    "ASSET_BYTES_MISMATCH": "Metadata is stale. Run `lint_io.py output <bundle_dir> --fix`.",
    "UNIT_PICK_AABB_MISSING": "Run `lint_io.py output <bundle_dir> --fix` to copy pick_aabb_m from the UNIT__ world AABB.",
    "UNIT_PICK_AABB_MISMATCH": "Run `lint_io.py output <bundle_dir> --fix` to copy pick_aabb_m from the UNIT__ world AABB.",
    "UNIT_PICK_AABB_INVALID": "Run `lint_io.py output <bundle_dir> --fix` to rewrite pick_aabb_m from the .glb.",
    "CAMERA_POSE_INCONSISTENT": "Run `lint_io.py output <bundle_dir> --fix` to recompute pitch_deg and bearing_deg from position_m and target_m.",
    "FORBIDDEN_LIVE_KEY": "Run `lint_io.py output <bundle_dir> --fix` to delete the live or personal key, then fix the input that produced it.",
    "ZIP_MISSING": "Run `python3 scripts/package_cms_zip.py <bundle_dir>` to build the flat <slug>-bundle.zip.",
    "BEHAVIOR_JSON_PARSE": "behavior.json is not valid JSON. Regenerate the bundle from the input.",
    "LOCALHOST_STRING": "Remove the localhost string; bundles must not hold environment URLs.",
}
PREFIX_HINTS = (
    ("INPUT_", "Fix the input as described in the message, ask the user when a value is unknown, then re-run lint_io.py input."),
    ("GLB_", "The .glb is malformed or uses a forbidden feature. Regenerate it with generate_bundle.py; do not hand-edit binaries."),
    ("ZIP_", "Rebuild the archive with `python3 scripts/package_cms_zip.py <bundle_dir>` (flat root, no symlinks, no junk files)."),
    ("BUDGET_", "Reduce triangles, texture size or draw calls in the input geometry, regenerate, then re-lint."),
    ("ASSET_", "Fix the asset reference or run `lint_io.py output <bundle_dir> --fix` for stale metadata, then regenerate if the file is missing."),
    ("UNIT_", "Units and UNIT__ nodes must match 1:1 with the right parents and shapes. Regenerate from the input."),
    ("FLOOR_", "FLOOR__ nodes must exist per floor, stay hidden, keep exterior facade and slab. Regenerate from the input."),
    ("BLDG_", "Each building needs a visible BLDG__<key>__SHELL with a facade texture. Regenerate from the input."),
    ("ZONE_", "Each zone needs its ZONE__ node. Regenerate from the input."),
    ("CONTEXT_", "context.glb may only hold CONTEXT__ nodes and must be declared in assets.context."),
    ("MAP_BASE_", "Align map_base (parcel, ground corners, camera) with origin_geo and the ground node. Regenerate from the input."),
    ("GROUND_", "Re-crop the ground image: no white border or text. Regenerate from the input."),
    ("SCHEMA_", "behavior.json must follow references/behavior-schema.json (schema_version MAJOR.MINOR, MAJOR = 1). Regenerate."),
    ("CAMERA_", "Fix camera constraints and bounds in the input, then regenerate or run `--fix` for pose angles."),
    ("REF_", "A reference points to a missing building, floor, axis, zone or tour point. Fix the key in the input and regenerate."),
    ("AMENITY_", "Fix the amenity geometry, focus_camera or pick_aabb_m in the input and regenerate."),
    ("FORBIDDEN_", "Remove the forbidden key; live, slice and route data are fetched at runtime, never baked."),
    ("NODE_", "Node names use [A-Za-z0-9_-] joined by '__', are unique and non-empty. Regenerate from the input."),
    ("TYPOLOGY_", "Typology and buildings/zones must agree (highrise needs buildings, lowrise needs zones)."),
    ("SUN_", "Set sun.default_mode to one of sun.modes."),
    ("OUTPUT_", "Regenerate the bundle from a clean input and re-lint."),
    ("IO_", "Regenerate the bundle from the input so output preserves it."),
)
DEFAULT_HINT = "Run `python3 scripts/validate_bundle.py <bundle_dir> --json`, read `path` and `message`, fix the input and regenerate."


def hint_for(code: str) -> str:
    if code in HINTS:
        return HINTS[code]
    for prefix, hint in PREFIX_HINTS:
        if code.startswith(prefix):
            return hint
    return DEFAULT_HINT


def _ask(vi: str, en: str) -> str:
    return "%s (EN: %s) Hỏi người dùng, không tự đoán / Ask the user, do not guess." % (vi, en)


class LintReport(vb.Report):
    def __init__(self) -> None:
        super().__init__()
        self.applied_fixes: list[dict] = []

    def add(self, level: str, code: str, msg: str, path: str | None = None, hint: str | None = None, ask: str | None = None) -> None:
        item = {"level": level, "code": code, "message": msg, "path": path, "agent_fix_hint": hint or hint_for(code)}
        if ask:
            item["ask_user_prompt"] = ask
        self.findings.append(item)

    def error(self, code, msg, path=None, hint=None, ask=None):  # type: ignore[override]
        self.add("error", code, msg, path, hint, ask)

    def warn(self, code, msg, path=None, hint=None, ask=None):  # type: ignore[override]
        self.add("warning", code, msg, path, hint, ask)

    def ok(self, strict: bool = False) -> bool:
        return not self.errors and not (strict and self.warnings)

    def merge(self, other: vb.Report) -> None:
        seen = {(f["code"], f.get("path"), f["message"]) for f in self.findings}
        for f in other.findings:
            key = (f["code"], f.get("path"), f["message"])
            if key not in seen:
                seen.add(key)
                self.add(f["level"], f["code"], f["message"], f.get("path"))
        for k, v in other.measurements.items():
            self.measurements.setdefault(k, v)

    def asks(self) -> list[str]:
        return list(dict.fromkeys(f["ask_user_prompt"] for f in self.findings if f.get("ask_user_prompt")))

    def to_dict(self, mode: str, target: str, strict: bool) -> dict:
        out = {"mode": mode, "target": target, "ok": self.ok(strict), "strict": strict,
               "errors": len(self.errors), "warnings": len(self.warnings),
               "findings": self.findings, "ask_user": self.asks()}
        if mode == "output":
            out["applied_fixes"] = self.applied_fixes
            out["measurements"] = self.measurements
        return out


# ---------------------------------------------------------------------------------------------
# Tiện ích hình học & kiểu
# ---------------------------------------------------------------------------------------------
def _num(v) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(v) else None
    if isinstance(v, str) and v.strip():
        try:
            f = float(v)
        except ValueError:
            return None
        return f if math.isfinite(f) else None
    return None


def _dicts(v) -> list[dict]:
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _blank(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _area(poly: list) -> float:
    s = 0.0
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def _orient(a, b, c) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_seg(a, b, c) -> bool:
    return min(a[0], b[0]) - 1e-9 <= c[0] <= max(a[0], b[0]) + 1e-9 and min(a[1], b[1]) - 1e-9 <= c[1] <= max(a[1], b[1]) + 1e-9


def _seg_cross(p1, p2, p3, p4) -> bool:
    d1, d2, d3, d4 = _orient(p3, p4, p1), _orient(p3, p4, p2), _orient(p1, p2, p3), _orient(p1, p2, p4)
    if ((d1 > 0 > d2) or (d1 < 0 < d2)) and ((d3 > 0 > d4) or (d3 < 0 < d4)):
        return True
    return ((abs(d1) < 1e-9 and _on_seg(p3, p4, p1)) or (abs(d2) < 1e-9 and _on_seg(p3, p4, p2))
            or (abs(d3) < 1e-9 and _on_seg(p1, p2, p3)) or (abs(d4) < 1e-9 and _on_seg(p1, p2, p4)))


def _self_intersects(pts: list) -> bool:
    n = len(pts)
    for i in range(n):
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):
                continue
            if _seg_cross(pts[i], pts[(i + 1) % n], pts[j], pts[(j + 1) % n]):
                return True
    return False


def _parse_polygon(raw) -> list[tuple[float, float]] | None:
    if not isinstance(raw, list):
        return None
    pts: list[tuple[float, float]] = []
    for p in raw:
        if not isinstance(p, (list, tuple)) or len(p) < 2:
            return None
        x, z = _num(p[0]), _num(p[1])
        if x is None or z is None:
            return None
        pts.append((x, z))
    if len(pts) > 3 and pts[0] == pts[-1]:
        pts = pts[:-1]
    return pts


def _polygon_overlap_ratio(a: list, b: list, grid: int = 48) -> float:
    lo_x, hi_x = max(min(p[0] for p in a), min(p[0] for p in b)), min(max(p[0] for p in a), max(p[0] for p in b))
    lo_z, hi_z = max(min(p[1] for p in a), min(p[1] for p in b)), min(max(p[1] for p in a), max(p[1] for p in b))
    if lo_x >= hi_x or lo_z >= hi_z:
        return 0.0
    hits = 0
    for i in range(grid):
        for j in range(grid):
            pt = (lo_x + (i + 0.5) * (hi_x - lo_x) / grid, lo_z + (j + 0.5) * (hi_z - lo_z) / grid)
            if vb.point_in_polygon(pt, a) and vb.point_in_polygon(pt, b):
                hits += 1
    inter = hits / float(grid * grid) * (hi_x - lo_x) * (hi_z - lo_z)
    return inter / max(1e-9, min(_area(a), _area(b)))


def _safe_node_id(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "-", str(raw).strip())


# ---------------------------------------------------------------------------------------------
# Nạp đầu vào (file config hoặc thư mục intake), KHÔNG điền giá trị mặc định thay người dùng
# ---------------------------------------------------------------------------------------------
class InputLoadError(Exception):
    pass


class InputLintError(Exception):
    def __init__(self, report: LintReport):
        super().__init__("input lint failed")
        self.report = report


def _read_json(path: str, default):
    if not os.path.isfile(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError) as exc:
        raise InputLoadError("%s: %s" % (os.path.basename(path), exc)) from exc


def _derive_intake_cfg(d: str) -> tuple[dict, list[str], list[str]]:
    project = _read_json(os.path.join(d, "project.json"), {})
    units = _dicts(_read_json(os.path.join(d, "units.json"), []))
    manifest = _read_json(os.path.join(d, "intake-manifest.json"), {})
    project = project if isinstance(project, dict) else {}
    manifest = manifest if isinstance(manifest, dict) else {}
    mo = manifest.get("origin_geo") if isinstance(manifest.get("origin_geo"), dict) else {}
    cfg: dict = {}
    slug = project.get("slug") or manifest.get("slug")
    if slug:
        cfg["slug"] = slug
    if not _blank(manifest.get("source_base_url")):
        cfg["source_base_url"] = str(manifest["source_base_url"])
    lat = project.get("latitude") if not _blank(project.get("latitude")) else mo.get("lat")
    lng = project.get("longitude") if not _blank(project.get("longitude")) else mo.get("lng")
    if lat is not None or lng is not None:
        cfg["origin_geo"] = {"lat": lat, "lng": lng}
    typ = manifest.get("typology") or (("lowrise" if any(u.get("zone") for u in units) else "highrise") if units else None)
    if typ:
        cfg["typology"] = typ
    issues: list[str] = []
    by_b: dict[str, list[dict]] = {}
    by_z: dict[str, list[dict]] = {}
    for i, u in enumerate(units):
        if u.get("building") and not _blank(u.get("floor")) and not _blank(u.get("axis")):
            by_b.setdefault(str(u["building"]), []).append(u)
        elif u.get("zone"):
            by_z.setdefault(str(u["zone"]), []).append(u)
        else:
            issues.append("$.units[%d]: thiếu building+floor+axis hoặc zone, căn sẽ bị bỏ khỏi gói" % i)
    if by_b:
        def _fl_sort_key(fk: str):
            m_num = re.fullmatch(r"([A-Za-z]*)(\d+)", fk)
            return (0, m_num.group(1), int(m_num.group(2))) if m_num else (1, fk, 0)
        cfg["buildings"] = [{"key": bk,
                             "floors": [{"key": fk, "base_m": round(i * 3.3, 2), "height_m": 3.3} for i, fk in enumerate(sorted({str(u["floor"]) for u in bu}, key=_fl_sort_key))],
                             "axes": [{"key": ak} for ak in sorted({str(u["axis"]) for u in bu}, key=_fl_sort_key)],
                             "units": bu}
                            for bk, bu in sorted(by_b.items())]
    if by_z:
        cfg["zones"] = [{"key": zk, "units": zu} for zk, zu in sorted(by_z.items())]
    _apply_layout_floors_axes(cfg, _read_json(os.path.join(d, "site_plan.json"), None))
    raw_codes = [str(u["unit_code"]).strip().upper() for u in units if not _blank(u.get("unit_code"))]
    return cfg, issues, raw_codes


def _apply_layout_floors_axes(cfg: dict, site_plan) -> None:
    layout = site_plan.get("buildings_layout") if isinstance(site_plan, dict) else None
    if not isinstance(layout, dict):
        return
    for b in _dicts(cfg.get("buildings")):
        spec = layout.get(str(b.get("key")))
        if not isinstance(spec, dict):
            continue
        floors = [f for f in _dicts(spec.get("floors")) if not _blank(f.get("key"))]
        if floors:
            b["floors"] = [{"key": str(f["key"]), "base_m": f.get("base_m"), "height_m": f.get("height_m")} for f in floors]
        axes = [a for a in _dicts(spec.get("axes")) if not _blank(a.get("key"))]
        if axes:
            b["axes"] = [{"key": str(a["key"])} for a in axes]


def load_input(path: str) -> dict:
    """Trả {cfg, scan, issues, raw_unit_codes, osm_context}; scan = các cây JSON thô cần quét PII/placeholder."""
    if os.path.isdir(path):
        cfg, issues, raw_codes = _derive_intake_cfg(path)
        osm_ctx = _read_json(os.path.join(path, "osm_context.json"), None)
        scan = [(fn, _read_json(os.path.join(path, fn), None)) for fn in ("project.json", "units.json", "buildings.json", "intake-manifest.json")]
        return {
            "cfg": cfg,
            "scan": [(n, o) for n, o in scan if o is not None],
            "issues": issues,
            "raw_unit_codes": raw_codes,
            "osm_context": osm_ctx if isinstance(osm_ctx, dict) else None,
        }
    cfg = _read_json(path, None) if os.path.isfile(path) else None
    if not isinstance(cfg, dict):
        raise InputLoadError("%s: không phải file JSON object" % os.path.basename(path))
    osm_ctx = cfg.get("osm_context") if isinstance(cfg.get("osm_context"), dict) else None
    return {"cfg": cfg, "scan": [("config", cfg)], "issues": [], "raw_unit_codes": [], "osm_context": osm_ctx}


# ---------------------------------------------------------------------------------------------
# lint input
# ---------------------------------------------------------------------------------------------
def _check_required(cfg: dict, issues: list[str], rep: LintReport) -> None:
    slug = cfg.get("slug")
    if _blank(slug):
        rep.error("INPUT_MISSING_REQUIRED", "thiếu slug dự án", "$.slug", ask=_ask("Slug (mã ngắn) của dự án là gì?", "What is the project slug?"))
    elif not isinstance(slug, str) or not SLUG_RE.match(slug):
        rep.error("INPUT_SLUG_INVALID", "slug %r chỉ được gồm chữ, số, '-' hoặc '_'" % (slug,), "$.slug")
    og = cfg.get("origin_geo") if isinstance(cfg.get("origin_geo"), dict) else {}
    for k, label in (("lat", "vĩ độ"), ("lng", "kinh độ")):
        if _blank(og.get(k)):
            rep.error("INPUT_MISSING_REQUIRED", "thiếu origin_geo.%s" % k, "$.origin_geo.%s" % k,
                      ask=_ask("Tọa độ gốc dự án: %s (origin_geo.%s) là bao nhiêu?" % (label, k), "What is the project origin %s?" % k))
    typ = cfg.get("typology")
    if typ not in TYPOLOGIES:
        rep.error("INPUT_MISSING_REQUIRED", "thiếu hoặc sai typology (%r), cần một trong %s" % (typ, "/".join(TYPOLOGIES)), "$.typology",
                  ask=_ask("Dự án là cao tầng (highrise), thấp tầng (lowrise) hay hỗn hợp (mixed)?", "Is the project highrise, lowrise or mixed?"))
    if typ in ("highrise", "mixed") and not _dicts(cfg.get("buildings")):
        rep.error("INPUT_MISSING_REQUIRED", "typology %s cần buildings[] không rỗng" % typ, "$.buildings",
                  ask=_ask("Dự án có những tòa nào (mã, số tầng, các trục căn)?", "Which buildings, floors and axes does the project have?"))
    if typ in ("lowrise", "mixed") and not _dicts(cfg.get("zones")):
        rep.error("INPUT_MISSING_REQUIRED", "typology %s cần zones[] không rỗng" % typ, "$.zones",
                  ask=_ask("Dự án có những phân khu nào và mã căn của từng phân khu?", "Which zones and unit codes does the project have?"))
    for msg in issues:
        rep.error("INPUT_MISSING_REQUIRED", msg, msg.split(":")[0], ask=_ask("Căn này thuộc tòa/tầng/trục hay phân khu nào?", "Which building/floor/axis or zone does this unit belong to?"))
    for bi, b in enumerate(_dicts(cfg.get("buildings"))):
        _check_building_required(b, "$.buildings[%d]" % bi, rep)
    for zi, z in enumerate(_dicts(cfg.get("zones"))):
        if _blank(z.get("key")):
            rep.error("INPUT_MISSING_REQUIRED", "zones[%d] thiếu key" % zi, "$.zones[%d].key" % zi, ask=_ask("Mã phân khu là gì?", "What is the zone key?"))
        if not _dicts(z.get("units")):
            rep.error("INPUT_MISSING_REQUIRED", "zones[%d] không có căn nào" % zi, "$.zones[%d].units" % zi, ask=_ask("Phân khu này có những căn nào?", "Which units does this zone have?"))


def _check_building_required(b: dict, path: str, rep: LintReport) -> None:
    if _blank(b.get("key")):
        rep.error("INPUT_MISSING_REQUIRED", "%s thiếu key" % path, path + ".key", ask=_ask("Mã tòa là gì?", "What is the building key?"))
    for field, label in (("floors", "tầng"), ("axes", "trục căn")):
        if not _dicts(b.get(field)):
            rep.error("INPUT_MISSING_REQUIRED", "%s thiếu %s[]" % (path, field), "%s.%s" % (path, field),
                      ask=_ask("Tòa %s có những %s nào?" % (b.get("key") or "?", label), "Which %s does building %s have?" % (field, b.get("key") or "?")))
    for ai, ax in enumerate(_dicts(b.get("axes"))):
        if _blank(ax.get("key")):
            rep.error("INPUT_MISSING_REQUIRED", "%s.axes[%d] thiếu key" % (path, ai), "%s.axes[%d].key" % (path, ai), ask=_ask("Mã trục căn là gì?", "What is the axis key?"))
    for fi, f in enumerate(_dicts(b.get("floors"))):
        if _blank(f.get("key")):
            rep.error("INPUT_MISSING_REQUIRED", "%s.floors[%d] thiếu key" % (path, fi), "%s.floors[%d].key" % (path, fi), ask=_ask("Mã tầng là gì?", "What is the floor key?"))


def _check_latlng(lat, lng, path: str, rep: LintReport, check_precision: bool = False) -> None:
    la, ln = _num(lat), _num(lng)
    if _blank(lat) or _blank(lng):
        return
    if la is None or ln is None:
        rep.error("INPUT_COORD_INVALID", "toạ độ không phải số hữu hạn: lat=%r lng=%r" % (lat, lng), path)
    elif abs(la) < 1e-6 and abs(ln) < 1e-6:
        rep.error("INPUT_COORD_ZERO_ISLAND", "toạ độ (0, 0) là điểm giữ chỗ giữa biển", path,
                  ask=_ask("Tọa độ thật của dự án (lat, lng) là gì?", "What are the real project coordinates?"))
    elif abs(la) > 90 and abs(ln) <= 90:
        rep.error("INPUT_COORD_SWAPPED", "lat=%s nằm ngoài [-90, 90] trong khi lng=%s hợp lệ làm vĩ độ: nghi đảo lat/lng" % (la, ln), path)
    elif abs(la) > 90 or abs(ln) > 180:
        rep.error("INPUT_COORD_INVALID", "toạ độ ngoài miền hợp lệ: lat=%s lng=%s" % (la, ln), path)
    elif check_precision and abs(round(la, 2) - la) < 1e-7 and abs(round(ln, 2) - ln) < 1e-7:
        rep.error("INPUT_COORD_LOW_PRECISION",
                  "toạ độ gốc lat=%s, lng=%s bị làm tròn thô <= 2 chữ số thập phân (sai số > 1 km, thường từ bản nháp dev/staging)" % (la, ln),
                  path,
                  ask=_ask("Tọa độ chính xác (>= 4 chữ số thập phân) của dự án trên hệ thống Production là gì?",
                           "What are the exact Production project coordinates (>= 4 decimal places)?"))


def _check_source_origin(cfg: dict, rep: LintReport) -> None:
    src = cfg.get("source_base_url")
    if isinstance(src, str) and src.strip() and NON_PROD_SOURCE_RE.search(src.strip()):
        rep.error("INPUT_NON_PROD_SOURCE",
                  "nguồn kéo dữ liệu %r là máy chủ thử nghiệm/cục bộ; bước đọc đầu vào (GET) bắt buộc trỏ vào API Production chuẩn" % src.strip(),
                  "$.source_base_url",
                  ask=_ask("URL API Production chính thức để kéo dữ liệu gốc (chỉ đọc GET) là gì?",
                           "What is the authoritative Production public API base URL for read-only intake?"))


def _check_coordinates(cfg: dict, rep: LintReport) -> None:
    og = cfg.get("origin_geo")
    if isinstance(og, dict):
        _check_latlng(og.get("lat"), og.get("lng"), "$.origin_geo", rep, check_precision=True)
    for gi, g in enumerate(_dicts((cfg.get("connectivity_groups") or []))):
        for pi, p in enumerate(_dicts(g.get("points"))):
            _check_latlng(p.get("lat"), p.get("lng"), "$.connectivity_groups[%d].points[%d]" % (gi, pi), rep)
    parcel = cfg.get("parcel_polygon_lnglat")
    if parcel is not None:
        pts = _parse_polygon(parcel)
        if pts is None or len(pts) < 3 or _area(pts) < 1e-12 or _self_intersects(pts):
            rep.error("INPUT_POLYGON_INVALID", "parcel_polygon_lnglat phải là đa giác đơn >= 3 đỉnh [lng, lat], không tự cắt", "$.parcel_polygon_lnglat")
        else:
            for i, (lng, lat) in enumerate(pts):
                _check_latlng(lat, lng, "$.parcel_polygon_lnglat[%d]" % i, rep)


def _iter_values(obj, path: str = "$"):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in SKIP_SCAN_KEYS:
                continue
            yield path, k, v
            yield from _iter_values(v, "%s.%s" % (path, k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            if isinstance(v, str):
                yield "%s[%d]" % (path, i), None, v
            else:
                yield from _iter_values(v, "%s[%d]" % (path, i))


def _check_text_scan(scan: list, rep: LintReport) -> None:
    for name, obj in scan:
        root = "$" if name == "config" else "%s:$" % name
        for path, key, value in _iter_values(obj, root):
            if isinstance(key, str) and key.lower() in LEAK_KEYS:
                rep.error("INPUT_PII_OR_LIVE_LEAK", "khoá '%s' (dữ liệu cá nhân / giá / trạng thái / tồn kho) không được đưa vào đầu vào" % key, "%s.%s" % (path, key))
            if not isinstance(value, str):
                continue
            if PLACEHOLDER_RE.search(value):
                rep.error("INPUT_PLACEHOLDER_HALLUCINATION", "giá trị giữ chỗ / bịa: %r" % value[:60], "%s.%s" % (path, key) if key else path)
            if EMAIL_RE.search(value) or (_num(value) is None and PHONE_RE.search(value)):
                rep.error("INPUT_PII_OR_LIVE_LEAK", "giá trị giống email / số điện thoại: %r" % value[:40], "%s.%s" % (path, key) if key else path)


def _check_floors(b: dict, path: str, rep: LintReport) -> None:
    seen: set[str] = set()
    spans: list[tuple[float, float, str]] = []
    for fi, f in enumerate(_dicts(b.get("floors"))):
        fp = "%s.floors[%d]" % (path, fi)
        key = str(f.get("key"))
        if key in seen:
            rep.error("INPUT_FLOOR_GEOMETRY_INVALID", "trùng key tầng %r" % key, fp + ".key")
        seen.add(key)
        base, height = _num(f.get("base_m")), _num(f.get("height_m"))
        if base is None or height is None:
            rep.error("INPUT_FLOOR_GEOMETRY_INVALID", "tầng %s thiếu base_m / height_m dạng số" % key, fp)
        elif height <= 0:
            rep.error("INPUT_FLOOR_GEOMETRY_INVALID", "tầng %s có height_m=%s <= 0" % (key, height), fp + ".height_m")
        else:
            spans.append((base, base + height, key))
    spans.sort()
    for prev, cur in zip(spans, spans[1:]):
        if cur[0] < prev[1] - 0.01:
            rep.error("INPUT_FLOOR_GEOMETRY_INVALID", "tầng %s (từ %.2fm) chồng lên tầng %s (đến %.2fm) theo trục Y" % (cur[2], cur[0], prev[2], prev[1]), path + ".floors")


def _check_axes(b: dict, path: str, rep: LintReport) -> None:
    half_w = (_num(b.get("width_m")) or TOWER_DEFAULT_W) / 2.0
    half_d = (_num(b.get("depth_m")) or TOWER_DEFAULT_D) / 2.0
    raw_bpoly = b.get("polygon_m") if b.get("polygon_m") is not None else b.get("footprint_xz_m")
    if raw_bpoly is not None:
        bp_key = "polygon_m" if b.get("polygon_m") is not None else "footprint_xz_m"
        bpts = _parse_polygon(raw_bpoly)
        if bpts is None or len(bpts) < 3 or len(set(bpts)) < 3 or _area(bpts) < 1e-6:
            rep.error("INPUT_POLYGON_INVALID", "tòa %s: %s phải có >= 3 đỉnh [x, z] khác nhau và diện tích > 0" % (b.get("key"), bp_key), "%s.%s" % (path, bp_key))
        elif _self_intersects(bpts):
            rep.error("INPUT_POLYGON_INVALID", "tòa %s: %s tự cắt" % (b.get("key"), bp_key), "%s.%s" % (path, bp_key))
        elif bp_key == "polygon_m":
            half_w = max(half_w, max(abs(x) for x, _ in bpts))
            half_d = max(half_d, max(abs(z) for _, z in bpts))
        else:
            cx, cz = (b.get("center_m") or [0.0, 0.0])[:2]
            cx_f, cz_f = _num(cx) or 0.0, _num(cz) or 0.0
            half_w = max(half_w, max(abs(x - cx_f) for x, _ in bpts))
            half_d = max(half_d, max(abs(z - cz_f) for _, z in bpts))
    floor_keys = {str(f.get("key")) for f in _dicts(b.get("floors"))}
    polys: list[tuple[str, list]] = []
    for ai, ax in enumerate(_dicts(b.get("axes"))):
        if isinstance(ax.get("floor_keys"), list):
            for fk in ax["floor_keys"]:
                if floor_keys and str(fk) not in floor_keys:
                    rep.error("REF_AXIS_FLOOR_MISSING", "trục %s: floor_keys chứa tầng %r không thuộc tòa %s" % (ax.get("key"), fk, b.get("key")), "%s.axes[%d].floor_keys" % (path, ai))
        if ax.get("polygon_m") is None:
            continue
        ap = "%s.axes[%d].polygon_m" % (path, ai)
        pts = _parse_polygon(ax["polygon_m"])
        if pts is None or len(pts) < 3 or len(set(pts)) < 3 or _area(pts) < 1e-6:
            rep.error("INPUT_POLYGON_INVALID", "trục %s: polygon_m phải có >= 3 đỉnh [x, z] khác nhau và diện tích > 0" % ax.get("key"), ap)
        elif _self_intersects(pts):
            rep.error("INPUT_POLYGON_INVALID", "trục %s: polygon_m tự cắt" % ax.get("key"), ap)
        elif any(abs(x) > half_w + 0.01 or abs(z) > half_d + 0.01 for x, z in pts):
            rep.error("INPUT_POLYGON_INVALID", "trục %s: polygon_m tràn khỏi kích thước biên tòa (%.1f x %.1f)" % (ax.get("key"), half_w * 2, half_d * 2), ap)
        else:
            polys.append((str(ax.get("key")), pts))
    for i in range(len(polys)):
        for j in range(i + 1, len(polys)):
            ratio = _polygon_overlap_ratio(polys[i][1], polys[j][1])
            if ratio > OVERLAP_MAX_RATIO:
                rep.error("INPUT_AXIS_OVERLAP_2D", "trục %s và %s đè nhau %.0f%% diện tích (> 5%%)" % (polys[i][0], polys[j][0], ratio * 100), path + ".axes")


def expected_unit_codes(cfg: dict) -> list[str]:
    typ = cfg.get("typology")
    codes: list[str] = []
    if typ in ("highrise", "mixed"):
        for b in _dicts(cfg.get("buildings")):
            b_units = _dicts(b.get("units")) if isinstance(b.get("units"), list) else []
            if b_units:
                for u in b_units:
                    if not _blank(u.get("unit_code")):
                        codes.append(str(u["unit_code"]).strip().upper())
            else:
                for f in _dicts(b.get("floors")):
                    for ax in _dicts(b.get("axes")):
                        if isinstance(ax.get("floor_keys"), list) and ax["floor_keys"] and f.get("key") not in ax["floor_keys"]:
                            continue
                        codes.append(("%s-%s-%s" % (b.get("key"), f.get("key"), ax.get("key"))).upper())
    if typ in ("lowrise", "mixed"):
        for z in _dicts(cfg.get("zones")):
            for u in _dicts(z.get("units")):
                if not _blank(u.get("unit_code")):
                    codes.append(str(u["unit_code"]).strip().upper())
    return codes


def _check_duplicates(cfg: dict, raw_codes: list[str], rep: LintReport) -> None:
    for label, codes in (("cấu hình", expected_unit_codes(cfg)), ("danh sách căn thô", raw_codes)):
        dups = sorted({c for c in codes if codes.count(c) > 1})
        if dups:
            rep.error("INPUT_DUPLICATE_UNIT_CODE", "mã căn trùng trong %s: %s" % (label, ", ".join(dups[:20])), "$.units")
    nodes: dict[str, set[str]] = {}
    for c in expected_unit_codes(cfg):
        nodes.setdefault(_safe_node_id(c), set()).add(c)
    clash = sorted(n for n, cs in nodes.items() if len(cs) > 1)
    if clash:
        rep.error("INPUT_DUPLICATE_UNIT_CODE", "nhiều mã căn khác nhau cùng thành tên node UNIT__ sau chuẩn hoá: %s" % ", ".join(clash[:20]), "$.units")


def lint_input(source) -> LintReport:
    """source: đường dẫn file config / thư mục intake, hoặc dict config đã nạp."""
    rep = LintReport()
    try:
        data = load_input(source) if isinstance(source, str) else {"cfg": source, "scan": [("config", source)], "issues": [], "raw_unit_codes": []}
    except InputLoadError as exc:
        rep.error("INPUT_JSON_PARSE", "không đọc được đầu vào: %s" % exc)
        return rep
    cfg = data["cfg"]
    _check_required(cfg, data["issues"], rep)
    _check_source_origin(cfg, rep)
    _check_coordinates(cfg, rep)
    _check_text_scan(data["scan"], rep)
    for bi, b in enumerate(_dicts(cfg.get("buildings"))):
        _check_floors(b, "$.buildings[%d]" % bi, rep)
        _check_axes(b, "$.buildings[%d]" % bi, rep)
    _check_duplicates(cfg, data["raw_unit_codes"], rep)
    return rep


# ---------------------------------------------------------------------------------------------
# lint output
# ---------------------------------------------------------------------------------------------
def _walk_poses(obj, path="$"):
    if isinstance(obj, dict):
        if {"position_m", "target_m", "pitch_deg", "bearing_deg"} <= set(obj):
            yield path, obj
        for k, v in obj.items():
            yield from _walk_poses(v, "%s.%s" % (path, k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _walk_poses(v, "%s[%d]" % (path, i))


def _pose_angles(pos, tgt) -> tuple[float, float | None]:
    dx, dy, dz = (float(tgt[i]) - float(pos[i]) for i in range(3))
    h = math.hypot(dx, dz)
    pitch = round(math.degrees(math.atan2(h, -dy)), 2)
    return pitch, (round(math.degrees(math.atan2(dx, -dz)) % 360.0, 2) if h > 1e-6 else None)


def _fix_assets(bundle_dir: str, behavior: dict, fixes: list) -> None:
    for layer in ("project", "context"):
        a = (behavior.get("assets") or {}).get(layer)
        full = os.path.join(bundle_dir, a["path"]) if isinstance(a, dict) and isinstance(a.get("path"), str) else None
        if not full or not os.path.isfile(full):
            continue
        new = {"sha256": vb.sha256_file(full), "bytes": os.path.getsize(full)}
        try:
            gltf, binary, size = vb.read_glb(full)
            new["triangles"] = vb.analyze_glb(gltf, binary, size)["triangles"]
        except vb.GlbError:
            pass
        for k, v in new.items():
            if a.get(k) != v:
                fixes.append({"fix": "asset_metadata", "path": "$.assets.%s.%s" % (layer, k), "from": a.get(k), "to": v})
                a[k] = v


def _glb_analysis(bundle_dir: str, behavior: dict) -> dict:
    a = (behavior.get("assets") or {}).get("project")
    full = os.path.join(bundle_dir, a["path"]) if isinstance(a, dict) and isinstance(a.get("path"), str) else os.path.join(bundle_dir, "project.glb")
    try:
        gltf, binary, size = vb.read_glb(full)
        return vb.analyze_glb(gltf, binary, size)
    except (vb.GlbError, OSError, KeyError, ValueError):
        return {}


def _glb_nodes(bundle_dir: str, behavior: dict) -> dict:
    return _glb_analysis(bundle_dir, behavior).get("nodes") or {}


def _read_indices(gltf: dict, binary: bytes, acc_idx: int) -> list[int] | None:
    import struct as _st

    try:
        acc = gltf["accessors"][acc_idx]
        bv = gltf["bufferViews"][acc["bufferView"]]
        ctype = acc["componentType"]
        fmt, csize = {5121: ("B", 1), 5123: ("H", 2), 5125: ("I", 4)}[ctype]
        stride = bv.get("byteStride") or csize
        start = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
        return [int(_st.unpack_from("<" + fmt, binary, start + i * stride)[0]) for i in range(acc["count"])]
    except (KeyError, IndexError, TypeError, _st.error):
        return None


def _unit_triangles_xz(pa: dict, node_name: str) -> list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]] | None:
    info = (pa.get("nodes") or {}).get(node_name)
    gltf = pa.get("gltf")
    binary = pa.get("binary")
    if not info or not gltf or binary is None:
        return None
    idx = info["index"]
    nodes_list = gltf.get("nodes") or []
    parent_map = pa.get("node_parent") or {}
    chain = []
    cur = idx
    while cur is not None:
        chain.append(cur)
        cur = parent_map.get(cur)
    world = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]
    for ni in reversed(chain):
        world = vb._mat_mul(world, vb._node_local_matrix(nodes_list[ni]))
    mesh_idx = nodes_list[idx].get("mesh")
    if mesh_idx is None:
        return None
    tris_2d: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]] = []
    for prim in gltf["meshes"][mesh_idx].get("primitives", []):
        if prim.get("mode", 4) != 4:
            continue
        pos_acc = prim.get("attributes", {}).get("POSITION")
        if pos_acc is None:
            continue
        raw_pts = vb._read_positions(gltf, binary, pos_acc)
        if not raw_pts:
            continue
        w_pts = [
            (
                world[0][0] * x + world[0][1] * y + world[0][2] * z + world[0][3],
                world[2][0] * x + world[2][1] * y + world[2][2] * z + world[2][3],
            )
            for x, y, z in raw_pts
        ]
        idxs = _read_indices(gltf, binary, prim["indices"]) if "indices" in prim else list(range(len(w_pts)))
        if not idxs:
            continue
        for k in range(0, len(idxs) - 2, 3):
            a, b, c = w_pts[idxs[k]], w_pts[idxs[k + 1]], w_pts[idxs[k + 2]]
            area2 = abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]))
            if area2 > 1e-4:
                tris_2d.append((a, b, c))
    return tris_2d or None


def _pt_in_tri_2d(pt: tuple[float, float], tri: tuple[tuple[float, float], tuple[float, float], tuple[float, float]]) -> bool:
    a, b, c = tri
    d1 = (b[0] - a[0]) * (pt[1] - a[1]) - (b[1] - a[1]) * (pt[0] - a[0])
    d2 = (c[0] - b[0]) * (pt[1] - b[1]) - (c[1] - b[1]) * (pt[0] - b[0])
    d3 = (a[0] - c[0]) * (pt[1] - c[1]) - (a[1] - c[1]) * (pt[0] - c[0])
    return (d1 >= -1e-9 and d2 >= -1e-9 and d3 >= -1e-9) or (d1 <= 1e-9 and d2 <= 1e-9 and d3 <= 1e-9)


def _tris_overlap_ratio_2d(tris_a: list, tris_b: list, aabb_a: list, aabb_b: list, grid: int = 36) -> float:
    lo_x, hi_x = min(aabb_a[0][0], aabb_b[0][0]), max(aabb_a[1][0], aabb_b[1][0])
    lo_z, hi_z = min(aabb_a[0][2], aabb_b[0][2]), max(aabb_a[1][2], aabb_b[1][2])
    if lo_x >= hi_x or lo_z >= hi_z:
        return 0.0
    cnt_a = cnt_b = cnt_both = 0
    for i in range(grid):
        px = lo_x + (i + 0.5) * (hi_x - lo_x) / grid
        for j in range(grid):
            pt = (px, lo_z + (j + 0.5) * (hi_z - lo_z) / grid)
            in_a = any(_pt_in_tri_2d(pt, t) for t in tris_a)
            in_b = any(_pt_in_tri_2d(pt, t) for t in tris_b)
            if in_a:
                cnt_a += 1
            if in_b:
                cnt_b += 1
                if in_a:
                    cnt_both += 1
    denom = min(cnt_a, cnt_b)
    return (cnt_both / float(denom)) if denom > 0 else 0.0


def _fix_pick_aabb(behavior: dict, nodes: dict, fixes: list) -> None:
    for i, u in enumerate(_dicts(behavior.get("units"))):
        real = (nodes.get(u.get("node")) or {}).get("world_aabb")
        if not real:
            continue
        given = u.get("pick_aabb_m")
        same = (isinstance(given, list) and len(given) == 2 and all(isinstance(r, list) and len(r) == 3 and all(_num(c) is not None for c in r) for r in given)
                and all(abs(float(given[r][c]) - real[r][c]) <= 1e-4 for r in range(2) for c in range(3)))
        if not same:
            fixes.append({"fix": "pick_aabb_m", "path": "$.units[%d].pick_aabb_m" % i, "from": given, "to": real})
            u["pick_aabb_m"] = real


def _fix_cameras(behavior: dict, fixes: list) -> None:
    for path, pose in _walk_poses(behavior):
        try:
            pitch, bearing = _pose_angles(pose["position_m"], pose["target_m"])
            old_p, old_b = float(pose["pitch_deg"]), float(pose["bearing_deg"])
        except (TypeError, ValueError, IndexError, KeyError):
            continue
        if abs(pitch - old_p) > 0.01:
            fixes.append({"fix": "camera_pitch_deg", "path": path + ".pitch_deg", "from": old_p, "to": pitch})
            pose["pitch_deg"] = pitch
        if bearing is not None and abs((bearing - old_b + 180) % 360 - 180) > 0.01:
            fixes.append({"fix": "camera_bearing_deg", "path": path + ".bearing_deg", "from": old_b, "to": bearing})
            pose["bearing_deg"] = bearing


def _fix_leak_keys(obj, fixes: list, path: str = "$") -> None:
    if isinstance(obj, dict):
        for k in [k for k in obj if k in LEAK_KEYS]:
            fixes.append({"fix": "remove_leak_key", "path": "%s.%s" % (path, k), "from": obj[k], "to": None})
            del obj[k]
        for k, v in obj.items():
            _fix_leak_keys(v, fixes, "%s.%s" % (path, k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _fix_leak_keys(v, fixes, "%s[%d]" % (path, i))


def _repack_zip(bundle_dir: str, behavior: dict) -> dict | None:
    slug = (behavior.get("project_ref") or {}).get("slug") or os.path.basename(os.path.abspath(bundle_dir))
    zpath = os.path.join(bundle_dir, "%s-bundle.zip" % slug)
    if not os.path.isfile(zpath):
        return None
    media = os.path.isdir(os.path.join(bundle_dir, "layouts")) or os.path.isdir(os.path.join(bundle_dir, "amenities"))
    return package_cms_zip.package_bundle_zip(bundle_dir, zpath, with_preview_media=media)


def apply_fixes(bundle_dir: str, rep: LintReport) -> None:
    bp = os.path.join(bundle_dir, "behavior.json")
    try:
        with open(bp, encoding="utf-8") as fh:
            behavior = json.load(fh)
    except (OSError, ValueError):
        return
    if not isinstance(behavior, dict):
        return
    fixes: list[dict] = []
    _fix_assets(bundle_dir, behavior, fixes)
    _fix_pick_aabb(behavior, _glb_nodes(bundle_dir, behavior), fixes)
    _fix_cameras(behavior, fixes)
    _fix_leak_keys(behavior, fixes)
    if fixes:
        vb._atomic_write_json(bp, behavior)
        _repack_zip(bundle_dir, behavior)
    rep.applied_fixes = fixes


def _refresh_reports(bundle_dir: str, brep: vb.Report, behavior: dict) -> None:
    vp = os.path.join(bundle_dir, "validation-report.json")
    if os.path.isfile(vp):
        vb._atomic_write_json(vp, {"ok": not brep.errors and not brep.warnings, "errors": brep.errors, "warnings": brep.warnings, "measurements": brep.measurements})
    bp = os.path.join(bundle_dir, "build-report.json")
    slug = (behavior.get("project_ref") or {}).get("slug") or ""
    zpath = os.path.join(bundle_dir, "%s-bundle.zip" % slug)
    if os.path.isfile(bp):
        try:
            with open(bp, encoding="utf-8") as fh:
                build = json.load(fh)
        except (OSError, ValueError):
            return
        build["measurements"] = brep.measurements
        if os.path.isfile(zpath):
            build["zip_bytes"] = os.path.getsize(zpath)
        build["validation_ok"] = not brep.errors and not brep.warnings
        vb._atomic_write_json(bp, build)


def _check_contract(bundle_dir: str, behavior: dict, rep: LintReport) -> None:
    assets = behavior.get("assets") if isinstance(behavior.get("assets"), dict) else {}
    required = ["project.glb"] + (["context.glb"] if assets.get("context") else [])
    for fn in required:
        if not os.path.isfile(os.path.join(bundle_dir, fn)):
            rep.error("OUTPUT_CONTRACT_MISSING_FILE", "thiếu %s trong gói" % fn, fn)
    slug = (behavior.get("project_ref") or {}).get("slug") or os.path.basename(os.path.abspath(bundle_dir))
    for fn in ("build-report.json", "validation-report.json", "%s-bundle.zip" % slug):
        if not os.path.isfile(os.path.join(bundle_dir, fn)):
            rep.warn("OUTPUT_CONTRACT_MISSING_FILE", "thiếu %s (chạy generate_bundle.py / package_cms_zip.py)" % fn, fn)


def _check_unit_overlap(behavior: dict, pa: dict, rep: LintReport) -> None:
    nodes = pa.get("nodes") or {}
    groups: dict[tuple, list] = {}
    for u in _dicts(behavior.get("units")):
        nname = str(u.get("node") or "")
        aabb = (nodes.get(nname) or {}).get("world_aabb")
        if aabb:
            gk = ("b", u.get("building"), u.get("floor")) if u.get("building") else ("z", u.get("zone"))
            groups.setdefault(gk, []).append((str(u.get("unit_code")), nname, aabb))
    tris_cache: dict[str, list | None] = {}

    def get_tris(nn: str):
        if nn not in tris_cache:
            tris_cache[nn] = _unit_triangles_xz(pa, nn)
        return tris_cache[nn]

    reported = 0
    for gk, items in groups.items():
        items.sort(key=lambda it: it[2][0][0])
        for i, (ca, na, a) in enumerate(items):
            for cb, nb_name, b in items[i + 1:]:
                if b[0][0] >= a[1][0]:
                    break
                dx = min(a[1][0], b[1][0]) - max(a[0][0], b[0][0])
                dz = min(a[1][2], b[1][2]) - max(a[0][2], b[0][2])
                denom = min((a[1][0] - a[0][0]) * (a[1][2] - a[0][2]), (b[1][0] - b[0][0]) * (b[1][2] - b[0][2]))
                if dx <= 0 or dz <= 0 or denom <= 1e-9 or dx * dz / denom <= OVERLAP_MAX_RATIO:
                    continue
                ta, tb = get_tris(na), get_tris(nb_name)
                ratio = _tris_overlap_ratio_2d(ta, tb, a, b) if (ta and tb) else (dx * dz / denom)
                if ratio > OVERLAP_MAX_RATIO and reported < 20:
                    reported += 1
                    rep.error("OUTPUT_UNIT_OVERLAP_2D", "UNIT__ %s và %s (cùng %s) đè nhau %.0f%% diện tích mặt bằng" % (ca, cb, gk[2] if gk[0] == "b" else gk[1], ratio * 100), "$.units")


def _pt_seg_dist_xz(px: float, pz: float, x0: float, z0: float, x1: float, z1: float) -> float:
    dx, dz = x1 - x0, z1 - z0
    l2 = dx * dx + dz * dz
    if l2 <= 1e-9:
        return math.hypot(px - x0, pz - z0)
    t = max(0.0, min(1.0, ((px - x0) * dx + (pz - z0) * dz) / l2))
    return math.hypot(px - (x0 + t * dx), pz - (z0 + t * dz))


def _dist_to_poly_boundary(pt: tuple[float, float], poly: list[tuple[float, float]]) -> float:
    n = len(poly)
    return min(_pt_seg_dist_xz(pt[0], pt[1], poly[i][0], poly[i][1], poly[(i + 1) % n][0], poly[(i + 1) % n][1]) for i in range(n))


def _check_trunk_road_crossing(behavior: dict, osm_ctx: dict | None, rep: LintReport) -> None:
    if not isinstance(osm_ctx, dict):
        return
    origin = behavior.get("origin_geo") if isinstance(behavior.get("origin_geo"), dict) else None
    poly_ll = (behavior.get("map_base") or {}).get("parcel_polygon_lnglat") if isinstance(behavior.get("map_base"), dict) else None
    if not origin or not isinstance(poly_ll, list) or len(poly_ll) < 3:
        return
    if _num(origin.get("lat")) is None or _num(origin.get("lng")) is None:
        return
    parcel_xz = [vb.lnglat_to_xz(float(p[0]), float(p[1]), origin) for p in poly_ll if isinstance(p, (list, tuple)) and len(p) >= 2]
    if len(parcel_xz) < 3:
        return
    for r in _dicts(osm_ctx.get("roads")):
        hw = str(r.get("highway") or "")
        if hw not in ("motorway", "trunk", "primary"):
            continue
        pts = r.get("points_m") or []
        rname = str(r.get("name") or hw)
        for i in range(len(pts) - 1):
            x0, z0 = float(pts[i][0]), float(pts[i][1])
            x1, z1 = float(pts[i + 1][0]), float(pts[i + 1][1])
            slen = math.hypot(x1 - x0, z1 - z0)
            steps = max(2, int(math.ceil(slen / 4.0)))
            for s_i in range(steps + 1):
                t = s_i / float(steps)
                pt = (x0 + t * (x1 - x0), z0 + t * (z1 - z0))
                if vb.point_in_polygon(pt, parcel_xz) and _dist_to_poly_boundary(pt, parcel_xz) > 9.0:
                    rep.error(
                        "OUTPUT_PARCEL_CROSSES_TRUNK_ROAD",
                        "map_base.parcel_polygon_lnglat đè qua trục đường lớn %r (highway=%s) tại (%.1fm, %.1fm)" % (rname, hw, pt[0], pt[1]),
                        "$.map_base.parcel_polygon_lnglat",
                    )
                    return


def _check_label_collision(behavior: dict, rep: LintReport) -> None:
    pts: list[tuple[str, list]] = []
    for field in ("buildings", "zones"):
        for i, b in enumerate(_dicts(behavior.get(field))):
            if isinstance(b.get("label_anchor_m"), list):
                pts.append(("$.%s[%d].label_anchor_m" % (field, i), b["label_anchor_m"]))
    for i, am in enumerate(_dicts((behavior.get("amenities") or {}).get("items") if isinstance(behavior.get("amenities"), dict) else [])):
        if isinstance(am.get("position_m"), list):
            pts.append(("$.amenities.items[%d].position_m" % i, am["position_m"]))
    for i in range(len(pts)):
        for j in range(i + 1, len(pts)):
            try:
                d = math.dist([float(c) for c in pts[i][1][:3]], [float(c) for c in pts[j][1][:3]])
            except (TypeError, ValueError):
                continue
            if d < LABEL_MIN_DISTANCE_M:
                rep.error("OUTPUT_LABEL_ANCHOR_COLLISION", "%s và %s cách nhau %.2fm (< %.0fm), nhãn sẽ chồng" % (pts[i][0], pts[j][0], d, LABEL_MIN_DISTANCE_M), pts[i][0])


def expected_from_cfg(cfg: dict) -> dict:
    typ = cfg.get("typology")
    exp = {"slug": cfg.get("slug"), "origin": cfg.get("origin_geo") if isinstance(cfg.get("origin_geo"), dict) else {},
           "floors": {}, "groups": set(), "units": set(expected_unit_codes(cfg)),
           "amenities": {str(a.get("key")) for a in _dicts(cfg.get("amenities"))}}
    if typ in ("highrise", "mixed"):
        for b in _dicts(cfg.get("buildings")):
            exp["floors"][str(b.get("key"))] = len(_dicts(b.get("floors")))
            exp["groups"].add(str(b.get("key")))
    if typ in ("lowrise", "mixed"):
        exp["groups"].update(str(z.get("key")) for z in _dicts(cfg.get("zones")))
    return exp


def check_io(cfg: dict, behavior: dict, rep: LintReport) -> None:
    exp = expected_from_cfg(cfg)
    got_slug = (behavior.get("project_ref") or {}).get("slug")
    if exp["slug"] and got_slug != exp["slug"]:
        rep.error("IO_SLUG_MISMATCH", "slug đầu vào %r khác đầu ra %r" % (exp["slug"], got_slug), "$.project_ref.slug")
    og = behavior.get("origin_geo") if isinstance(behavior.get("origin_geo"), dict) else {}
    for k in ("lat", "lng"):
        a, b = _num(exp["origin"].get(k)), _num(og.get(k))
        if a is not None and (b is None or abs(a - b) > ORIGIN_DRIFT_DEG):
            rep.error("IO_ORIGIN_DRIFT", "origin_geo.%s đầu vào %s, đầu ra %s (lệch > %s độ)" % (k, a, b, ORIGIN_DRIFT_DEG), "$.origin_geo.%s" % k)
    out_floors = {str(b.get("key")): len(_dicts(b.get("floors"))) for b in _dicts(behavior.get("buildings"))}
    out_groups = set(out_floors) | {str(z.get("key")) for z in _dicts(behavior.get("zones"))}
    for k in sorted(exp["groups"] - out_groups):
        rep.error("IO_BUILDING_MISSING", "tòa/phân khu %s có trong đầu vào nhưng mất ở đầu ra" % k, "$.buildings")
    for k in sorted(out_groups - exp["groups"]):
        rep.error("IO_BUILDING_HALLUCINATED", "tòa/phân khu %s có ở đầu ra nhưng không có trong đầu vào" % k, "$.buildings")
    for k, n in sorted(exp["floors"].items()):
        if k in out_floors and out_floors[k] != n:
            rep.error("IO_FLOOR_COUNT_MISMATCH", "tòa %s: đầu vào %d tầng, đầu ra %d tầng" % (k, n, out_floors[k]), "$.buildings")
    out_units = {str(u.get("unit_code")).strip().upper() for u in _dicts(behavior.get("units"))}
    for c in sorted(exp["units"] - out_units)[:20]:
        rep.error("IO_UNIT_DROPPED", "căn %s có trong đầu vào nhưng mất ở đầu ra" % c, "$.units")
    for c in sorted(out_units - exp["units"])[:20]:
        rep.error("IO_UNIT_HALLUCINATED", "căn %s có ở đầu ra nhưng không có trong đầu vào" % c, "$.units")
    am = behavior.get("amenities") if isinstance(behavior.get("amenities"), dict) else {}
    out_am = {str(a.get("key")) for a in _dicts(am.get("items"))}
    for k in sorted(exp["amenities"] - out_am):
        rep.error("IO_AMENITY_DROPPED", "tiện ích %s có trong đầu vào nhưng mất ở đầu ra" % k, "$.amenities.items")


def _check_axis_footprints(behavior: dict, rep: LintReport) -> None:
    if behavior.get("typology") not in ("highrise", "mixed"):
        return
    for bi, b in enumerate(_dicts(behavior.get("buildings"))):
        for ai, ax in enumerate(_dicts(b.get("axes"))):
            fp = ax.get("footprint_xz_m")
            if not isinstance(fp, list) or len(fp) < 3:
                rep.warn(
                    "OUTPUT_AXIS_FOOTPRINT_MISSING",
                    "tòa %s trục %s thiếu footprint_xz_m nên mặt cắt tầng không phủ được lớp xám căn hết hàng" % (b.get("key"), ax.get("key")),
                    "$.buildings[%d].axes[%d].footprint_xz_m" % (bi, ai),
                )


def _check_context_synthetic_slabs(bundle_dir: str, behavior: dict, osm_ctx: dict | None, rep: LintReport) -> None:
    if not isinstance(osm_ctx, dict):
        return
    ctx_asset = (behavior.get("assets") or {}).get("context") if isinstance(behavior.get("assets"), dict) else None
    if not isinstance(ctx_asset, dict) or not isinstance(ctx_asset.get("path"), str):
        return
    full = os.path.join(bundle_dir, ctx_asset["path"])
    if not os.path.isfile(full):
        return
    try:
        ca = vb.analyze_glb(*vb.read_glb(full))
    except (vb.GlbError, OSError, KeyError, ValueError):
        return
    cnodes = ca.get("nodes") or {}
    if not osm_ctx.get("park") and (cnodes.get("CONTEXT__park") or {}).get("triangles", 0) > 0:
        rep.error(
            "OUTPUT_CONTEXT_SYNTHETIC_SLAB",
            "context.glb chứa mảng CONTEXT__park giả trong khi dữ liệu OSM không có công viên nào",
            "$.assets.context",
        )
    if not osm_ctx.get("water") and (cnodes.get("CONTEXT__water") or {}).get("triangles", 0) > 0:
        rep.error(
            "OUTPUT_CONTEXT_SYNTHETIC_SLAB",
            "context.glb chứa mảng CONTEXT__water giả trong khi dữ liệu OSM không có sông/hồ nào",
            "$.assets.context",
        )


def _check_lowrise_unit_cameras(behavior: dict, rep: LintReport) -> None:
    for ui, u in enumerate(_dicts(behavior.get("units"))):
        if u.get("building") or u.get("floor"):
            continue
        fc = u.get("focus_camera")
        vo = u.get("view_override")
        has_fc = isinstance(fc, dict) and isinstance(fc.get("position_m"), list) and len(fc["position_m"]) == 3 and isinstance(fc.get("target_m"), list) and len(fc["target_m"]) == 3
        has_vo = isinstance(vo, dict) and isinstance(vo.get("eye_m"), list) and len(vo["eye_m"]) == 3 and _num(vo.get("look_direction_deg")) is not None
        if not (has_fc and has_vo):
            rep.error(
                "OUTPUT_LOWRISE_UNIT_CAMERA_MISSING",
                "căn thấp tầng %s thiếu focus_camera hoặc view_override nên không bay tới / ngắm từ căn được" % (u.get("unit_code") or ui),
                "$.units[%d]" % ui,
            )


def _check_photoreal_materials(bundle_dir: str, behavior: dict, rep: LintReport) -> None:
    ppath = os.path.join(bundle_dir, "project.glb")
    if os.path.isfile(ppath):
        try:
            gltf, _, _ = vb.read_glb(ppath)
        except vb.GlbError:
            gltf = None
        if gltf:
            mats = gltf.get("materials", [])
            no_mr: list[str] = []
            no_ao: list[str] = []
            tree_blend: list[str] = []
            for node in gltf.get("nodes", []):
                name = node.get("name", "")
                if "mesh" not in node or (node.get("extras") or {}).get("visible") is False:
                    continue
                is_shell = (name.startswith("BLDG__") and name.endswith("__SHELL")) or (name.startswith("ZONE__") and name.endswith("__MASS"))
                wants_ao = name.startswith(("BLDG__", "DECOR__")) or (name.startswith("ZONE__") and name.endswith("__MASS"))
                for prim in gltf["meshes"][node["mesh"]].get("primitives", []):
                    mat = mats[prim["material"]] if "material" in prim and prim["material"] < len(mats) else {}
                    pbr = mat.get("pbrMetallicRoughness") or {}
                    if is_shell and "baseColorTexture" in pbr and "metallicRoughnessTexture" not in pbr:
                        no_mr.append(name)
                    pos_acc = gltf.get("accessors", [])[prim["attributes"]["POSITION"]] if "POSITION" in prim.get("attributes", {}) else {}
                    flat = bool(pos_acc.get("min")) and bool(pos_acc.get("max")) and abs(float(pos_acc["max"][1]) - float(pos_acc["min"][1])) <= 1e-6
                    if wants_ao and not flat and "COLOR_0" not in prim.get("attributes", {}):
                        no_ao.append(name)
                    if name.startswith("DECOR__tree") and mat.get("alphaMode") == "BLEND":
                        tree_blend.append(name)
            if no_mr:
                rep.warn("OUTPUT_SHELL_NO_MR_TEXTURE", "project.glb: %d vỏ thiếu metallicRoughnessTexture: %s" % (len(no_mr), ", ".join(sorted(set(no_mr))[:8])), "$.assets.project")
            if no_ao:
                rep.warn("OUTPUT_NO_VERTEX_AO", "project.glb: %d khối hiện thiếu COLOR_0 (AO đỉnh): %s" % (len(no_ao), ", ".join(sorted(set(no_ao))[:8])), "$.assets.project")
            if tree_blend:
                rep.warn("OUTPUT_TREE_BLEND_NOT_MASK", "project.glb: %s dùng alphaMode BLEND thay vì MASK" % ", ".join(sorted(set(tree_blend))), "$.assets.project")
    ctx_asset = (behavior.get("assets") or {}).get("context") if isinstance(behavior.get("assets"), dict) else None
    cpath = os.path.join(bundle_dir, (ctx_asset or {}).get("path") or "context.glb") if ctx_asset else None
    if cpath and os.path.isfile(cpath):
        try:
            cg, _, _ = vb.read_glb(cpath)
        except vb.GlbError:
            cg = None
        cmats = (cg or {}).get("materials", [])
        if cmats and all(m.get("alphaMode") == "BLEND" for m in cmats):
            rep.warn("GLB_CONTEXT_ALL_BLEND", "context.glb: %d/%d vật liệu đều BLEND" % (len(cmats), len(cmats)), "$.assets.context")
            rep.warn("OUTPUT_CONTEXT_ALL_BLEND", "context.glb trong suốt toàn bộ (8/8 BLEND kiểu cũ) → không ghi depth, không ăn sương", "$.assets.context")


def _deep_checks(bundle_dir: str, behavior: dict, rep: LintReport, input_path: str | None) -> None:
    _check_unit_overlap(behavior, _glb_analysis(bundle_dir, behavior), rep)
    _check_photoreal_materials(bundle_dir, behavior, rep)
    _check_label_collision(behavior, rep)
    _check_axis_footprints(behavior, rep)
    _check_lowrise_unit_cameras(behavior, rep)
    if input_path:
        try:
            loaded = load_input(input_path)
            check_io(loaded["cfg"], behavior, rep)
            _check_trunk_road_crossing(behavior, loaded.get("osm_context"), rep)
            _check_context_synthetic_slabs(bundle_dir, behavior, loaded.get("osm_context"), rep)
        except InputLoadError as exc:
            rep.error("INPUT_JSON_PARSE", "không đọc được --input: %s" % exc)


def lint_output(target: str, input_path: str | None = None, fix: bool = False, strict: bool = False) -> LintReport:
    rep = LintReport()
    if os.path.isfile(target) and target.lower().endswith(".zip"):
        return _lint_zip(target, input_path, fix, strict, rep)
    bp = os.path.join(target, "behavior.json")
    if not os.path.isfile(bp):
        rep.error("OUTPUT_CONTRACT_MISSING_FILE", "thiếu behavior.json trong %s" % target, "behavior.json")
        return rep
    if fix:
        apply_fixes(target, rep)
    brep = vb.validate_bundle(bp)
    rep.merge(brep)
    try:
        with open(bp, encoding="utf-8") as fh:
            behavior = json.load(fh)
    except (OSError, ValueError):
        return rep
    if not isinstance(behavior, dict):
        return rep
    _check_contract(target, behavior, rep)
    slug = (behavior.get("project_ref") or {}).get("slug") or os.path.basename(os.path.abspath(target))
    zpath = os.path.join(target, "%s-bundle.zip" % slug)
    if os.path.isfile(zpath):
        rep.merge(vb.validate_zip(zpath, strict=strict))
    _deep_checks(target, behavior, rep, input_path)
    if rep.applied_fixes:
        _refresh_reports(target, brep, behavior)
    return rep


def _lint_zip(zpath: str, input_path: str | None, fix: bool, strict: bool, rep: LintReport) -> LintReport:
    if fix:
        rep.error("OUTPUT_CONTRACT_MISSING_FILE", "--fix chỉ áp dụng cho thư mục gói, không áp dụng cho .zip", zpath,
                  hint="Run `lint_io.py output <bundle_dir> --fix` on the unpacked directory; the fix also rebuilds the zip.")
        return rep
    rep.merge(vb.validate_zip(zpath, strict=strict))
    info = package_cms_zip.inspect_zip(zpath)
    if not info.get("ok") or "behavior.json" not in info["entries"]:
        return rep
    with tempfile.TemporaryDirectory(prefix="lint-io-zip-") as tmp:
        for rel, blob in info["entries"].items():
            dest = os.path.normpath(os.path.join(tmp, rel))
            if dest.startswith(os.path.abspath(tmp) + os.sep):
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "wb") as fh:
                    fh.write(blob)
        try:
            behavior = json.loads(info["entries"]["behavior.json"].decode("utf-8"))
        except ValueError:
            return rep
        if isinstance(behavior, dict):
            _deep_checks(tmp, behavior, rep, input_path)
    return rep


# ---------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------
def print_report(rep: LintReport, mode: str, target: str, strict: bool) -> None:
    print("lint_io %s %s" % (mode, target))
    for f in rep.findings:
        print("  %-7s %s %s: %s" % (f["level"].upper(), f["code"], f.get("path") or "", f["message"]))
        print("          fix: %s" % f["agent_fix_hint"])
    for fx in rep.applied_fixes:
        print("  FIXED   %s %s" % (fx["fix"], fx["path"]))
    for q in rep.asks():
        print("  ASK USER: %s" % q)
    print("=> %s (lỗi=%d, cảnh báo=%d%s)" % ("ĐẠT" if rep.ok(strict) else "KHÔNG ĐẠT", len(rep.errors), len(rep.warnings), ", strict" if strict else ""))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", nargs="?", choices=["input", "output"])
    ap.add_argument("target", nargs="?")
    ap.add_argument("--input", dest="input_path", help="(output) config hoặc intake gốc để đối chiếu bảo toàn Đầu vào <-> Đầu ra")
    ap.add_argument("--strict", action="store_true", help="cảnh báo cũng tính là lỗi")
    ap.add_argument("--fix", action="store_true", help="(output) tự sửa metadata tất định rồi đóng gói lại zip")
    ap.add_argument("--json", action="store_true", help="in báo cáo JSON")
    ap.add_argument("--selfcheck", action="store_true", help="chạy bộ tự kiểm")
    args = ap.parse_args(argv)
    if args.selfcheck:
        import lint_io_selfcheck
        return lint_io_selfcheck.run()
    if not args.mode or not args.target:
        ap.error("cần: input|output <target>, hoặc --selfcheck")
    if not os.path.exists(args.target):
        print("không thấy %s" % args.target, file=sys.stderr)
        return 2
    if args.mode == "input":
        rep = lint_input(args.target)
    else:
        rep = lint_output(os.path.abspath(args.target), args.input_path, args.fix, args.strict)
    if args.json:
        print(json.dumps(rep.to_dict(args.mode, args.target, args.strict), ensure_ascii=False, indent=2))
    else:
        print_report(rep, args.mode, args.target, args.strict)
    return 0 if rep.ok(args.strict) else 1


if __name__ == "__main__":
    sys.exit(main())
