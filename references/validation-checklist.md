# Validation & Cross-Platform Visual Checklist

Run all checks with Python 3.10+ stdlib (zero external packages):

```bash
python3 scripts/validate_bundle.py <bundle_dir> --strict --json
python3 scripts/validate_bundle.py --zip <bundle_dir>/<slug>-bundle.zip --strict --json
python3 scripts/validate_bundle.py --selfcheck
python3 -m unittest discover -s tests -v
```

## 1. Automated Error & Warning Codes

| Group | Codes | Meaning |
|---|---|---|
| EC-1 GLB Binary | `GLB_MAGIC`, `GLB_VERSION`, `GLB_LENGTH`, `GLB_CHUNK_ORDER`, `GLB_CHUNK_OVERRUN`, `GLB_JSON_CHUNK`, `GLB_JSON_PARSE`, `GLB_ASSET_VERSION` | Corrupt or non-2.0 GLB structure |
| EC-2 Budgets | `BUDGET_TRIANGLES`, `BUDGET_BYTES`, `BUDGET_TOTAL_TRIANGLES`, `BUDGET_DRAW_CALLS`, `BUDGET_IMAGE_DIM`, `BUDGET_IMAGE_BYTES` | Exceeds `150k/50k/200k` tris, `12 MB/3MB`, `50` draw calls, `2048px`, or `1.5MB` images |
| EC-3 / EC-4 Links & Dupes | `UNIT_NODE_MISSING`, `UNIT_NODE_ORPHAN`, `UNIT_CODE_DUPLICATE`, `UNIT_NODE_REF_DUPLICATE`, `NODE_NAME_DUPLICATE`, `NODE_NAME_CHARSET` | Broken `units[]` <-> `UNIT__` links or invalid `[A-Za-z0-9_-]` node names |
| EC-5 / OQ Forbidden Keys | `FORBIDDEN_LIVE_KEY`, `FORBIDDEN_SLICE_KEY`, `FORBIDDEN_ROUTE_KEY` | Live price/status, `slice_y_m`, or baked `polyline`/`travel_minutes` found in JSON |
| EC-6 Extensions & Embedded | `GLB_EXTENSION_REQUIRED`, `GLB_EXTENSION_USED`, `GLB_MATERIAL_EXTENSION`, `GLB_IMAGE_MIME`, `GLB_IMAGE_EXTERNAL`, `GLB_BUFFER_EXTERNAL`, `GLB_NORMAL_WITHOUT_TANGENT` | Requires `extensionsUsed=[]`, PNG/JPEG only, embedded buffers/images |
| EC-7 Schema & Assets | `SCHEMA_VERSION_FORMAT`, `SCHEMA_VERSION_UNSUPPORTED`, `SCHEMA_INVALID`, `ASSET_PATH_ABSOLUTE`, `ASSET_FILE_MISSING`, `ASSET_SHA256_MISMATCH`, `ASSET_BYTES_MISMATCH` | Schema 1.x conformance, relative paths, SHA-256 & byte integrity |
| F-01 / F-02 Pick & Visibility | `NODE_HIDDEN_UNSUPPORTED`, `UNIT_NODE_VISIBLE`, `UNIT_NODE_NO_MESH`, `UNIT_NODE_TRIANGLES`, `UNIT_PICK_AABB_MISSING`, `UNIT_PICK_AABB_INVALID`, `UNIT_PICK_AABB_MISMATCH` | Only `FLOOR__`/`UNIT__` hidden; `UNIT__ <= 12` tris matching `pick_aabb_m` within `0.05m` |
| Floor-Cut & Parallax | `FLOOR_NODE_NAME`, `FLOOR_NODE_ORPHAN`, `FLOOR_NODE_PARENT`, `FLOOR_NODE_VISIBLE`, `FLOOR_BASE_MISMATCH`, `FLOOR_NO_EXTERIOR_FACADE`, `UNIT_FLOOR_PARALLAX_BOX` | `FLOOR__` must keep exterior facade + slab; highrise `UNIT__` must be flat (`<= 0.15m`, error if `> 0.60m`) |
| Building & Context | `BLDG_NODE_MISSING`, `BLDG_SHELL_MISSING`, `BLDG_SHELL_HIDDEN`, `BLDG_SHELL_NO_FACADE`, `ZONE_NODE_MISSING`, `CONTEXT_NODE_PREFIX`, `CONTEXT_NODE_FORBIDDEN_PREFIX` | `BLDG__*__SHELL` requires facade texture in production; `context.glb` only `CONTEXT__*` |
| Axes & Amenities | `REF_AXIS_FLOOR_MISSING`, `AMENITY_PICK_AABB_INVALID` | `axes[].floor_keys` must exist in `building.floors[]`; `amenities.items[].pick_aabb_m` must have `min < max` |
| Map Base & Ground | `MAP_BASE_ORIGIN_OUTSIDE_PARCEL`, `MAP_BASE_CAMERA_TOO_FAR`, `MAP_BASE_GROUND_NODE_MISSING`, `MAP_BASE_GROUND_CORNERS_MISMATCH`, `GROUND_IMAGE_BORDER_TEXT` | Parcel contains `origin_geo`, camera `<= 2km`, ground corners `<= 0.5m`, border white `<= 2%` |
| CMS ZIP Security | `ZIP_MISSING`, `ZIP_EMPTY`, `ZIP_BAD_ARCHIVE`, `ZIP_TOO_LARGE`, `ZIP_SYMLINK`, `ZIP_UNSAFE_PATH`, `ZIP_INVALID_EXTENSION`, `ZIP_MISSING_FILES` | 1:1 parity with the CMS server-side bundle validator |

Warnings (fail under `--strict`): `GROUND_IMAGE_UNCHECKED`, `ASSET_FILE_MISSING_SOFT`, `CONTEXT_FILE_UNDECLARED`, `NODE_UNNAMED`, `LOCALHOST_STRING`, `FLOOR_BASE_MISMATCH`, thin `FLOOR_NO_EXTERIOR_FACADE`, `0.15-0.60m` `UNIT_FLOOR_PARALLAX_BOX`.

## 1b. I/O Lint Codes (`scripts/lint_io.py`)

Every finding carries `agent_fix_hint`; missing required data also carries `ask_user_prompt` (ask the user, never invent values). Warnings fail under `--strict`.

| Group | Codes | Meaning |
|---|---|---|
| Input | `INPUT_JSON_PARSE`, `INPUT_SLUG_INVALID`, `INPUT_MISSING_REQUIRED` | Unreadable JSON, bad slug, required field absent |
| Input geometry | `INPUT_COORD_INVALID`, `INPUT_COORD_SWAPPED`, `INPUT_COORD_ZERO_ISLAND`, `INPUT_POLYGON_INVALID`, `INPUT_FLOOR_GEOMETRY_INVALID` | Bad lng/lat, swapped axes, 0,0 point, invalid parcel polygon, bad floor base/height |
| Input data hygiene | `INPUT_DUPLICATE_UNIT_CODE`, `INPUT_PII_OR_LIVE_LEAK`, `INPUT_PLACEHOLDER_HALLUCINATION` | Duplicate unit, personal/price/status data, placeholder values |
| Output | `OUTPUT_CONTRACT_MISSING_FILE`, `OUTPUT_UNIT_OVERLAP_2D`, `OUTPUT_LABEL_ANCHOR_COLLISION`, `OUTPUT_AXIS_FOOTPRINT_MISSING` | Missing contract file, overlapping `UNIT__` plates, colliding label anchors, or highrise axis missing `footprint_xz_m` for sold-out overlay |
| Input to output | `IO_SLUG_MISMATCH`, `IO_ORIGIN_DRIFT`, `IO_BUILDING_MISSING`, `IO_BUILDING_HALLUCINATED`, `IO_UNIT_DROPPED`, `IO_UNIT_HALLUCINATED`, `IO_AMENITY_DROPPED`, `IO_FLOOR_COUNT_MISMATCH` | Output dropped, invented or altered what the input declared |

## 2. Visual Verification Checklist (macOS Metal / Linux iGPU)

1. Open in real browser (a GPU-enabled browser or Playwright Chromium) at `1600x900` and mobile `390x844`.
2. Verify 3 lighting modes (`Ban ngày`, `Chiều vàng`, `Lên đèn`): sky gradient matches horizon fog, zero daytime green fog in night mode, clouds/moon/stars visible, night emissives glow.
3. Highrise 3-step flow: tower label/body click -> focus camera -> hover floor (sold-out floors show grey-amber warning, block click, hide from floor picker) -> cut floor (`BLDG__*__SHELL` hides, `FLOOR__1..N` keep exterior facade + outline rim + floorplan top, flat `UNIT__` plate aligns 0-parallax with CAD walls, sold-out axes show `0.16` grey overlay and lock raycast on click) -> unit card -> view from unit -> return.
4. Amenities & Lowrise flow: amenity pill or 3D `pick_aabb_m` click -> fly to `focus_camera` + detail card; lowrise zone focus -> lot click -> grid highlight + unit card.
5. Controls & live data: compass North (`-Z`), 3D/2D (`pitch 0`), auto-rotate, collapse pin, toggle `CONTEXT__buildings`, live API `/map/` colors (unmatched units grey `Chưa mở bán`), `quality=low` skips `context.glb` and shadows, 0 console/page errors, 0 idle frames.

## 3. Per-Action Test Checklist (Web and Flutter)

Every user action below MUST have its own automated test (unit or scene-level) on each platform before a viewer release. A new action added to the viewer adds a row here in the same change. Tests assert observable state (selection, camera target, visibility, notification), not implementation calls.

| Action | Expected result | Must also assert |
|---|---|---|
| Open project | Interactive after `project.glb`; 0 console errors | `context.glb` not required for first interaction |
| Progressive load | `context.glb` attaches after the first interactive frame; skipped under `quality=low` | Stage 2 failure keeps the viewer usable; late result ignored after unmount |
| Tower click (pill or `BLDG__*__SHELL`) | Tower selected, camera flies to `focus_camera` | Click on empty sky selects nothing |
| Floor hover | Collar on the hovered floor with tooltip | Sold-out floor shows muted collar and sold-out badge |
| Sold-out floor click | Notification shown, no floor-cut | Floor absent from the floor picker |
| Floor-cut | `BLDG__*__SHELL` hidden, `FLOOR__1..N` visible, flat `UNIT__` plates shown | Cut floor surface absorbs the pointer hit |
| Unit hover | Translucent prism `1.2-1.5m` with outline on an open unit | Sold-out unit raises no prism; prism removed on pointer leave |
| Unit click | Unit card opens, selected state applied | Prism and selection cleared on return |
| Sold-out unit click | Sold-out notification, no card, raycast locked | No jump to a tower behind the slab |
| Amenity pill click | Camera flies to `focus_camera`, detail card opens | Direct 3D click inside `pick_aabb_m` behaves identically |
| Amenity occlusion | Pill and pick target hidden while a `BLDG__*__SHELL` blocks the camera segment | Reappear when clear; no click passes through a hidden amenity |
| Lighting mode switch | Sky, fog, and clear color follow the mode | Life layer keeps `castShadow = false` |
| Compass, 2D/3D, auto-rotate | North on `-Z`, pitch `0` in 2D, rotation toggles | 0 idle frames when nothing moves |
| Unmount | All geometries, materials, textures, listeners released | In-flight loads aborted; 0 leaked instanced buffers |
