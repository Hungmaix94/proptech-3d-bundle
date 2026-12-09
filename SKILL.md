---
name: proptech-3d-bundle
version: 1.1.0
license: MIT
description: Use when creating, normalizing, packaging, or validating 3D real-estate bundles (project.glb, context.glb, behavior.json, CMS zip), 3D amenities, sky, foliage, and WebGL tiers for PropTech Web and Flutter native. Kích hoạt khi tạo mô hình 3D dự án, sinh gói 3D chuẩn project.glb context.glb behavior.json, đóng gói zip CMS hoặc kiểm định chất lượng 3D.
---

# PropTech 3D Bundle

## Hướng dẫn nhanh (Tiếng Việt)

Sinh, đóng gói và kiểm định gói 3D bất động sản dùng chung cho Web (Three.js + MapLibre) và Flutter native (`flutter_scene 0.24.6` trên Flutter GPU, không dùng WebView).

| Tệp trong `<slug>-bundle.zip` | Nội dung | Giới hạn |
|---|---|---|
| `behavior.json` | Gốc địa lý, camera, tòa, căn, nắng, tiện ích | Schema `1.1`, không ảnh rời, không giá/trạng thái |
| `project.glb` | Mô hình dự án, texture nhúng sẵn | 150.000 tam giác, 8 MB |
| `context.glb` | Nhà, đường, nước, công viên xung quanh | 50.000 tam giác, 3 MB |

Quy trình 3 bước bắt buộc (mỗi bước phải thoát mã 0):

```bash
python3 scripts/lint_io.py input <config_or_intake> --strict
python3 scripts/generate_bundle.py <config_or_intake> --out <out_dir>
python3 scripts/package_cms_zip.py <out_dir>
python3 scripts/lint_io.py output <out_dir> --input <config_or_intake> --strict
```

Mỗi phát hiện của `lint_io.py` có `agent_fix_hint`; thiếu dữ liệu thì có `ask_user_prompt`: hỏi lại người dùng, không tự bịa giá trị. Rồi chạy `validate_bundle.py <out_dir> --strict --json`.

Quy tắc cốt lõi: tên node `[A-Za-z0-9_-]` nối bằng `__`; ẩn `FLOOR__`, `UNIT__` bằng `extras.visible=false`, không ẩn `DECOR__`, `CONTEXT__`; tối đa 50 draw call; `--strict` phải 0 lỗi, 0 cảnh báo trước khi tải zip lên CMS.

## Output Contract (A1 Core 3-File Bundle)

All textures are embedded in `project.glb`; the zip holds ONLY 3 files (2D popup images come from the CMS API):
1. `behavior.json`: schema `"1.1"`, `origin_geo`, `camera`, `buildings[]`/`zones[]`, `units[]` with `pick_aabb_m`, `sun`, `amenities`, `quality_tiers`; no loose image paths, no price/status keys.
2. `project.glb`: plain glTF 2.0, `extensionsUsed = []`, `<= 150,000` tris, `<= 8 MB`, embedded images `<= 2048px`. `BLDG__<tower>__SHELL` visible; `FLOOR__` and `UNIT__<code>` hidden (`UNIT__ <= 12` tris).
3. `context.glb`: plain glTF 2.0, `<= 50,000` tris, `<= 3 MB`: `CONTEXT__buildings`, `CONTEXT__roads`, `CONTEXT__water`, `CONTEXT__park`.

Also emitted: `build-report.json`, `validation-report.json`, `<slug>-bundle.zip` (flat, ready for `POST /api/cms/projects/{id}/map3d-bundle/`). `--with-preview-media` adds `layouts/` and `amenities/` PNGs for offline demos.

Self-checks: `python3 scripts/lint_io.py --selfcheck`, `python3 scripts/validate_bundle.py --selfcheck`, `python3 -m unittest discover -s tests -v`. Keep the shared UI viewer generic and slug-free.

## References

- [glTF & Tier Conventions](references/glb-conventions.md)
- [Behavior Schema 1.1](references/behavior-schema.json)
- [Amenities, Sky & Foliage Recipes](references/amenity-and-foliage-recipes.md)
- [Data Intake & CMS Packaging](references/intake-and-cms-packaging.md)
- [Validation & Visual Checklist](references/validation-checklist.md)
- Examples: [Highrise](references/example-highrise/behavior.json), [Lowrise](references/example-lowrise/behavior.json)
