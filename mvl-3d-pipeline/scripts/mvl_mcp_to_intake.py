#!/usr/bin/env python3
"""Chuyển dữ liệu JSON thô gọi từ mvl-mcp (list_apis / call_api) sang thư mục --mcp-dir chuẩn cho proptech-3d-bundle."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from typing import Any

SENSITIVE_LIVE_KEYS = frozenset({
    "price",
    "listed_price",
    "unit_price",
    "total_price",
    "base_price",
    "selling_price",
    "status",
    "unit_status",
    "sale_status",
    "available_count",
    "available_units",
    "sold",
    "sold_count",
    "inventory",
    "phone",
    "phone_number",
    "mobile",
    "email",
    "password",
    "token",
    "access_token",
    "refresh_token",
    "contacts",
    "contact_phone",
    "contact_email",
    "employee_id",
    "full_name",
    "customer_name",
    "buyer_name",
    "id_card",
    "cccd",
    "cmnd",
})

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".pdf")


def scrub_sensitive(obj: Any) -> Any:
    """Đệ quy loại bỏ mọi khóa giá/trạng thái live và thông tin cá nhân."""
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            if str(k).strip().lower() in SENSITIVE_LIVE_KEYS:
                continue
            cleaned[k] = scrub_sensitive(v)
        return cleaned
    if isinstance(obj, list):
        return [scrub_sensitive(item) for item in obj]
    return obj


def unwrap_payload(raw: Any, prefer_list: bool = False) -> Any:
    """Mở lớp bọc chuẩn MCP/DRF (`data`, `results`, `items`, `payload`) thành dict/list thuần."""
    cur = raw
    for _ in range(4):
        if isinstance(cur, dict):
            if "data" in cur and isinstance(cur["data"], (dict, list)):
                cur = cur["data"]
                continue
            if "payload" in cur and isinstance(cur["payload"], (dict, list)):
                cur = cur["payload"]
                continue
            if prefer_list:
                for list_key in ("results", "items", "records", "rows", "buildings", "units"):
                    if list_key in cur and isinstance(cur[list_key], list):
                        return cur[list_key]
        break
    if prefer_list and isinstance(cur, dict):
        for list_key in ("results", "items", "records", "rows", "buildings", "units"):
            if list_key in cur and isinstance(cur[list_key], list):
                return cur[list_key]
    return cur


def _read_first_existing(raw_dir: str, candidates: tuple[str, ...]) -> Any:
    for name in candidates:
        path = os.path.join(raw_dir, name)
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
    return None


def _atomic_write_json(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def extract_media_catalog(documents_raw: Any, project: dict[str, Any]) -> list[dict[str, str]]:
    """Trích danh mục ảnh phối cảnh / mặt bằng hợp lệ từ kết quả tài liệu MCP và dự án."""
    items: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    def _add(label: str, url: Any, kind: str) -> None:
        if not isinstance(url, str):
            return
        clean_url = url.strip()
        if not clean_url or clean_url in seen_urls:
            return
        base_no_q = clean_url.lower().split("?")[0]
        is_img_or_doc = base_no_q.endswith(IMAGE_EXTS) or "/download" in base_no_q or kind in ("banner", "thumbnail", "floor_plan")
        if not is_img_or_doc:
            return
        seen_urls.add(clean_url)
        items.append({"label": label, "url": clean_url, "kind": kind})

    for key in ("banner_url", "thumbnail_url", "floor_plan", "master_plan_url"):
        val = project.get(key)
        if isinstance(val, dict):
            _add(key, val.get("url") or val.get("file_url"), key)
        else:
            _add(key, val, key)

    docs = unwrap_payload(documents_raw, prefer_list=True) if documents_raw is not None else []
    if isinstance(docs, list):
        for idx, doc in enumerate(docs):
            if not isinstance(doc, dict):
                continue
            label = str(doc.get("title") or doc.get("name") or doc.get("file_name") or f"doc_{idx}").strip()
            kind = str(doc.get("category") or doc.get("doc_type") or "document").strip()
            for url_key in ("file_url", "url", "download_url", "presigned_url", "image_url", "file"):
                if doc.get(url_key):
                    _add(label, doc.get(url_key), kind)
                    break
    return items


def _download_catalog_media(catalog: list[dict[str, str]], media_dir: str) -> list[dict[str, str]]:
    os.makedirs(media_dir, exist_ok=True)
    saved: list[dict[str, str]] = []
    for idx, entry in enumerate(catalog):
        url = entry["url"]
        if not url.startswith(("http://", "https://")):
            continue
        ext = ".png" if ".png" in url.lower().split("?")[0] else (".webp" if ".webp" in url.lower().split("?")[0] else (".pdf" if ".pdf" in url.lower().split("?")[0] else ".jpg"))
        safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in entry["label"])[:48].strip("_") or f"asset_{idx}"
        dest = os.path.join(media_dir, f"{idx:02d}_{safe}{ext}")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mvl-3d-pipeline/1.0"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = resp.read()
            if data and len(data) <= 30 * 1024 * 1024:
                tmp = f"{dest}.tmp.{os.getpid()}"
                with open(tmp, "wb") as fh:
                    fh.write(data)
                os.replace(tmp, dest)
                saved.append({**entry, "local_path": dest})
        except Exception:
            continue
    return saved


def convert_raw_mcp_dir(
    raw_dir: str,
    mcp_dir: str,
    slug: str | None = None,
    download_media: bool = False,
    media_dir: str | None = None,
) -> dict[str, Any]:
    """Chuyển toàn bộ thư mục JSON thô từ mvl-mcp thành thư mục --mcp-dir sạch."""
    project_raw = _read_first_existing(
        raw_dir,
        ("project.json", "realestate_projects_retrieve.json", "realestate_projects_list.json"),
    )
    project_unwrapped = unwrap_payload(project_raw) if project_raw is not None else {}
    if isinstance(project_unwrapped, list):
        matched = [p for p in project_unwrapped if isinstance(p, dict) and (not slug or p.get("slug") == slug)]
        project_dict = matched[0] if matched else (project_unwrapped[0] if project_unwrapped and isinstance(project_unwrapped[0], dict) else {})
    elif isinstance(project_unwrapped, dict):
        project_dict = dict(project_unwrapped)
    else:
        project_dict = {}
    if slug and not project_dict.get("slug"):
        project_dict["slug"] = slug
    project_clean = scrub_sensitive(project_dict)

    units_raw = _read_first_existing(
        raw_dir,
        ("units.json", "realestate_product_inventories_list.json", "inventories.json"),
    )
    units_list = unwrap_payload(units_raw, prefer_list=True) if units_raw is not None else []
    if not isinstance(units_list, list):
        units_list = []
    units_clean = scrub_sensitive(units_list)

    buildings_raw = _read_first_existing(
        raw_dir,
        ("buildings.json", "realestate_project_buildings_list.json"),
    )
    buildings_list = unwrap_payload(buildings_raw, prefer_list=True) if buildings_raw is not None else []
    if not isinstance(buildings_list, list):
        buildings_list = []
    buildings_clean = scrub_sensitive(buildings_list)

    subdivisions_raw = _read_first_existing(
        raw_dir,
        ("subdivisions.json", "realestate_project_subdivisions_list.json"),
    )
    if subdivisions_raw is not None and not project_clean.get("subdivisions"):
        subs = unwrap_payload(subdivisions_raw, prefer_list=True)
        if isinstance(subs, list):
            project_clean["subdivisions"] = scrub_sensitive(subs)

    amenities_raw = _read_first_existing(
        raw_dir,
        ("amenities.json", "realestate_project_amenities_list.json"),
    )
    if amenities_raw is not None and not project_clean.get("amenities"):
        ams = unwrap_payload(amenities_raw, prefer_list=True)
        if isinstance(ams, list):
            project_clean["amenities"] = scrub_sensitive(ams)

    map_raw = _read_first_existing(raw_dir, ("map.json", "project_map.json"))
    map_clean = scrub_sensitive(unwrap_payload(map_raw)) if map_raw is not None else {}
    if not isinstance(map_clean, dict):
        map_clean = {}

    osm_raw = _read_first_existing(raw_dir, ("osm.json", "osm_context.json"))
    osm_clean = unwrap_payload(osm_raw) if osm_raw is not None else {}
    if not isinstance(osm_clean, dict):
        osm_clean = {}

    matrices_raw = _read_first_existing(raw_dir, ("matrices.json", "floor_axis_matrix.json"))
    matrices_clean = scrub_sensitive(unwrap_payload(matrices_raw)) if matrices_raw is not None else None

    docs_raw = _read_first_existing(
        raw_dir,
        ("documents.json", "realestate_projects_documents_search_list.json", "realestate_projects_documents_list.json"),
    )
    media_catalog = extract_media_catalog(docs_raw, project_clean)

    os.makedirs(mcp_dir, exist_ok=True)
    _atomic_write_json(os.path.join(mcp_dir, "project.json"), project_clean)
    _atomic_write_json(os.path.join(mcp_dir, "units.json"), units_clean)
    _atomic_write_json(os.path.join(mcp_dir, "buildings.json"), buildings_clean)
    _atomic_write_json(os.path.join(mcp_dir, "map.json"), map_clean)
    _atomic_write_json(os.path.join(mcp_dir, "osm.json"), osm_clean)
    if isinstance(matrices_clean, dict):
        _atomic_write_json(os.path.join(mcp_dir, "matrices.json"), matrices_clean)
    _atomic_write_json(os.path.join(mcp_dir, "media-catalog.json"), media_catalog)

    downloaded: list[dict[str, str]] = []
    if download_media and media_catalog:
        target_media = media_dir or os.path.join(mcp_dir, "media")
        downloaded = _download_catalog_media(media_catalog, target_media)

    return {
        "slug": project_clean.get("slug") or slug,
        "mcp_dir": os.path.abspath(mcp_dir),
        "units_count": len(units_clean),
        "buildings_count": len(buildings_clean),
        "media_catalog_count": len(media_catalog),
        "downloaded_media_count": len(downloaded),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--raw-dir", required=True, help="Thư mục JSON thô lưu kết quả từ mvl-mcp call_api")
    ap.add_argument("--mcp-dir", required=True, help="Thư mục --mcp-dir đầu ra cho fetch_project_inputs.py")
    ap.add_argument("--slug", help="Slug dự án (dùng để lọc danh sách dự án hoặc điền mặc định)")
    ap.add_argument("--download-media", action="store_true", help="Tải thêm các URL ảnh/tài liệu công khai vào --media-dir")
    ap.add_argument("--media-dir", help="Thư mục lưu ảnh tải về (mặc định: <mcp-dir>/media)")
    args = ap.parse_args(argv)

    summary = convert_raw_mcp_dir(
        raw_dir=args.raw_dir,
        mcp_dir=args.mcp_dir,
        slug=args.slug,
        download_media=args.download_media,
        media_dir=args.media_dir,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
