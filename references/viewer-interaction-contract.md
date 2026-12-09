# Cross-Platform Viewer Interaction & Visual Parity Contract

Shared runtime contract for Web (Three.js + MapLibre) and Flutter Native (`flutter_scene 0.24.6` on Flutter GPU, never WebView) consuming a `proptech-3d-bundle` (`behavior.json` + `project.glb` + `context.glb`).

## 1. Internal Amenities & External Connectivity

### Internal Amenities (`amenities.items[]` + `DECOR__amenities`)
- **Geometry**: Build every on-site amenity with 3 layers (ground pad `y = 0.04..0.12m`, main functional mass, human-scale details + night emissives) merged into `DECOR__amenities` to keep overview draw calls `<= 50`.
- **Direct 3D & Label Click**: Each item in `amenities.items[]` declares `position_m` (for the floating pill label), `pick_aabb_m` (`[min, max]` world AABB for direct 3D clicks on the pool, court, or dome), and `focus_camera` (an unobstructed oblique close-up pose).
- **Camera Fly**: Clicking either the floating amenity label or a 3D point inside `pick_aabb_m` smoothly flies the camera (`easeTo`) to `item.focus_camera` (or a default oblique offset around `position_m`) and opens the amenity detail card.

### External Connectivity (`connectivity`)
- Render concentric distance rings from `connectivity.rings_km` (e.g. `1, 3, 5, 10 km`) around `origin_geo`.
- Group off-site POIs into `transport`, `shopping`, `education`, `health`, `landmark` with real `lat/lng`.
- Fetch travel routes (`polyline`) and durations at runtime from the directions API; never bake routes into `behavior.json`.

## 2. Building Click, Per-Floor Hover & Sold-Out Floor Guard

### Tower Click-to-Fly & Silhouette Outline
- Clicking a tower floating pill or directly clicking `BLDG__<tower>__SHELL` selects that tower and flies the camera to `building.focus_camera`.
- Keep crisp exterior perimeter cornice/outline rim bands on `BLDG__*__SHELL` and every `FLOOR__*` so curved, L-shaped, T-shaped, and rectangular towers never lose their outer edge against the sky or adjacent towers.

### Per-Floor Hover Collar (`BLDG__*__SHELL` -> `FLOOR__*`)
- Raycasting `BLDG__<tower>__SHELL` maps hit world elevation `Y` to `building.floors[]` where `base_m <= y <= base_m + height_m` (enforced within `0.1m` by `FLOOR_BASE_MISMATCH`).
- Render a translucent hover collar using the exact geometry of `FLOOR__<tower>__<floor>` scaled outward (`~1.075x` in XZ) so the highlight hugs rectangular, L-shaped, and curved petal towers cleanly.
- Show a floating floor tooltip (`Tower - Floor - N available units`).

### Sold-Out Floor Guard (`availableCount == 0`)
- **Hover**: Switch the floor hover collar from active warm highlight (`#F59E0B` fill / `#E11D48` emissive, `opacity 0.58`) to muted sold-out tone (`#9CA3AF` fill / `#B45309` emissive, `opacity 0.42`) and display a `"Hết hàng"` / `"Sold out"` badge.
- **Click**: Clicking a sold-out floor on the tower MUST NOT trigger floor-cut; show a non-blocking notification toast explaining that the floor has no available units.
- **Floor Picker List**: Hide sold-out floors from the floor selector list by default so buyers only browse floors with open inventory.

## 3. Floor-Cut Mode, Sold-Out Unit Overlay & Raycast Lock

### Entering Floor-Cut (`FLOOR__<tower>__<floor>`)
- Hide `BLDG__<tower>__SHELL`, reveal `FLOOR__1..N` (keeping exterior facade walls and perimeter rim on all visible floors, and displaying the opaque UV-mapped CAD floorplan on top of `FLOOR__N`).
- Reveal open `UNIT__*` flat plates (`height <= 0.15m`, `<= 12` triangles) flush on `y_top_slab` aligned 1:1 with the CAD walls.

### Sold-Out / Unlisted Unit Overlay (`axes[].footprint_xz_m` + `axes[].floor_keys`)
- For every axis on the cut floor whose unit is sold-out or absent from the live open-inventory response (filtered by `axes[].floor_keys` when present), synthesize a flat polygonal plate on `y_top_slab` from `axes[].footprint_xz_m` (or restyle its existing `UNIT__` mesh).
- **Default state**: muted slate grey `#64748B` at `opacity 0.16` (`depthWrite: false`, `polygonOffset`) so the underlying CAD room plan stays legible.
- **Hover state**: darken to `#475569` at `opacity 0.36` with `+0.02m` lift and show tooltip `"<Unit> - Đã hết hàng"`.
- **Click + Raycast Lock**: Clicking a sold-out unit or empty corridor on the cut floor MUST show the sold-out notification and **absorb the pointer hit on the cut floor surface** (`cut_floor_surface`), preventing the raycast from passing through and jumping to another tower behind the floor slab.

## 4. Web & Mobile Visual Parity (`Three.js` <-> `flutter_scene 0.24.6`)

Both Web and Flutter Native load the exact same `project.glb`, `context.glb`, and `behavior.json` and MUST match in palette and lighting:

| Element | Hex / Value | Opacity / Lift |
|---|---|---|
| Open / Available 3D Unit | `#2FB36B` (emerald green) | `0.22` default, `0.62` + `0.03m` hover |
| Selected 3D Unit | `#F59E0B` (amber/orange) | `0.72` emissive + `0.05m` lift |
| Sold-out / Unlisted 3D Unit | `#64748B` (hover `#475569`) | `0.16` default, `0.36` + `0.02m` hover |
| Unmatched / Not Released | `#9AA0A6` | `0.22` |
| `CONTEXT__buildings` Ghosting | `#DCE3EB` | `0.42` (`depthWrite: false`) |
| Environment / Sun Balance | Warm sun `#FFF8ED` + sky equirectangular reflection | `environmentIntensity ~0.62` (avoid harsh white studio washout) |

## 5. Amenity Occlusion (Hidden Behind Buildings)

- **Rule**: An amenity floating pill, label, and 3D pick target (`pick_aabb_m`) MUST be hidden entirely, never dimmed, while any `BLDG__*__SHELL` stands between the camera and the amenity anchor (`position_m`).
- **Test**: Cast one segment from the camera to `position_m` and compare the nearest `BLDG__*__SHELL` hit distance with the anchor distance. Web uses the scene raycaster; Flutter Native uses a CPU ray vs shell AABB test, so no GPU readback is needed.
- **Cadence**: Re-evaluate only when the camera pose or the amenity list changes (and throttle during orbit), never on idle frames.
- **Restore**: The pill and pick target reappear the moment the segment is clear; a hidden amenity MUST NOT swallow pointer events or the click-to-fly path.
- **Parity**: Web and Flutter apply the same rule to the same `behavior.json`, with no per-platform exceptions.

## 6. Unit Hover & Selected Prism (CAD-Contour Translucent Block)

- **Shape**: Hovering or selecting an open unit in floor-cut mode extrudes a translucent 3D prism directly from `axes[].footprint_xz_m` (ear-clipped so concave L-shaped and curved apartment balconies match the CAD walls 1:1; only falls back to `unit.pick_aabb_m` when `footprint_xz_m` is absent), with crisp top, bottom, and vertical corner wireframe ribs on `slabTopY + 0.02m`.
- **Height & Simultaneous Display**: `0.75m` for hovered open units (`#2FB36B`, `opacity 0.28`, `#6EE7B7` wireframe) and `0.95m` for the selected unit (`#F59E0B`, `opacity 0.34`, `#FDE047` wireframe). Both selected (`0.95m`) and hovered (`0.75m`) prisms render simultaneously on adjacent units while dimming the underlying flat `UNIT__` plate to `opacity 0.04` so CAD room drawings stay crystal-clear underneath.
- **Runtime only**: The prism is generated at runtime. Never bake it into `project.glb`; `UNIT__` stays flat (`<= 0.15m`, `<= 12` triangles) and remains the only pick source.
- **Cost**: Reusable meshes and line segments rebuilt only when the hovered or selected unit changes, `castShadow = false`, disposed on unmount.
- **Guard**: Sold-out or unlisted units never raise a prism; they keep the muted overlay from section 3.

## 7. Life Layer (Traffic, Clouds, Foliage, Figures)

- **No shadows**: Every life-layer object (`living-traffic`, drifting clouds, foliage, park figures) sets `castShadow = false` and `receiveShadow = false`; only towers and amenity masses may cast.
- **Instancing**: Batch each species or vehicle class into one `InstancedMesh`; update through `instanceMatrix` and `needsUpdate`, never by adding or removing meshes per frame.
- **Zero allocation per frame**: Preallocate scratch vectors, matrices, colors, and typed arrays once; the frame loop performs zero allocations (no `new`, no array or closure creation) so the garbage collector never runs mid-animation.
- **Throttle**: Advance life animation at a fixed low rate, pause on `prefers-reduced-motion`, a hidden tab, or `quality=low`, and keep 0 idle frames.
- **Teardown**: dispose every geometry, material, texture, and instanced buffer on unmount.

## 8. Progressive Loading (Two Stages + Cache)

- **Stage 1**: Fetch `behavior.json` and `project.glb` first and make the viewer interactive (first interactive frame: camera, towers, labels, picks) without waiting for `context.glb`.
- **Stage 2**: Load `context.glb` after the first interactive frame (idle time); skip it under `quality=low`. A stage 2 failure is non-fatal: log it, keep the viewer usable, and allow retry.
- **Cache**: Cache the parsed `behavior.json` per project and bundle version (HTTP validators plus an in-memory or on-disk cache on Flutter) so reopening a project skips the network when the version is unchanged.
- **Cancellation**: Abort in-flight loads when the user leaves the project or switches projects; a late stage 2 result MUST NOT attach to a disposed scene.
- **Parity**: Flutter Native follows the same order, with `context.glb` attached after the first frame.
