#!/usr/bin/env python3
"""build_example_bundle.py — Entrypoint tương thích ngược gọi generate_bundle.py
để dựng lại các gói ví dụ example-highrise & example-lowrise đạt --strict 0/0 theo chuẩn A1.
"""
from __future__ import annotations

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import generate_bundle  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("bundle_dir", help="Thư mục gói cần dựng lại")
    ap.add_argument("--with-preview-media", action="store_true", help="Sinh kèm layouts/ và amenities/ cho bản demo rời")
    args = ap.parse_args(argv)
    d = os.path.abspath(args.bundle_dir)
    res = generate_bundle.rebuild_from_behavior_dir(d, with_preview_media=args.with_preview_media)
    m = res["validation_report"]["measurements"]
    print("đã dựng %s: project=%s tam giác, context=%s tam giác, %d căn có pick_aabb_m, zip=%s (%d files)" % (
        d,
        m.get("project", {}).get("triangles", 0),
        m.get("context", {}).get("triangles", "-"),
        res["build_report"]["unit_count"],
        os.path.basename(res["zip_path"]),
        len(res["build_report"].get("zip_files", [])),
    ))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
