---
name: proptech-3d-bundle
version: 2.3.0
license: MIT
description: Use when creating, normalizing, packaging, or validating 3D real-estate bundles (project.glb, context.glb, behavior.json, CMS zip), 3D amenities, floor hover/cut interactions, sky, foliage, and WebGL tiers for PropTech Web and Flutter native. Kích hoạt khi tạo mô hình 3D dự án, tiện ích nội khu, hover/cắt tầng, đóng gói zip CMS hoặc lint đầu vào/đầu ra gói 3D.
---

# PropTech 3D Bundle

## Hướng dẫn nhanh (Tiếng Việt)

Sinh, đóng gói, kiểm định gói 3D bất động sản dùng chung cho Web (Three.js + MapLibre) và Flutter native (`flutter_scene 0.24.6` trên Flutter GPU, không WebView).

| Tệp trong `<slug>-bundle.zip` | Nội dung | Giới hạn |
|---|---|---|
| `behavior.json` | Gốc địa lý, camera, tòa/tầng/trục (`footprint_xz_m`), căn, nắng, tiện ích (`focus_camera`, `pick_aabb_m`) | Schema `1.1`, không ảnh rời, không giá/trạng thái |
| `project.glb` | Mô hình dự án (tòa cong/đa giác + viền ngoài), texture nhúng | 150.000 tam giác, 12 MB |
| `context.glb` | Nhà, đường, nước, công viên xung quanh | 50.000 tam giác, 3 MB |

Quy trình bắt buộc (đọc `GET` từ Production API, chỉ tải `.zip` thử nghiệm lên Dev/Staging/Local; mỗi bước thoát mã 0):

```bash
PROPTECH_API_BASE="https://<prod-api>/public" python3 scripts/fetch_project_inputs.py <slug> --out <intake_dir>
python3 scripts/lint_io.py input <intake_dir> --strict
python3 scripts/generate_bundle.py <intake_dir> --out <out_dir>
python3 scripts/package_cms_zip.py <out_dir>
python3 scripts/lint_io.py output <out_dir> --input <intake_dir> --strict
```

Mỗi phát hiện của `lint_io.py` có `agent_fix_hint` (`INPUT_NON_PROD_SOURCE`, `OUTPUT_PARCEL_CROSSES_TRUNK_ROAD`, `OUTPUT_LOWRISE_UNIT_CAMERA_MISSING`); thiếu dữ liệu có `ask_user_prompt`: hỏi người dùng, không tự bịa. `--fix` sửa metadata tất định.

Quy tắc v2.0: `fetch_project_inputs.py` tải ảnh vào `media/`; AI xem ảnh rồi ghi `site_plan.json` (`architecture_style` bảng màu thật, `ground_plan_image` + `ground_uv_corners_m` dán mặt bằng lên `DECOR__ground`, `contiguous_rows`, `units_placement_m` bám pin `map.json`, `decor_houses_m`, `glass-dome`/`light-tower`, cây 4 tông); node `[A-Za-z0-9_-]` nối `__`; ẩn `FLOOR__`, `UNIT__`; camera thấp tầng hướng ra quảng trường; trục cao tầng có `footprint_xz_m` + `floor_keys`. Viewer tải 2 chặng (`project.glb` trước, `context.glb` sau).

Quy tắc v2.3: Blender pass tùy chọn `python3 scripts/blender_build_bundle.py --bundle <out_dir>` (tìm `PROPTECH_BLENDER_BIN`, PATH, `/Applications/Blender.app`); `blender_postprocess.py` khôi phục tên, extras, ảnh, mesh gốc (giữ `COLOR_0` cây), xóa `extensions`, AO chỉ nướng lại `__SHELL`/`__MASS`; `batch_draws.py` gộp lệnh vẽ `<= 42`; validator thêm mã `GLB_NORMAL_WITHOUT_TANGENT`.

Quy tắc v2.3.1 (cao tầng chi tiết): `site_plan.json` thêm `highrise_facade` (`ribbon_every_floors`, `balcony_glass`, `piers`, `crown_floors`, `mast_m`, `bay_w_m`, `tile_bays 3` × `tile_floors 2` → ô texture facade khớp đáy tầng thật, texel `>= 64 px/m`, cột lan can mỗi bay), `rooftop`/`facade` từng tòa trong `buildings_layout`, `podium_blocks_m` (`DECOR__podium_base` kính BLEND + đế đá), `decor_buildings_m` dãy nhà phố (`DECOR__site_mass`, extras `layer=site_mass`), `use_ground_plan_roads`; có `ground_plan_image` thì KHÔNG dựng đường chữ thập mặc định. Mặt bên mọi lăng trụ quấn thuận pháp tuyến (test `test_mesh_winding.py`), nếu ngược sẽ bị cull → tháp tối, không sáng đèn.

## Output Contract (A1 Core 3-File Bundle)

All 3D textures are embedded in `project.glb`; the zip holds ONLY 3 files:
1. `behavior.json`: schema `"1.1"`, `origin_geo`, `camera`, `buildings[]` (`footprint_xz_m`, `axes[].footprint_xz_m`, `floor_keys`), `zones[]`, `units[]` (`pick_aabb_m`, low-rise `focus_camera` + `view_override`), `sun`, `amenities` (`focus_camera`, `pick_aabb_m`), `connectivity`, `quality_tiers`; zero loose image paths, zero price/status keys.
2. `project.glb`: plain glTF 2.0, `extensionsUsed = []`, `<= 150,000` tris, `<= 12 MB`, embedded images `<= 2048px`; `COLOR_0` vertex AO (not on `UNIT__`/`FLOOR__`), MR/normal/emissive JPEG 4:4:4, `TANGENT`, foliage `MASK`, optional `render_style`. `BLDG__<tower>__SHELL` visible; `FLOOR__` and `UNIT__<code>` hidden (`UNIT__ <= 12` tris, height `<= 0.15m`).
3. `context.glb`: plain glTF 2.0, `<= 50,000` tris, `<= 3 MB`: `CONTEXT__buildings`, `CONTEXT__roads`, `CONTEXT__trees`, plus real OSM `CONTEXT__water`, `CONTEXT__park`, `CONTEXT__rails`.

Also emitted: `build-report.json`, `validation-report.json`, `<slug>-bundle.zip` (flat, ready for `POST /api/cms/projects/{id}/map3d-bundle/`). `--with-preview-media` adds `layouts/` and `amenities/` PNGs for offline demos.

Self-checks: `python3 scripts/lint_io.py --selfcheck`, `python3 scripts/validate_bundle.py --selfcheck`, `python3 -m unittest discover -s tests -v`. Keep the shared UI viewer generic and slug-free.

## References

- [Viewer Interaction & Parity Contract](references/viewer-interaction-contract.md)
- [glTF & Tier Conventions](references/glb-conventions.md)
- [Behavior Schema 1.1](references/behavior-schema.json)
- [Amenities, Sky & Foliage Recipes](references/amenity-and-foliage-recipes.md)
- [Data Intake & CMS Packaging](references/intake-and-cms-packaging.md)
- [Validation & Visual Checklist](references/validation-checklist.md)
- [Photoreal Material Recipes](references/photoreal-material-recipes.md)
- [Blender Geometry Nodes Pipeline](references/blender-geometry-nodes.md)
- Examples: [Highrise](references/example-highrise/behavior.json), [Lowrise](references/example-lowrise/behavior.json)
