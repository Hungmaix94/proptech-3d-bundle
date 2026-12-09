---
name: proptech-3d-bundle
version: 1.0.0
license: MIT
description: Use when creating, normalizing, upgrading, packaging, or validating 3D real-estate bundles (project.glb, context.glb, behavior.json, CMS zip) or 3D amenities, sky, foliage, and WebGL performance tiers for PropTech Web and Flutter native.
---

# PropTech 3D Bundle

Unified pipeline for building, packaging, and validating cross-platform real-estate 3D bundles shared identically by Web (Three.js + MapLibre) and Flutter Native (`flutter_scene 0.24.6` on Flutter GPU, never WebView).

## Standard Output Contract (A1 Core 3-File Bundle)

Default generation into `<out_dir>` embeds all 3D textures inside `project.glb` and packages ONLY the 3 core files into `<slug>-bundle.zip` (2D popup images come from CMS API):
1. `behavior.json` (schema `"1.1"`, `origin_geo`, `assets`, `camera`, `typology`, `buildings[]`/`zones[]`, `units[]` with `pick_aabb_m`, `sun`, `amenities`, `connectivity`, `quality_tiers`, `live_data`, `map_base`, `meta`, zero loose image paths and zero price/status keys).
2. `project.glb` (plain glTF 2.0, `extensionsUsed = []`, `<= 150,000` triangles, `<= 8 MB`, embedded PNG/JPEG `<= 2048px` and `<= 1.5 MB` total):
   - `DECOR__ground` cleanly cropped (`< 2%` white pixels in 8px border).
   - `BLDG__<tower>__SHELL` visible with facade `baseColorTexture` and `NORMAL`.
   - `FLOOR__<tower>__<floor>` hidden (`extras.visible=false`), keeping exterior facade walls, border rim, and UV-mapped floorplan top.
   - `UNIT__<code>` hidden (`extras.visible=false`), `<= 12` triangles: flat polygon (`height <= 0.15m`, up to 14 vertices) flush on `y_top_slab` for highrise, or lot pick shell for lowrise.
3. `context.glb` (plain glTF 2.0, `<= 50,000` triangles, `<= 3 MB`): `CONTEXT__buildings` (excluding parcel interior), `CONTEXT__roads`, `CONTEXT__water`, `CONTEXT__park`.
4. `build-report.json` and `validation-report.json` (`--strict` 0 errors, 0 warnings).
5. `<slug>-bundle.zip` flat archive containing only `behavior.json`, `project.glb`, and `context.glb`, ready for `POST /api/cms/projects/{id}/map3d-bundle/`.

Optional `--with-preview-media`: generates `layouts/` and `amenities/` PNG assets (`<= 2048px`) and includes them in `behavior.json` and `<slug>-bundle.zip` for offline standalone demos without CMS.

## Quick Commands

```bash
python3 scripts/fetch_project_inputs.py <slug> --out <intake_dir>
python3 scripts/generate_bundle.py <config_or_intake> --out <out_dir>
python3 scripts/generate_bundle.py <config_or_intake> --out <out_dir> --with-preview-media
python3 scripts/package_cms_zip.py <out_dir>
python3 scripts/validate_bundle.py <out_dir> --strict --json
python3 scripts/validate_bundle.py --zip <out_dir>/<slug>-bundle.zip --strict
python3 scripts/validate_bundle.py --selfcheck
python3 -m unittest discover -s tests -v
```

## Core Rules

- Node names use `[A-Za-z0-9_-]` separated by `__`: `BLDG__`, `BLDG__*__SHELL`, `FLOOR__*__*`, `UNIT__*`, `ZONE__*`, `ZONE__*__MASS`, `CONTEXT__*`, `DECOR__*`.
- Overview draw calls `<= 50` (hidden `FLOOR__` and `UNIT__` excluded; never hide `DECOR__` or `CONTEXT__` via `extras.visible=false`).
- Keep the shared UI viewer generic and slug-free; keep project coordinates and palettes in manifests.

## References

- [glTF & Tier Conventions](references/glb-conventions.md)
- [Behavior Schema 1.1](references/behavior-schema.json)
- [Amenities, Sky & Foliage Recipes](references/amenity-and-foliage-recipes.md)
- [Data Intake & CMS Packaging](references/intake-and-cms-packaging.md)
- [Validation & Visual Checklist](references/validation-checklist.md)
- Examples: [Highrise](references/example-highrise/behavior.json) and [Lowrise](references/example-lowrise/behavior.json)
