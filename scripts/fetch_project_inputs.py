#!/usr/bin/env python3
"""fetch_project_inputs.py — Kéo & chuẩn hoá dữ liệu đầu vào dự án BĐS cho proptech-3d-bundle.

Hỗ trợ 2 nguồn chuẩn (100% stdlib Python):
  1. Public API của nền tảng bán hàng (/projects/{slug}/, /units/?page_size=500, /buildings/, /buildings/{id}/floor-axis-matrix/, /map/)
  2. Dữ liệu trích xuất từ PropTech Remote MCP (OAuth 2.1 PKCE S256) qua --mcp-dir
Kèm kéo bối cảnh OSM Overpass quanh lat/lng dự án (tuỳ chọn --skip-osm).

Xuất thư mục intake chuẩn (ghi nguyên tử qua file tạm + os.replace):
  - project.json
  - units.json
  - buildings.json
  - osm_context.json
  - intake-manifest.json
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import re
import socket
import sys
import time
import urllib.parse
import urllib.request

DEFAULT_API_BASE = os.environ.get("PROPTECH_API_BASE", "https://api.example.com/public")
DEFAULT_OSM_API_MAP_URL = "https://api.openstreetmap.org/api/0.6/map.json"
DEFAULT_OVERPASS_URLS = (
    "https://lz4.overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass-api.de/api/interpreter",
)
PII_KEYS = {"contacts", "email", "phone", "phone_number", "employee_id", "full_name", "zalo", "mobile", "sales_staff", "customer_name", "customer_phone"}
FORBIDDEN_LIVE_KEYS = {"price", "listed_price", "unit_price", "price_vnd", "status", "available_count", "availability", "sold", "inventory"}


def _atomic_write_json(path: str, obj: object) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def normalize_unit_code(code: str | None) -> str:
    return re.sub(r"\s+", "", str(code or "")).upper()


def canonical_unit_key(code: str | None) -> str:
    cleaned = re.sub(r"[^A-Z0-9]", "", normalize_unit_code(code))
    return re.sub(r"([A-Z])0([1-9]\d{2})$", r"\1\2", cleaned)


def scrub_sensitive_fields(obj: object) -> object:
    if isinstance(obj, dict):
        return {
            k: scrub_sensitive_fields(v)
            for k, v in obj.items()
            if k not in PII_KEYS and k not in FORBIDDEN_LIVE_KEYS
        }
    if isinstance(obj, list):
        return [scrub_sensitive_fields(v) for v in obj]
    return obj


def _pick_first_str(row: dict, keys: tuple[str, ...]) -> str:
    for k in keys:
        val = row.get(k)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _canonical_floor_key(raw_floor: str) -> str:
    s = raw_floor.strip()
    if re.fullmatch(r"0+[1-9]\d*", s):
        return str(int(s))
    return s


def _infer_lowrise_zone(unit_code: str, raw_zone: str) -> str:
    z = re.sub(r"\s+", "", raw_zone).upper()
    if z:
        m_self = re.fullmatch(r"([A-Z]{2,5})-\d{1,4}[A-Z]?", z)
        if m_self and z == unit_code:
            return m_self.group(1)
        return z
    m_pref = re.match(r"^([A-Z]{2,5}\d{0,3})[-_.]\d{1,4}[A-Z]?$", unit_code)
    if m_pref:
        return m_pref.group(1)
    return ""


def _infer_highrise_axis_from_unit_number(unit_code: str, floor: str, sibling_a_prefix: bool = False) -> str:
    if not floor.isdigit():
        return ""
    fl_int = int(floor)
    for fl_pat in (f"{fl_int:02d}", str(fl_int)):
        m = re.fullmatch(rf"[A-Z0-9._-]*?{re.escape(fl_pat)}(\d{{2}}[A-Z]?)", unit_code)
        if m:
            raw_ax = m.group(1)
            if sibling_a_prefix:
                m_digits = re.fullmatch(r"0*([1-9]\d*[A-Z]?)", raw_ax)
                return f"A{m_digits.group(1)}" if m_digits else f"A{raw_ax}"
            return raw_ax
    return ""


def normalize_units(
    raw_units: list[dict],
    typology: str = "highrise",
    building_lookup: dict[str, str] | None = None,
) -> tuple[list[dict], list[dict]]:
    normalized: list[dict] = []
    dropped: list[dict] = []
    seen_codes: set[str] = set()
    bmap = building_lookup or {}
    has_a_prefix_axes = any(
        isinstance(r, dict) and re.fullmatch(r"A\d+[A-Z]?", _pick_first_str(r, ("axis", "unit_axis", "axis_code", "truc")).upper())
        for r in raw_units
    )

    for idx, raw in enumerate(raw_units):
        if not isinstance(raw, dict):
            dropped.append({"index": idx, "reason": "not_an_object"})
            continue
        code_raw = _pick_first_str(raw, ("code", "unit_code", "unitCode"))
        unit_number_raw = _pick_first_str(raw, ("unit_number", "unitNumber", "label"))
        code_norm = normalize_unit_code(code_raw)
        num_norm = normalize_unit_code(unit_number_raw)

        if code_norm.startswith("BH") and num_norm:
            unit_code = num_norm
            erp_code = code_norm
        elif num_norm and not code_norm:
            unit_code = num_norm
            erp_code = ""
        else:
            unit_code = code_norm or num_norm
            erp_code = code_norm if (code_norm and code_norm != unit_code) else ""

        if not unit_code:
            dropped.append({"index": idx, "reason": "missing_unit_code"})
            continue

        building = _pick_first_str(raw, ("building", "building_code", "tower", "tower_code", "building_name"))
        if not building and raw.get("building_id") is not None:
            building = bmap.get(str(raw.get("building_id")), "")
        elif building and building in bmap:
            building = bmap[building]
        floor_raw = _pick_first_str(raw, ("floor", "floor_key", "floor_code", "floor_name"))
        floor = _canonical_floor_key(floor_raw) if floor_raw else ""
        axis = _pick_first_str(raw, ("axis", "unit_axis", "axis_code", "truc"))
        if not axis and typology in ("highrise", "mixed") and erp_code.startswith("BH") and building and floor:
            axis = _infer_highrise_axis_from_unit_number(unit_code, floor, sibling_a_prefix=has_a_prefix_axes)
        zone_raw = _pick_first_str(raw, ("zone", "subdivision", "subdivision_code", "subdivision_slug", "subdivision_name", "block"))
        zone = _infer_lowrise_zone(unit_code, zone_raw) if typology in ("lowrise", "mixed") else zone_raw

        if typology == "highrise" and not (building and floor and axis):
            dropped.append({"unit_code": unit_code, "reason": "missing_building_floor_axis"})
            continue
        if typology == "lowrise" and not zone:
            dropped.append({"unit_code": unit_code, "reason": "missing_zone"})
            continue
        if typology == "mixed" and not (zone or (building and floor and axis)):
            dropped.append({"unit_code": unit_code, "reason": "missing_building_floor_axis_or_zone"})
            continue

        if unit_code in seen_codes:
            dropped.append({"unit_code": unit_code, "reason": "duplicate_unit_code"})
            continue
        seen_codes.add(unit_code)

        raw_kind = _pick_first_str(raw, ("kind", "product_type", "unitType")).lower()
        if raw_kind in ("", "other", "land"):
            if building:
                kind_val = "apartment"
            elif unit_code.startswith("SH"):
                kind_val = "shophouse"
            elif unit_code.startswith("BT") or unit_code.startswith("VL"):
                kind_val = "villa"
            else:
                kind_val = "townhouse"
        else:
            kind_val = raw_kind

        entry = {
            "unit_code": unit_code,
            "canonical_key": canonical_unit_key(unit_code),
            "kind": kind_val,
        }
        if erp_code:
            entry["erp_code"] = erp_code
        if building:
            entry["building"] = building
        if floor:
            entry["floor"] = floor
        if axis:
            entry["axis"] = axis
        if zone:
            entry["zone"] = zone
        for extra_k in ("area_sqm", "land_area", "areaSqm", "direction"):
            if raw.get(extra_k) is not None:
                entry[extra_k] = raw[extra_k]
        normalized.append(entry)

    return normalized, dropped


def _http_get_json(url: str, timeout: float = 30.0) -> object:
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "proptech-3d-bundle/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.load(resp)
            if (
                isinstance(body, dict)
                and "data" in body
                and isinstance(body["data"], (dict, list))
                and set(body.keys()) <= {"data", "success", "error", "errors", "status", "message", "code", "meta"}
            ):
                return body["data"]
            return body
        except Exception:
            if attempt == 2:
                raise
            time.sleep(1.5 * (attempt + 1))
    return {}


def fetch_app_sale_public(slug: str, base_url: str = DEFAULT_API_BASE, ipv4_only: bool = True) -> dict:
    orig_getaddrinfo = socket.getaddrinfo
    if ipv4_only:
        socket.getaddrinfo = lambda host, port, family=0, *a, **k: orig_getaddrinfo(host, port, socket.AF_INET, *a, **k)
    try:
        base = base_url.rstrip("/")
        project = _http_get_json(f"{base}/projects/{slug}/")
        units_all: list[dict] = []
        page = 1
        while True:
            page_data = _http_get_json(f"{base}/projects/{slug}/units/?page={page}&page_size=500")
            if isinstance(page_data, list):
                units_all.extend(page_data)
                break
            if isinstance(page_data, dict):
                units_all.extend(page_data.get("results") or [])
                if not page_data.get("next"):
                    break
                page += 1
            else:
                break
        buildings = []
        try:
            b_data = _http_get_json(f"{base}/projects/{slug}/buildings/")
            buildings = b_data.get("results", b_data) if isinstance(b_data, dict) else (b_data or [])
        except Exception:
            buildings = (project.get("buildings") if isinstance(project, dict) else None) or []
        matrices: dict[str, dict] = {}
        for b in buildings:
            bid = b.get("id") if isinstance(b, dict) else None
            bcode = b.get("code") if isinstance(b, dict) else None
            if bid is None:
                continue
            try:
                m = _http_get_json(f"{base}/buildings/{bid}/floor-axis-matrix/")
                if isinstance(m, dict) and bcode:
                    matrices[bcode] = m
            except Exception:
                pass
        map_data = {}
        try:
            map_data = _http_get_json(f"{base}/projects/{slug}/map/")
        except Exception:
            map_data = {}
        return {
            "project": project if isinstance(project, dict) else {},
            "units": units_all,
            "buildings": buildings if isinstance(buildings, list) else [],
            "matrices": matrices,
            "map": map_data if isinstance(map_data, dict) else {},
        }
    finally:
        socket.getaddrinfo = orig_getaddrinfo


def _ll_to_xz(lat: float, lng: float, lat0: float, lng0: float) -> list[float]:
    x = round((lng - lng0) * 111320.0 * math.cos(math.radians(lat0)), 3)
    z = round(-(lat - lat0) * 110574.0, 3)
    return [x, z]


def convert_osm_elements(elements: list[dict], lat0: float, lng0: float) -> dict:
    node_map: dict[int, tuple[float, float]] = {}
    for el in elements:
        if isinstance(el, dict) and el.get("type") == "node" and "id" in el and "lat" in el and "lon" in el:
            node_map[int(el["id"])] = (float(el["lat"]), float(el["lon"]))

    buildings, roads, water, parks, rails, residential_zones = [], [], [], [], [], []
    for el in elements:
        if not isinstance(el, dict):
            continue
        tags = el.get("tags") or {}
        if not tags:
            continue
        geom = el.get("geometry")
        raw_nodes = el.get("nodes") or []
        if geom:
            pts = [_ll_to_xz(float(g["lat"]), float(g["lon"]), lat0, lng0) for g in geom if "lat" in g and "lon" in g]
            is_closed = len(pts) >= 4 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1.5
        elif raw_nodes:
            pts = [_ll_to_xz(node_map[int(nid)][0], node_map[int(nid)][1], lat0, lng0) for nid in raw_nodes if int(nid) in node_map]
            is_closed = len(raw_nodes) >= 4 and int(raw_nodes[0]) == int(raw_nodes[-1]) and len(pts) >= 4
        else:
            pts = []
            is_closed = False
        if len(pts) < 2:
            continue
        xs, zs = [p[0] for p in pts], [p[1] for p in pts]
        span_x, span_z = max(xs) - min(xs), max(zs) - min(zs)

        if tags.get("building"):
            levels = tags.get("building:levels")
            try:
                h_tokens = str(tags.get("height") or "").split()
                h = float(h_tokens[0]) if h_tokens else (float(levels) * 3.3 if levels else 11.5)
            except ValueError:
                h = 11.5
            poly_pts = pts[:-1] if (is_closed and len(pts) > 3) else pts
            if len(poly_pts) >= 3 and max(span_x, span_z) <= 450.0:
                buildings.append({
                    "polygon_m": poly_pts,
                    "height_m": round(max(3.5, min(180.0, h)), 2),
                    "building": str(tags.get("building")),
                })
        elif tags.get("highway"):
            hw = str(tags.get("highway"))
            width_m = (
                14.0 if hw in ("motorway", "trunk")
                else (10.5 if hw in ("primary", "secondary")
                      else (8.0 if hw in ("tertiary", "residential", "unclassified", "living_street") else 5.5))
            )
            r_entry: dict = {"points_m": pts, "width_m": width_m, "highway": hw}
            if tags.get("name"):
                r_entry["name"] = str(tags["name"])
            roads.append(r_entry)
        elif tags.get("railway") in ("rail", "light_rail", "subway", "tram"):
            rails.append({"points_m": pts, "width_m": 4.2, "railway": str(tags.get("railway"))})
        elif tags.get("natural") == "water" or tags.get("waterway") or tags.get("landuse") in ("reservoir", "basin"):
            ww = str(tags.get("waterway") or "")
            if is_closed and ww not in ("river", "canal", "stream", "drain", "ditch"):
                poly_pts = pts[:-1] if len(pts) > 3 else pts
                if len(poly_pts) >= 3 and max(span_x, span_z) <= 850.0:
                    water.append({"polygon_m": poly_pts, "kind": "water_area"})
            else:
                w_width = 18.0 if ww == "river" else (8.5 if ww == "canal" else 4.2)
                water.append({"points_m": pts, "width_m": w_width, "waterway": ww or "stream"})
        elif (
            tags.get("leisure") in ("park", "garden", "pitch", "playground", "golf_course")
            or tags.get("landuse") in ("grass", "meadow", "forest", "village_green", "recreation_ground")
            or tags.get("natural") in ("wood", "scrub", "grassland")
        ):
            if is_closed:
                poly_pts = pts[:-1] if len(pts) > 3 else pts
                if len(poly_pts) >= 3 and 6.0 <= max(span_x, span_z) <= 620.0:
                    kind = str(tags.get("leisure") or tags.get("landuse") or tags.get("natural") or "park")
                    parks.append({"polygon_m": poly_pts, "kind": kind})
        elif is_closed and tags.get("landuse") in ("residential", "commercial", "retail"):
            poly_pts = pts[:-1] if len(pts) > 3 else pts
            if len(poly_pts) >= 3 and max(span_x, span_z) <= 950.0:
                rz: dict = {"polygon_m": poly_pts, "landuse": str(tags.get("landuse"))}
                if tags.get("name"):
                    rz["name"] = str(tags["name"])
                residential_zones.append(rz)
    out = {"buildings": buildings, "roads": roads, "water": water, "park": parks}
    if rails:
        out["rails"] = rails
    if residential_zones:
        out["residential_zones"] = residential_zones
    return out


def fetch_osm_api_bbox(lat: float, lng: float, radius_m: float = 680.0, endpoint: str = DEFAULT_OSM_API_MAP_URL) -> dict:
    eff_r = min(max(180.0, float(radius_m)), 780.0)
    dlat = eff_r / 110574.0
    dlng = eff_r / (111320.0 * max(0.2, math.cos(math.radians(lat))))
    bbox = f"{lng - dlng:.6f},{lat - dlat:.6f},{lng + dlng:.6f},{lat + dlat:.6f}"
    url = f"{endpoint}?bbox={bbox}"
    orig_getaddrinfo = socket.getaddrinfo
    socket.getaddrinfo = lambda host, port, family=0, *a, **k: orig_getaddrinfo(host, port, socket.AF_INET, *a, **k)
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "proptech-3d-bundle/1.5", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = json.load(resp)
        return convert_osm_elements(raw.get("elements") or [], lat, lng)
    finally:
        socket.getaddrinfo = orig_getaddrinfo


def fetch_osm_overpass(lat: float, lng: float, radius_m: float = 1200.0) -> dict:
    dlat = radius_m / 110574.0
    dlng = radius_m / (111320.0 * max(0.2, math.cos(math.radians(lat))))
    bbox = f"{lat - dlat:.6f},{lng - dlng:.6f},{lat + dlat:.6f},{lng + dlng:.6f}"
    query = (
        f"[out:json][timeout:18];("
        f"way[building]({bbox});way[highway]({bbox});"
        f"way[natural=water]({bbox});way[waterway]({bbox});way[leisure=park]({bbox});"
        f");out geom;"
    )
    data = urllib.parse.urlencode({"data": query}).encode("utf-8")
    orig_getaddrinfo = socket.getaddrinfo
    socket.getaddrinfo = lambda host, port, family=0, *a, **k: orig_getaddrinfo(host, port, socket.AF_INET, *a, **k)
    try:
        last_err: Exception | None = None
        for endpoint in DEFAULT_OVERPASS_URLS:
            try:
                req = urllib.request.Request(
                    endpoint,
                    data=data,
                    headers={"User-Agent": "proptech-3d-bundle/1.5", "Accept": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=15) as resp:
                    raw = json.load(resp)
                return convert_osm_elements(raw.get("elements") or [], lat, lng)
            except Exception as exc:
                last_err = exc
        if last_err:
            raise last_err
        return {"buildings": [], "roads": [], "water": [], "park": []}
    finally:
        socket.getaddrinfo = orig_getaddrinfo


def fetch_osm_context(lat: float, lng: float, radius_m: float = 1200.0) -> dict:
    try:
        ctx = fetch_osm_api_bbox(lat, lng, radius_m=min(radius_m, 760.0))
        if ctx.get("roads") or ctx.get("buildings"):
            return ctx
    except Exception:
        pass
    return fetch_osm_overpass(lat, lng, radius_m=radius_m)


def _load_mcp_dir(mcp_dir: str) -> dict:
    def _read(name: str, default: object) -> object:
        p = os.path.join(mcp_dir, name)
        if not os.path.isfile(p):
            return default
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)

    project = _read("project.json", {})
    units_raw = _read("units.json", [])
    if isinstance(units_raw, dict):
        units_raw = units_raw.get("results") or units_raw.get("items") or []
    buildings = _read("buildings.json", [])
    if isinstance(buildings, dict):
        buildings = buildings.get("results") or []
    osm_raw = _read("osm.json", _read("osm_context.json", {}))
    map_data = _read("map.json", {})
    return {
        "project": project if isinstance(project, dict) else {},
        "units": units_raw if isinstance(units_raw, list) else [],
        "buildings": buildings if isinstance(buildings, list) else [],
        "matrices": _read("matrices.json", {}),
        "map": map_data if isinstance(map_data, dict) else {},
        "osm_raw": osm_raw if isinstance(osm_raw, dict) else {},
    }


def run_intake(
    slug: str,
    out_dir: str,
    base_url: str = DEFAULT_API_BASE,
    mcp_dir: str | None = None,
    skip_osm: bool = False,
    osm_radius_m: float = 1200.0,
    typology: str | None = None,
) -> dict:
    source_mode = "mcp" if mcp_dir else "public_api"
    raw = _load_mcp_dir(mcp_dir) if mcp_dir else fetch_app_sale_public(slug, base_url=base_url)

    project = scrub_sensitive_fields(raw.get("project") or {})
    if not isinstance(project, dict):
        project = {}
    project.setdefault("slug", slug)

    buildings_raw_list = raw.get("buildings") or project.get("buildings") or []
    inferred_typology = typology
    if not inferred_typology:
        pt = str(project.get("project_type") or "").lower()
        if any(w in pt for w in ("low", "land", "townhouse", "villa", "shophouse")) or ("commercial" in pt and not buildings_raw_list):
            inferred_typology = "lowrise"
        elif "mix" in pt:
            inferred_typology = "mixed"
        else:
            inferred_typology = "highrise"
    building_lookup: dict[str, str] = {}
    if isinstance(buildings_raw_list, list):
        for b in buildings_raw_list:
            if not isinstance(b, dict):
                continue
            bcode = _pick_first_str(b, ("code", "slug", "name", "display_name"))
            if not bcode:
                continue
            for alias_k in ("id", "name", "display_name", "slug", "code"):
                val = b.get(alias_k)
                if val is not None and str(val).strip():
                    building_lookup[str(val).strip()] = bcode

    raw_units = raw.get("units") or []
    if not raw_units and isinstance(raw.get("map"), dict):
        raw_units = raw["map"].get("units") or []
    norm_units, dropped_units = normalize_units(raw_units, typology=inferred_typology, building_lookup=building_lookup)

    buildings_clean = scrub_sensitive_fields(buildings_raw_list)
    map_clean = scrub_sensitive_fields(raw.get("map") or {})
    raw_lat = project.get("latitude")
    raw_lng = project.get("longitude")
    has_coords = (raw_lat is not None and str(raw_lat).strip() != "" and raw_lng is not None and str(raw_lng).strip() != "")
    lat = float(raw_lat) if has_coords else None
    lng = float(raw_lng) if has_coords else None

    osm_raw = raw.get("osm_raw") or {}
    if has_coords and lat is not None and lng is not None and isinstance(osm_raw, dict) and "elements" in osm_raw:
        osm_context = convert_osm_elements(osm_raw["elements"], lat, lng)
    elif isinstance(osm_raw, dict) and any(k in osm_raw for k in ("buildings", "roads", "water", "park")):
        osm_context = osm_raw
    elif has_coords and lat is not None and lng is not None and not skip_osm:
        try:
            osm_context = fetch_osm_context(lat, lng, radius_m=osm_radius_m)
        except Exception:
            osm_context = {"buildings": [], "roads": [], "water": [], "park": []}
    else:
        osm_context = {"buildings": [], "roads": [], "water": [], "park": []}

    os.makedirs(out_dir, exist_ok=True)
    _atomic_write_json(os.path.join(out_dir, "project.json"), project)
    _atomic_write_json(os.path.join(out_dir, "units.json"), norm_units)
    _atomic_write_json(os.path.join(out_dir, "buildings.json"), {"buildings": buildings_clean, "matrices": scrub_sensitive_fields(raw.get("matrices") or {})})
    _atomic_write_json(os.path.join(out_dir, "map.json"), map_clean)
    _atomic_write_json(os.path.join(out_dir, "osm_context.json"), osm_context)

    media_assets = {}
    if not mcp_dir:
        media_assets = _download_reference_media(raw.get("project") or {}, raw.get("map") or {}, out_dir)

    manifest = {
        "slug": slug,
        "source_mode": source_mode,
        "source_base_url": None if mcp_dir else base_url,
        "typology": inferred_typology,
        "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "origin_geo": {"lat": lat, "lng": lng},
        "unit_count": len(norm_units),
        "dropped_unit_count": len(dropped_units),
        "dropped_units": dropped_units[:50],
        "building_count": len(buildings_clean) if isinstance(buildings_clean, list) else 0,
        "osm_counts": {k: len(osm_context.get(k, [])) for k in ("buildings", "roads", "water", "park")},
        "media_assets": media_assets,
    }
    _atomic_write_json(os.path.join(out_dir, "intake-manifest.json"), manifest)
    return manifest


def _download_reference_media(project: dict, map_data: dict, out_dir: str) -> dict[str, str]:
    """Tải ảnh phối cảnh & mặt bằng thật từ API vào <out_dir>/media/ để agent phân tích màu sắc, hình khối."""
    media_dir = os.path.join(out_dir, "media")
    saved: dict[str, str] = {}
    candidates: list[tuple[str, str | None]] = [
        ("banner", project.get("banner_url") if isinstance(project, dict) else None),
        ("thumbnail", project.get("thumbnail_url") if isinstance(project, dict) else None),
    ]
    fp = project.get("floor_plan") if isinstance(project, dict) else None
    fp_url = fp.get("url") if isinstance(fp, dict) else (fp if isinstance(fp, str) else None)
    candidates.append(("floor_plan", fp_url))
    layers = (map_data.get("layers") if isinstance(map_data, dict) else None) or []
    if layers and isinstance(layers[0], dict):
        candidates.append(("site_map", layers[0].get("image_url") or layers[0].get("image")))

    for name, url in candidates:
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            continue
        ext = ".png" if ".png" in url.lower().split("?")[0] else (".webp" if ".webp" in url.lower().split("?")[0] else ".jpg")
        os.makedirs(media_dir, exist_ok=True)
        rel = f"media/{name}{ext}"
        dest = os.path.join(out_dir, rel)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "proptech-3d-bundle/2.0"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = resp.read()
            if data and len(data) <= 25 * 1024 * 1024:
                tmp = f"{dest}.tmp.{os.getpid()}"
                with open(tmp, "wb") as fh:
                    fh.write(data)
                os.replace(tmp, dest)
                saved[name] = rel
        except Exception:
            pass
    return saved


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("slug", help="Slug dự án trong nền tảng bán hàng")
    ap.add_argument("--out", required=True, help="Thư mục đầu ra intake")
    ap.add_argument("--base-url", default=DEFAULT_API_BASE)
    ap.add_argument("--mcp-dir", help="Thư mục JSON đã kéo từ PropTech Remote MCP (OAuth 2.1 PKCE S256)")
    ap.add_argument("--skip-osm", action="store_true")
    ap.add_argument("--osm-radius-m", type=float, default=1200.0)
    ap.add_argument("--typology", choices=["highrise", "lowrise", "mixed"])
    args = ap.parse_args(argv)

    manifest = run_intake(
        slug=args.slug,
        out_dir=args.out,
        base_url=args.base_url,
        mcp_dir=args.mcp_dir,
        skip_osm=args.skip_osm,
        osm_radius_m=args.osm_radius_m,
        typology=args.typology,
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
