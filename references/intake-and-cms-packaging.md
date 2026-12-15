# Data Intake, Unit Normalization & CMS Packaging

## 1. Authoritative Data Sources (Production Read Only, Dev/Staging Write Only)

Collect real inputs exclusively via read-only `GET` requests against the **authoritative Production API** before generating any 3D geometry (never pull intake data from dev/staging/localhost/preview databases, which often hold rounded coordinates or partial inventory, and never invent `origin_geo` from an address or fabricate `unit_code` values). Conversely, upload (`POST`) generated `<slug>-bundle.zip` archives to **dev/staging/local** environments first for visual QA before any production release:

1. **PropTech Remote MCP (OAuth 2.1 PKCE S256)**: export `project.json`, `units.json`, `buildings.json`, `map.json`, `osm.json` into `<mcp_dir>` and pass `--mcp-dir <mcp_dir>`.
2. **Production sales platform public API** (`PROPTECH_API_BASE="https://<your-prod-api>/public"`):
   - `GET /projects/{slug}/`
   - `GET /projects/{slug}/units/?page=N&page_size=500`
   - `GET /projects/{slug}/buildings/` and `GET /buildings/{id}/floor-axis-matrix/`
   - `GET /projects/{slug}/map/`
3. **OSM Map v0.6 & Overpass fallback**: fast bbox query against `api.openstreetmap.org/api/0.6/map.json` (falling back to Overpass `--osm-radius-m 1200`), tagging `highway` classification (`trunk`, `primary`, `secondary`, `residential`) and filtering out context buildings/internal streets inside `parcel_polygon_lnglat`.

`lint_io.py input` enforces `INPUT_NON_PROD_SOURCE` (rejecting dev/staging/localhost/preview intake URLs) and `INPUT_COORD_LOW_PRECISION` (rejecting `origin_geo` rounded to `<= 2` decimal places). `lint_io.py output` enforces `OUTPUT_PARCEL_CROSSES_TRUNK_ROAD` so generated parcels never straddle across OpenStreetMap `motorway`/`trunk`/`primary` highways.

Run:
```bash
PROPTECH_API_BASE="https://<your-prod-api>/public" python3 scripts/fetch_project_inputs.py <slug> --out <intake_dir>
# or from PropTech Remote MCP export:
python3 scripts/fetch_project_inputs.py <slug> --mcp-dir <mcp_dir> --out <intake_dir>
```

Outputs (written atomically via `.tmp` + `os.replace`): `project.json`, `units.json`, `buildings.json`, `osm_context.json`, `intake-manifest.json`.

## 2. Unit Code Normalization & Sensitive Data Scrubbing

- `normalize_unit_code(code)`: strips all whitespace and uppercases (`" hh3a-0501 "` -> `"HH3A-0501"`).
- `canonical_unit_key(code)`: strips non-alphanumeric chars and removes leading zero before 3-digit floor/unit numbers (`([A-Z])0([1-9]\d{2})$` -> `\1\2`), so `HH3A-0501` and `HH3-A501` both normalize to `HH3A501`.
- **Internal ERP `BH*` codes**: when `code` starts with `BH` and `unit_number` is present, `unit_code` resolves to `normalize_unit_code(unit_number)` while keeping `erp_code` for traceability.
- **Incomplete records**: highrise units missing `building`, `floor`, or `axis` (and lowrise units missing `zone`) are dropped and recorded in `intake-manifest.json`.
- **Scrubbing**: PII (`contacts`, `email`, `phone`, `employee_id`, `full_name`) and live commercial keys (`price`, `listed_price`, `unit_price`, `status`, `available_count`, `sold`, `inventory`) are stripped at intake.

## 3. Georeference & Overlay Audit

- Match scale and street azimuth from real lot areas, CAD masterplans (`site_plan.json` in `<intake_dir>`), or automatic OSM frontage alignment (`parcel_polygon_m` + rotated `ZONE__*` / `UNIT__*` strips); verify centroid drift `<= 2.0m`, 2D polygon IoU `>= 0.85`, and zero overlap with adjacent `trunk`/`primary` highways (`OUTPUT_PARCEL_CROSSES_TRUNK_ROAD`).
- `site_plan.json` may carry `buildings_layout` keyed by tower key to override `label`, `center_m`, `footprint_xz_m`, `focus_camera`, `floors[]` (`key/label/base_m/height_m` + alias `unit_floor`) and `axes[]` (`key/label/footprint_xz_m/floor_keys/look_direction_deg/view_anchor` + alias list `unit_axis`); unit `floor`/`axis` values are remapped through those aliases, and `map_base.ground_corners_lnglat` follows `ground_uv_corners_m` when present.
- Extrude `DECOR__ground` cleanly along `parcel_polygon_m` (`< 2%` white pixels in 8px border) and ensure `map_base.ground_corners_lnglat` matches `DECOR__ground` within `0.5m`.

## 4. Generating & Packaging `<slug>-bundle.zip` for your CMS

```bash
python3 scripts/generate_bundle.py <config_or_intake> --out <out_dir>
python3 scripts/package_cms_zip.py <out_dir>
python3 scripts/validate_bundle.py --zip <out_dir>/<slug>-bundle.zip --strict --json
```

`package_cms_zip.py` matches the CMS server-side bundle validator 1:1:
- Default flat root contains only the 3 core files (`behavior.json`, `project.glb`, optional `context.glb`); all 3D textures are embedded inside `project.glb`. Pass `--with-preview-media` only for offline standalone demos needing `layouts/` and `amenities/`.
- Rejects symlinks (`stat.S_IFLNK`), absolute paths, backslashes, null bytes, and `..` traversal.
- Allows only `.json`, `.glb`, `.jpg`, `.jpeg`, `.png`, `.webp`.
- Excludes `.DS_Store` and `__MACOSX/`.
- Enforces `<= 30 MB` compressed and `<= 30 MB` uncompressed.
- Ready to upload to `POST /api/cms/projects/{id}/map3d-bundle/` (`Gói 3D chuẩn (Web & Mobile)` in your CMS).
