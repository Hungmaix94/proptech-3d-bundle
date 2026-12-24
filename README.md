# proptech-3d-bundle

Unified PropTech 3D real-estate bundle generator, packager and validator.
Produces one portable 3-file bundle (`behavior.json` 1.1 + `project.glb` + `context.glb`) that renders identically on Web (Three.js + MapLibre) and Flutter Native (`flutter_scene 0.24.6` on Flutter GPU, never WebView).

Bộ công cụ sinh, đóng gói và kiểm định gói 3D bất động sản: một gói 3 tệp dùng chung cho Web và Flutter Native.

## Video Demo / Video giới thiệu

- High-Rise & Township v2.3.2 Live Verification (1440x900: grounded tower podium floor-cut, real floorplans, smooth glass dome & Mansard rows): https://pub-dd118e9f58254711a5ec2f75e6bf0530.r2.dev/test-videos/manual/proptech-3d-v232/devonline-202612180859-d1c4bbd0.mp4
- Full Web, CMS & Low-Rise Township 3D Walkthrough (1440x900, 48kHz Northern Vietnamese narration): https://pub-dd118e9f58254711a5ec2f75e6bf0530.r2.dev/test-videos/proptech3d/bundle-showcase-v16/demo-202612100912-d1c4bbd0.mp4

## Install / Cài đặt

One command, works with any agent supported by the skills CLI:

```bash
npx skills add Hungmaix94/proptech-3d-bundle
```

Lệnh trên cài skill vào agent của bạn; agent tự kích hoạt khi bạn tạo, chuẩn hóa, đóng gói hoặc kiểm định gói 3D.

### Companion MCP Pipeline (optional / authenticated)

This repository also includes an optional companion skill folder [`mvl-3d-pipeline`](mvl-3d-pipeline/SKILL.md) for pulling project inputs via `mvl-mcp` and uploading validated bundles to an authenticated CMS backend over presigned URLs or multipart upload:

```bash
# Install only the companion MCP intake & upload skill (requires an authenticated account / MCP token)
npx skills add Hungmaix94/proptech-3d-bundle --full-depth --skill mvl-3d-pipeline

# Or install both skills together
npx skills add Hungmaix94/proptech-3d-bundle --full-depth --all
```

Requirements: Python 3 (standard library only for the core generator; Pillow optional for tests; Blender 5.x optional for the relief/AO pass).

## For marketing / Dành cho marketing

Mỗi lần dựng xong, thư mục kết quả có sẵn `viewer-3d.html` cạnh `<slug>-bundle.zip`. Bấm đúp để mở, kéo gói `.zip` vào, xoay mô hình và lưu ảnh có chữ "Hình ảnh minh hoạ". Không cần mạng. Câu lệnh mẫu cho trợ lý AI: [references/marketing-guide.md](references/marketing-guide.md).

Every build puts an offline `viewer-3d.html` next to the zip: open it, drop the zip, orbit and save labelled images. Copyable agent prompt and tested scope: [references/marketing-guide.md](references/marketing-guide.md).

## Bundle architecture / Kiến trúc gói

| File | Role | Budget |
|---|---|---|
| `behavior.json` | Schema `1.1`: `origin_geo`, camera, typology, `buildings[]` (optional polygon `footprint_xz_m`, `axes[].footprint_xz_m` & `floor_keys` for sold-out floor-cut overlays), `zones[]`, `units[]` with `pick_aabb_m`, sun, `amenities` (`focus_camera`, `pick_aabb_m`), `connectivity`, quality tiers, `map_base`. No live data (no price, no status). | JSON Schema in `references/behavior-schema.json` |
| `project.glb` | Plain glTF 2.0 (v2.3.2 local Python + optional Blender 5.x relief/AO, zero third-party AI): real masterplan texture on `DECOR__ground`, per-project `architecture_style` UV atlas, always-visible grounded `DECOR__tower_podiums` (`floor_plan_image` / `floor_plan_by_floor` / `floor_plan_uv` on floor cuts, metric facade UVs, hollow balcony glass, frosted `ghost_glass` podiums), zero-gap shophouse rows (`contiguous_rows`), smooth curved `glass-dome` arch ribs, draw-call batching `<= 42`, and hidden `FLOOR__*` / `UNIT__*` pick nodes. | <= 150,000 triangles, <= 12 MB |
| `context.glb` | Plain glTF 2.0 surroundings: true-polygon OSM buildings + roofs, roads, segmented waterway ribbons, true parks, street-side neighbor infill houses, and `CONTEXT__trees` (zero synthetic fallback slabs). | <= 50,000 triangles, <= 3 MB |

Target engines / Công cụ hiển thị:

- Web: Three.js scene with a MapLibre base map, consuming the files directly.
- Flutter Native: `flutter_scene` on Flutter GPU, same files, no WebView.

Node naming uses `[A-Za-z0-9_-]` separated by `__`: `BLDG__`, `FLOOR__`, `UNIT__`, `ZONE__`, `CONTEXT__`, `DECOR__`.
Live values (price, availability) always come from your API at runtime, never from the bundle.
Cross-platform interaction rules (internal amenity & tower click-to-fly, per-floor hover collar, sold-out floor guard, sold-out unit `0.16` overlay + raycast lock, amenity occlusion, CAD-contour `0.75m`/`0.95m` unit prisms, zero-GC life layer, two-stage progressive loading, and Web/Mobile palette parity) are specified in `references/viewer-interaction-contract.md`.

## CLI

| Command | Purpose |
|---|---|
| `PROPTECH_API_BASE="https://<your-prod-api>/public" python3 scripts/fetch_project_inputs.py <slug> --out <intake_dir>` | Pull and sanitize project inputs via read-only `GET` from your Production API plus true-polygon OpenStreetMap v0.6 buildings, parks, water, waterway ribbons, and road context. |
| `python3 scripts/generate_bundle.py <config_or_intake> --out <out_dir>` | Generate the 3-file bundle, reports and zip (detailed architectural roofs/facades via metric UV atlas, real floorplan floor-cut slabs, grounded tower podiums, smooth glass-dome ribs, draw-call batching, and highway setback). |
| `python3 scripts/blender_build_bundle.py --bundle <out_dir>` | Optional local Blender 5.x relief and vertex-AO pass followed by glTF contract restoration (`extensionsUsed = []`, shared floor meshes preserved). |
| `python3 scripts/generate_bundle.py <config_or_intake> --out <out_dir> --with-preview-media` | Also emit 2D layout and amenity previews for standalone demos. |
| `python3 scripts/lint_io.py input <config_or_intake> --strict` | Lint the input before generation (`INPUT_NON_PROD_SOURCE`, `INPUT_COORD_LOW_PRECISION`, PII, placeholders, floor geometry). |
| `python3 scripts/lint_io.py output <out_dir_or_zip> --input <config_or_intake> --strict [--fix]` | Lint the output, check input-to-output preservation, exact 2D mesh-triangle unit overlap, highway-straddling parcels (`OUTPUT_PARCEL_CROSSES_TRUNK_ROAD`), synthetic context slabs (`OUTPUT_CONTEXT_SYNTHETIC_SLAB`), and low-rise unit camera targets (`OUTPUT_LOWRISE_UNIT_CAMERA_MISSING`). |
| `python3 scripts/lint_io.py --selfcheck` | Run the I/O linter against its own good and bad fixtures. |
| `python3 scripts/package_cms_zip.py <out_dir>` | Re-package the flat `<slug>-bundle.zip`. |
| `python3 scripts/validate_bundle.py <out_dir> --strict --json` | Validate a bundle directory (0 errors, 0 warnings). |
| `python3 scripts/validate_bundle.py --zip <out_dir>/<slug>-bundle.zip --strict` | Validate a packaged zip. |
| `python3 scripts/validate_bundle.py --selfcheck` | Run the validator against its own corrupted-fixture suite. |
| `python3 -m unittest discover -s tests -v` | Run the full test suite. |

## Examples / Ví dụ

`references/example-highrise/` and `references/example-lowrise/` contain complete, validated bundles.

```bash
python3 scripts/validate_bundle.py references/example-highrise --strict
```

## Publish to ClawHub

```bash
clawhub skill publish .
```

The `version` and `license` fields in the `SKILL.md` frontmatter are read by both skills.sh and ClawHub.

## License

MIT, see [LICENSE](LICENSE). Libraries embedded in `viewer-3d.html` keep their own licenses, see [assets/THIRD_PARTY_NOTICES.md](assets/THIRD_PARTY_NOTICES.md).
