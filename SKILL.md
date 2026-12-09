---
name: proptech-3d-bundle
version: 1.0.1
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

Chạy nhanh:

```bash
python3 scripts/generate_bundle.py <config_or_intake> --out <out_dir>
python3 scripts/package_cms_zip.py <out_dir>
python3 scripts/validate_bundle.py <out_dir> --strict --json
```

Quy tắc cốt lõi: tên node `[A-Za-z0-9_-]` nối bằng `__`; ẩn `FLOOR__`, `UNIT__` bằng `extras.visible=false`, không ẩn `DECOR__`, `CONTEXT__`; tối đa 50 draw call; `--strict` phải 0 lỗi, 0 cảnh báo trước khi tải zip lên CMS.

## Output Contract (A1 Core 3-File Bundle)

Generation embeds all 3D textures in `project.glb` and zips ONLY 3 files into `<slug>-bundle.zip` (2D popup images come from the CMS API):
1. `behavior.json`: schema `"1.1"`, `origin_geo`, `assets`, `camera`, `typology`, `buildings[]`/`zones[]`, `units[]` with `pick_aabb_m`, `sun`, `amenities`, `connectivity`, `quality_tiers`, `live_data`, `map_base`, `meta`; zero loose image paths, zero price/status keys.
2. `project.glb`: plain glTF 2.0, `extensionsUsed = []`, `<= 150,000` tris, `<= 8 MB`, embedded PNG/JPEG `<= 2048px`, `<= 1.5 MB` total.
   - `DECOR__ground` cropped clean (`< 2%` white pixels in 8px border).
   - `BLDG__<tower>__SHELL` visible with facade `baseColorTexture` and `NORMAL`.
   - `FLOOR__<tower>__<floor>` hidden, keeps facade walls, border rim, UV-mapped floorplan top.
   - `UNIT__<code>` hidden, `<= 12` tris: flat polygon (`height <= 0.15m`, `<= 14` vertices) on `y_top_slab` (highrise) or lot pick shell (lowrise).
3. `context.glb`: plain glTF 2.0, `<= 50,000` tris, `<= 3 MB`: `CONTEXT__buildings` (excluding parcel), `CONTEXT__roads`, `CONTEXT__water`, `CONTEXT__park`.
4. `build-report.json`, `validation-report.json` (`--strict`: 0 errors, 0 warnings).
5. `<slug>-bundle.zip`: flat, ready for `POST /api/cms/projects/{id}/map3d-bundle/`.

`--with-preview-media` adds `layouts/` and `amenities/` PNGs (`<= 2048px`) to `behavior.json` and the zip for offline demos.

```bash
python3 scripts/fetch_project_inputs.py <slug> --out <intake_dir>
python3 scripts/validate_bundle.py --zip <out_dir>/<slug>-bundle.zip --strict
python3 scripts/validate_bundle.py --selfcheck
python3 -m unittest discover -s tests -v
```

Keep the shared UI viewer generic and slug-free; keep coordinates and palettes in manifests.

## References

- [glTF & Tier Conventions](references/glb-conventions.md)
- [Behavior Schema 1.1](references/behavior-schema.json)
- [Amenities, Sky & Foliage Recipes](references/amenity-and-foliage-recipes.md)
- [Data Intake & CMS Packaging](references/intake-and-cms-packaging.md)
- [Validation & Visual Checklist](references/validation-checklist.md)
- Examples: [Highrise](references/example-highrise/behavior.json), [Lowrise](references/example-lowrise/behavior.json)
