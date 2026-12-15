# glTF 2.0, Coordinate & Performance Tier Conventions

Target: one bundle (`project.glb` + `context.glb` + `behavior.json`) rendered identically on Web (`Three.js` / `MapLibre`) and Mobile (`flutter_scene 0.24.6` on Flutter GPU). Mobile uses native 3D only and falls back to native 2D floorplan/map, never WebView.

## 1. Coordinate System & North

- **Unit**: metres.
- **Axes**: `+X = East`, `+Y = Up`, `+Z = South` (`-Z = North`).
- **Origin `(0, 0, 0)`**: `origin_geo { lat, lng }` at ground `y = 0`.
- **Flat projection around origin**:
  - `x = (lng - lng0) * 111320 * cos(lat0)`
  - `z = -(lat - lat0) * 110574`
- **Pitch / Bearing**: `pitch_deg` = `0` top-down to `<= 85`; `bearing_deg` = `0` facing North (`-Z`), clockwise.

## 2. Two-Layer Split & Node Naming

Node names MUST match `^[A-Za-z0-9_-]+$` (`__` separator; `GLTFLoader` strips `:` in `Object3D.name` while keeping the raw name in `object.userData.name`):

| Prefix | Example | Role | Default Visible | Draw Calls |
|---|---|---|---|---|
| `BLDG__<tower>` | `BLDG__HH3A` | Tower group node (no mesh) | - | 0 |
| `BLDG__<tower>__SHELL` | `BLDG__HH3A__SHELL` | Merged tower exterior shell with facade `baseColorTexture` + `NORMAL` | Yes | 1 |
| `FLOOR__<tower>__<floor>` | `FLOOR__HH3A__F05` | Floor-cut node: exterior facade wall + perimeter rim + UV floorplan top (`extras.visible=false`) | No | 0 at overview |
| `UNIT__<code>` | `UNIT__HH3A-0501` | Pick shell `<= 12` tris (`extras.visible=false`) | No | 0 at overview |
| `ZONE__<zone>` | `ZONE__LK1` | Lowrise zone group | - | 0 |
| `ZONE__<zone>__MASS` | `ZONE__LK1__MASS` | Merged lowrise houses + roofs | Yes | 1 |
| `CONTEXT__<layer>` | `CONTEXT__buildings`, `CONTEXT__roads`, `CONTEXT__trees`, optional `CONTEXT__water`, `CONTEXT__park`, `CONTEXT__rails` | Real OSM polygon/ribbon context layers in `context.glb` (no synthetic fallback slabs) | Yes | 1-2 each |
| `DECOR__<name>` | `DECOR__ground`, `DECOR__amenities`, `DECOR__trees` | Static site ground, amenities, merged foliage | Yes | merged |

### Highrise Floor-Cut & Zero-Parallax Rule
- `FLOOR__<tower>__<floor>` MUST include its exterior facade walls (`base_m .. base_m + height_m`), perimeter cornice rim, and UV-mapped floorplan slab (`y_top_slab`), so cutting a floor preserves the building silhouette.
- `UNIT__<code>` for highrise units MUST be a flat polygonal plate (`height <= 0.15m`, `<= 12` triangles = up to 14 vertices via ear-clipping) sitting flush on `y_top_slab` aligned to CAD walls. Boxes thicker than `0.6m` trigger `UNIT_FLOOR_PARALLAX_BOX` because oblique cameras shift tall boxes off the floorplan lines.
- `units[].pick_aabb_m` MUST match the GLB `world_aabb` within `0.05m` (`UNIT_PICK_AABB_MISMATCH`).
- `buildings[].floors[].base_m` MUST match the bottom of `FLOOR__` within `0.1m` (`FLOOR_BASE_MISMATCH`).

### Map3DNative (v1) to v2 Mapping

| Legacy v1 (`Map3DNative`) | Unified v2 |
|---|---|
| `<slug>.scene.glb` | `project.glb` + `context.glb` |
| `<slug>.native.json` | `behavior.json` (`schema_version: "1.1"`) |
| `tower:<CODE>` | `BLDG__<CODE>` + `BLDG__<CODE>__SHELL` + `FLOOR__*` |
| `lot:<CODE>` | `UNIT__<CODE>` + `units[].unit_code` |
| `ctx:*` | `CONTEXT__*` inside `context.glb` |

### Highrise Facade Detail Keys (v2.3.1)
- `highrise_facade` (global, merged with `buildings_layout.<key>.facade`): `ribbon_every_floors`, `balcony_glass`, `piers`, `crown_floors`, `mast_m`, `bay_w_m`, `tile_bays`/`tile_floors` (facade texture tile = `tile_bays × bay_w_m` m wide, `tile_floors × floor_h` m tall, aligned to the first floor base so window rows sit above the balcony rail), `ribbon_rgb`, `ledge_rgb`. Node `BLDG__<key>__SHELL` = facade (textured) + ribbon/ledge/rail posts (plain) + balcony glass (`BLEND`); `DECOR__rooftop_<key>` is a child of `BLDG__<key>` with extras `layer=tower_rooftop`.
- `podium_blocks_m[]` `{key,label,center_m,size_m:[w,d,h],yaw_deg}` → `DECOR__podium_base` (extras `layer=podium`). `decor_buildings_m[]` `[cx,0,cz,len,h,depth,yaw]` → `DECOR__site_mass` (extras `layer=site_mass`, never merged into `DECOR__batched`).
- Winding rule: every side face of `polygon_prism_to_mesh_data`/boxes winds CCW toward its stored normal (front face outward). `tests/test_mesh_winding.py` locks it; a reversed facade is back-face culled and the tower renders dark and unlit at night.

## 3. Budgets & Performance Quality Tiers

| Metric | `project.glb` | `context.glb` | Combined Limit |
|---|---|---|---|
| Triangles (including hidden nodes) | `<= 150,000` | `<= 50,000` | `<= 200,000` |
| Binary size | `<= 12 MB` | `<= 3 MB` | CMS zip `<= 30 MB` |
| `project.glb` 12 MB split (v2.3) | `8,5` MiB geometry + `1,5` MiB images + `0,6` MiB JSON/accessors + `1,4` MiB reserve | - | a material with `normalTexture` needs `TANGENT` on its primitive (`GLB_NORMAL_WITHOUT_TANGENT`) |
| Vertex AO `COLOR_0` (u8 VEC4, alpha 255) | on `BLDG__*`, `DECOR__*`, `ZONE__*__MASS`; never on `UNIT__`/`FLOOR__` | - | no `TEXCOORD_1`, no baked AO image |
| PBR maps | `metallicRoughnessTexture` + `normalTexture` (+`TANGENT` f32 VEC4) + `emissiveTexture` on shells; opaque maps JPEG 4:4:4 q >= 90, PNG only with alpha; shell texel density `>= 64 px/m` | OPAQUE materials (no all-BLEND) | `DECOR__trees` alphaMode `MASK` |
| Visible draw calls at overview | - | - | `<= 50` |
| Embedded textures (PNG/JPEG only) | `<= 2048px`, `<= 1.5 MB` | `<= 2048px`, `<= 1.5 MB` | `extensionsUsed = []` |
| `UNIT__` pick shell | `<= 12` tris | - | - |

### Runtime WebGL Quality Tiers & Degrade Ladder
- **GPU detection**: `high` only for discrete GPUs (`NVIDIA`, `Radeon RX/Pro`, `Arc`, `Apple M Pro/Max/Ultra`) on non-touch devices; integrated/mobile/unknown defaults to `medium`; software (`SwiftShader`, `llvmpipe`) defaults to `low`.
- **Pixel & pass budgets**:
  - `high`: DPR `<= 2.0` (max `6M` px), MSAA 4x, shadow map `4096`, full bloom, contact-shadow decals.
  - `medium`: DPR `<= 1.5` (max `2.4M` px), FXAA (no MSAA), shadow map `2048`, half-res bloom. Target `<= 25 ms/frame` (40 fps) on Intel UHD 770.
  - `low`: DPR `1.0` (max `1.3M` px), no shadows, `context.glb` skipped, bloom off, fallback to 2D if WebGL unavailable.
- **Static shadow map**: redraw directional shadow map only when solar hour/casters change (`autoUpdate = false` on medium/low), and keep `castShadow = false` on moving vehicles/people.
- **Render on demand**: 0 idle frames/sec; draw sky dome (`renderOrder: 50`, `depthWrite: false`) after opaque geometry so depth-culling skips covered pixels.
