---
name: proptech-3d-bundle
version: 1.5.0
license: MIT
description: Use when creating, normalizing, packaging, or validating 3D real-estate bundles (project.glb, context.glb, behavior.json, CMS zip), 3D amenities, floor hover/cut interactions, sky, foliage, and WebGL tiers for PropTech Web and Flutter native. Kích hoạt khi tạo mô hình 3D dự án, tiện ích nội khu, hover/cắt tầng, đóng gói zip CMS hoặc lint đầu vào/đầu ra gói 3D.
---

# PropTech 3D Bundle

## Hướng dẫn nhanh (Tiếng Việt)

Sinh, đóng gói và kiểm định gói 3D bất động sản dùng chung cho Web (Three.js + MapLibre) và Flutter native (`flutter_scene 0.24.6` trên Flutter GPU, không dùng WebView).

| Tệp trong `<slug>-bundle.zip` | Nội dung | Giới hạn |
|---|---|---|
| `behavior.json` | Gốc địa lý, camera, tòa/tầng/trục (`footprint_xz_m`), căn, nắng, tiện ích (`focus_camera`, `pick_aabb_m`) | Schema `1.1`, không ảnh rời, không giá/trạng thái |
| `project.glb` | Mô hình dự án (hỗ trợ biên dạng tòa cong/đa giác + viền ngoài), texture nhúng sẵn | 150.000 tam giác, 8 MB |
| `context.glb` | Nhà, đường, nước, công viên xung quanh | 50.000 tam giác, 3 MB |

Quy trình bắt buộc (đọc `GET` từ Production API, chỉ tải `.zip` thử nghiệm lên Dev/Staging/Local; mỗi bước thoát mã 0):

```bash
PROPTECH_API_BASE="https://<prod-api>/public" python3 scripts/fetch_project_inputs.py <slug> --out <intake_dir>
python3 scripts/lint_io.py input <intake_dir> --strict
python3 scripts/generate_bundle.py <intake_dir> --out <out_dir>
python3 scripts/package_cms_zip.py <out_dir>
python3 scripts/lint_io.py output <out_dir> --input <intake_dir> --strict
```

Mỗi phát hiện của `lint_io.py` có `agent_fix_hint` (chặn nguồn non-prod `INPUT_NON_PROD_SOURCE`, tọa độ làm tròn `INPUT_COORD_LOW_PRECISION`, và lô đất tràn qua quốc lộ `OUTPUT_PARCEL_CROSSES_TRUNK_ROAD`); thiếu dữ liệu có `ask_user_prompt`: hỏi người dùng, không tự bịa. Hỗ trợ `--fix` cho metadata tất định.

Quy tắc cốt lõi: tên node `[A-Za-z0-9_-]` nối bằng `__`; ẩn `FLOOR__`, `UNIT__` bằng `extras.visible=false`, không ẩn `DECOR__`, `CONTEXT__`; tối đa 50 draw call; lô đất thấp tầng hỗ trợ đa giác `parcel_polygon_m`, xoay theo trục đường thật OSM và `site_plan.json`; trục cao tầng xuất `footprint_xz_m` + `floor_keys`; tiện ích có `focus_camera` + `pick_aabb_m`; tầng hết hàng báo hết hàng, không cắt tầng và ẩn khỏi cột chọn. Viewer v1.5: ẩn tiện ích khuất sau tòa; khối nổi căn bám đa giác CAD (`0.75m` hover / `0.95m` chọn); life layer `castShadow = false`, zero cấp phát; tải 2 chặng (`project.glb` trước, `context.glb` sau).

## Output Contract (A1 Core 3-File Bundle)

All 3D textures are embedded in `project.glb`; the zip holds ONLY 3 files (2D popup images come from the CMS API):
1. `behavior.json`: schema `"1.1"`, `origin_geo`, `camera`, `buildings[]` (optional `footprint_xz_m`, `axes[].footprint_xz_m`, `floor_keys`), `zones[]`, `units[]` (`pick_aabb_m`), `sun`, `amenities` (`focus_camera`, `pick_aabb_m`), `connectivity`, `quality_tiers`; zero loose image paths, zero price/status keys.
2. `project.glb`: plain glTF 2.0, `extensionsUsed = []`, `<= 150,000` tris, `<= 8 MB`, embedded images `<= 2048px`. `BLDG__<tower>__SHELL` visible with exterior outline rim; `FLOOR__` and `UNIT__<code>` hidden (`UNIT__ <= 12` tris, height `<= 0.15m`).
3. `context.glb`: plain glTF 2.0, `<= 50,000` tris, `<= 3 MB`: `CONTEXT__buildings`, `CONTEXT__roads`, `CONTEXT__water`, `CONTEXT__park`.

Also emitted: `build-report.json`, `validation-report.json`, `<slug>-bundle.zip` (flat, ready for `POST /api/cms/projects/{id}/map3d-bundle/`). `--with-preview-media` adds `layouts/` and `amenities/` PNGs for offline demos.

Self-checks: `python3 scripts/lint_io.py --selfcheck`, `python3 scripts/validate_bundle.py --selfcheck`, `python3 -m unittest discover -s tests -v`. Keep the shared UI viewer generic and slug-free.

## References

- [Viewer Interaction & Parity Contract](references/viewer-interaction-contract.md)
- [glTF & Tier Conventions](references/glb-conventions.md)
- [Behavior Schema 1.1](references/behavior-schema.json)
- [Amenities, Sky & Foliage Recipes](references/amenity-and-foliage-recipes.md)
- [Data Intake & CMS Packaging](references/intake-and-cms-packaging.md)
- [Validation & Visual Checklist](references/validation-checklist.md)
- Examples: [Highrise](references/example-highrise/behavior.json), [Lowrise](references/example-lowrise/behavior.json)
