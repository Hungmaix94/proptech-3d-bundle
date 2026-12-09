#!/usr/bin/env python3
"""package_cms_zip.py — Đóng gói & kiểm định <slug>-bundle.zip cho cms_admin App Sale.

Khớp 100% luật bảo mật của app-sale/backend/apps/realestate/services/map3d_bundle_validation.py:
  - Cấm symlink, đường dẫn tuyệt đối, backslash, null byte, '..' traversal
  - Chỉ cho phép .json, .glb, .jpg, .jpeg, .png, .webp
  - Bỏ qua / không đóng gói .DS_Store, __MACOSX/
  - Tổng dung lượng giải nén <= 30 MB, dung lượng .zip <= 30 MB
  - Ghi nguyên tử qua file tạm + os.replace(...)
"""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import stat
import sys
import zipfile
from pathlib import PurePosixPath

ALLOWED_BUNDLE_EXTENSIONS = frozenset({".json", ".glb", ".jpg", ".jpeg", ".png", ".webp"})
MAX_ZIP_BYTES = 30 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 30 * 1024 * 1024
CORE_BUNDLE_FILES = frozenset({"behavior.json", "project.glb", "context.glb"})
EXCLUDED_FILENAMES = {".DS_Store", "build-report.json", "validation-report.json"}


def validate_relative_path(raw_name: str) -> str | None:
    if not raw_name or "\x00" in raw_name or "\\" in raw_name:
        return None
    if raw_name.startswith("/") or ":" in raw_name.split("/", 1)[0]:
        return None
    parts = PurePosixPath(raw_name).parts
    if not parts or any(part in ("..", ".", "") for part in parts):
        return None
    normalized = posixpath.normpath(raw_name)
    if normalized.startswith(("/", "..")):
        return None
    return normalized


def is_ignored_zip_entry(info: zipfile.ZipInfo) -> bool:
    name = info.filename
    return info.is_dir() or name.startswith("__MACOSX/") or name.endswith("/.DS_Store") or name == ".DS_Store"


def _unwrap_single_parent(entries: dict[str, bytes]) -> dict[str, bytes]:
    if "behavior.json" in entries or not entries:
        return entries
    top_dirs = {path.split("/", 1)[0] for path in entries if "/" in path}
    if len(top_dirs) != 1 or any("/" not in path for path in entries):
        return entries
    prefix = next(iter(top_dirs)) + "/"
    return {path[len(prefix):]: data for path, data in entries.items()}


def inspect_zip(zip_path: str) -> dict:
    errors: list[dict] = []
    warnings: list[dict] = []
    entries: dict[str, bytes] = {}
    if not os.path.isfile(zip_path):
        errors.append({"level": "error", "code": "ZIP_MISSING", "message": f"Không thấy tệp zip: {zip_path}", "path": zip_path})
        return {"ok": False, "errors": errors, "warnings": warnings, "entries": entries, "zip_bytes": 0, "uncompressed_bytes": 0}
    zip_bytes = os.path.getsize(zip_path)
    if zip_bytes == 0:
        errors.append({"level": "error", "code": "ZIP_EMPTY", "message": "Tệp zip rỗng", "path": zip_path})
        return {"ok": False, "errors": errors, "warnings": warnings, "entries": entries, "zip_bytes": 0, "uncompressed_bytes": 0}
    if zip_bytes > MAX_ZIP_BYTES:
        errors.append({"level": "error", "code": "ZIP_TOO_LARGE", "message": f"Tệp zip {zip_bytes} bytes > {MAX_ZIP_BYTES}", "path": zip_path})
        return {"ok": False, "errors": errors, "warnings": warnings, "entries": entries, "zip_bytes": zip_bytes, "uncompressed_bytes": 0}

    running_total = 0
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            declared = sum(info.file_size for info in zf.infolist() if not info.is_dir())
            if declared > MAX_UNCOMPRESSED_BYTES:
                errors.append({"level": "error", "code": "ZIP_TOO_LARGE", "message": f"Dung lượng giải nén khai báo {declared} > {MAX_UNCOMPRESSED_BYTES}", "path": zip_path})
                return {"ok": False, "errors": errors, "warnings": warnings, "entries": entries, "zip_bytes": zip_bytes, "uncompressed_bytes": declared}
            for info in zf.infolist():
                if is_ignored_zip_entry(info):
                    continue
                mode = (info.external_attr >> 16) & 0o170000
                if mode == stat.S_IFLNK:
                    errors.append({"level": "error", "code": "ZIP_SYMLINK", "message": f"Cấm symlink trong gói zip: {info.filename}", "path": info.filename})
                    continue
                rel = validate_relative_path(info.filename)
                if rel is None:
                    errors.append({"level": "error", "code": "ZIP_UNSAFE_PATH", "message": f"Đường dẫn không an toàn trong zip: {info.filename}", "path": info.filename})
                    continue
                suffix = PurePosixPath(rel).suffix.lower()
                if suffix not in ALLOWED_BUNDLE_EXTENSIONS:
                    errors.append({"level": "error", "code": "ZIP_INVALID_EXTENSION", "message": f"Đuôi tệp không hợp lệ trong zip: {rel}", "path": rel})
                    continue
                remaining = MAX_UNCOMPRESSED_BYTES - running_total
                with zf.open(info, "r") as fh:
                    blob = fh.read(remaining + 1)
                if len(blob) > remaining:
                    errors.append({"level": "error", "code": "ZIP_TOO_LARGE", "message": f"Tổng giải nén vượt {MAX_UNCOMPRESSED_BYTES} bytes", "path": rel})
                    break
                running_total += len(blob)
                entries[rel] = blob
    except zipfile.BadZipFile as exc:
        errors.append({"level": "error", "code": "ZIP_BAD_ARCHIVE", "message": f"Tệp zip hỏng: {exc}", "path": zip_path})
        return {"ok": False, "errors": errors, "warnings": warnings, "entries": {}, "zip_bytes": zip_bytes, "uncompressed_bytes": 0}

    unwrapped = _unwrap_single_parent(entries)
    if not errors and ("behavior.json" not in unwrapped or "project.glb" not in unwrapped):
        errors.append({"level": "error", "code": "ZIP_MISSING_FILES", "message": "Gói zip thiếu behavior.json hoặc project.glb", "path": zip_path})
    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "entries": unwrapped,
        "files": sorted(unwrapped.keys()),
        "zip_bytes": zip_bytes,
        "uncompressed_bytes": running_total,
    }


def package_bundle_zip(
    bundle_dir: str,
    out_zip: str | None = None,
    include_reports: bool = False,
    with_preview_media: bool = False,
) -> dict:
    bundle_dir = os.path.abspath(bundle_dir)
    behavior_path = os.path.join(bundle_dir, "behavior.json")
    if not os.path.isfile(behavior_path):
        raise FileNotFoundError(f"Không thấy behavior.json tại {bundle_dir}")
    with open(behavior_path, encoding="utf-8") as fh:
        behavior = json.load(fh)
    slug = (behavior.get("project_ref") or {}).get("slug") or os.path.basename(bundle_dir)
    target_zip = os.path.abspath(out_zip) if out_zip else os.path.join(bundle_dir, f"{slug}-bundle.zip")
    os.makedirs(os.path.dirname(target_zip), exist_ok=True)

    has_declared_context = (behavior.get("assets") or {}).get("context") is not None
    candidates: list[tuple[str, str]] = []
    if with_preview_media:
        for root, dirs, files in os.walk(bundle_dir, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d != "__MACOSX" and not d.startswith(".") and not os.path.islink(os.path.join(root, d)))
            for fn in sorted(files):
                if fn.startswith(".") or ".tmp." in fn:
                    continue
                if not include_reports and fn in EXCLUDED_FILENAMES:
                    continue
                full = os.path.join(root, fn)
                if os.path.islink(full):
                    continue
                rel = os.path.relpath(full, bundle_dir).replace(os.sep, "/")
                if rel == "context.glb" and not has_declared_context:
                    continue
                suffix = PurePosixPath(rel).suffix.lower()
                if suffix == ".zip" or suffix not in ALLOWED_BUNDLE_EXTENSIONS:
                    continue
                if validate_relative_path(rel) is None:
                    continue
                candidates.append((full, rel))
    else:
        allowed_core = set(CORE_BUNDLE_FILES)
        if not has_declared_context:
            allowed_core.discard("context.glb")
        if include_reports:
            allowed_core.update({"build-report.json", "validation-report.json"})
        for rel in sorted(allowed_core):
            full = os.path.join(bundle_dir, rel)
            if os.path.isfile(full) and not os.path.islink(full):
                candidates.append((full, rel))

    tmp_zip = f"{target_zip}.tmp.{os.getpid()}"
    try:
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for full, rel in candidates:
                zf.write(full, rel)
        os.replace(tmp_zip, target_zip)
    finally:
        if os.path.exists(tmp_zip):
            os.remove(tmp_zip)

    report = inspect_zip(target_zip)
    report["zip_path"] = target_zip
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("target", help="Thư mục gói hoặc file .zip (khi dùng --verify)")
    ap.add_argument("--out", help="Đường dẫn file .zip đầu ra")
    ap.add_argument("--verify", action="store_true", help="Chỉ kiểm tra file .zip có sẵn")
    ap.add_argument("--with-preview-media", action="store_true", help="Đóng gói kèm thư mục ảnh xem trước 2D rời (layouts/, amenities/)")
    ap.add_argument("--json", action="store_true", help="In JSON")
    args = ap.parse_args(argv)

    if args.verify or args.target.endswith(".zip"):
        res = inspect_zip(args.target)
    else:
        res = package_bundle_zip(args.target, args.out, with_preview_media=args.with_preview_media)
    out = {k: v for k, v in res.items() if k != "entries"}
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        status = "ĐẠT" if out["ok"] else "LỖI"
        print(f"CMS ZIP {status}: {out.get('zip_path', args.target)} ({len(out.get('files', []))} files, {out.get('zip_bytes', 0)} bytes)")
        for e in out["errors"]:
            print(f"  ✗ {e['code']}: {e['message']}")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
