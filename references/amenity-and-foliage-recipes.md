# Amenity, Sky Dome, Celestial & Botanical Foliage Recipes

All builders live generically in the shared UI viewer (zero project slugs) or are baked statically into `DECOR__amenities` / `DECOR__trees` in `project.glb` (`<= 50` total overview draw calls). Project-specific coordinates (`u, v` or `worldPos`), dimensions, and source citations belong in `<slug>.json` manifests.

## 1. Three-Layer Amenity Rule & Six Archetypes

Never render an amenity as a single flat grey/green box. Every amenity uses **3 visual layers**:
1. **Ground pad / apron** (`y = 0.04..0.12m`, polygonOffset or stepped plinth to avoid z-fighting).
2. **Primary architectural/functional mass** (stepped wings, water basin, court markings, play structures).
3. **Human-scale details & night emissives** (nets, loungers + parasols, shade sails, floodlight masts, bollard lamps).

### Six Canonical Archetypes
- **`school-campus`**: U/L-shaped 3-4 story wings (`10.5-14m`) framing a central courtyard, exterior corridor bands, drop-off canopy, flagpole, perimeter low fence, and warm evening window glow.
- **`sport-courts` (Tennis / Pickleball / Basketball)**:
  - Tennis: `23.77m x 10.97m` lines in `34-36m x 17-18m` apron.
  - Pickleball: `13.41m x 6.10m` with `2.13m` non-volley kitchen in `18m x 9.5m` apron.
  - Basketball: `28m x 15m` with key and 3-point arcs.
  - Use a single `512x1024` `CanvasTexture` (`SRGBColorSpace`, `anisotropy = 8`, guarded with `typeof document !== 'undefined'` for headless Vitest) + center net + `4-6` floodlight masts (`9-11m`).
- **`kids-playground`**: Multi-zone EPDM rubber pad (`#F2B857`, `#5CA9E6`, `#E97B59`), dual-tower playhouse (`3.8m`) with slide, A-frame swing set, and `2-3` triangular tensile shade sails on angled poles.
- **`park-plaza`**: Stone promenade (`#DFD8CA`), multi-tone turf islands, floral planter rings, sculptural shade pavilions, benches, central water feature, and `12-16` sparse human figures max.
- **`resort-pool`**: Travertine coping rim (`#EDE7DB`), turquoise mosaic basin (`#1488A8`), animated water sheet, teak sun deck with loungers + parasols (`InstancedMesh`), and glazed Clubhouse pavilion.
- **`living-traffic`**: Sedans, SUVs, MPVs, and shuttles in curated real paint palettes batched in `InstancedMesh` layers along `CatmullRomCurve3` street polylines, with night headlight/taillight emissives (`solarHour >= 17.2` or `night`). Life layer rule: `castShadow = false`, preallocated buffers, zero per-frame allocation (see contract section 7).

## 2. Atmospheric Sky, Clouds, Moon & Starfield (`<= 4` Draw Calls)

Never use a flat static `scene.background` or leave daytime green fog visible in `night` mode.
1. **Atmospheric Sky Dome (`1` BackSide Sphere, `depthWrite: false`, `renderOrder: 50`)**:
   - **Day (`08:00-15:00`)**: Zenith `#3A7BD5`, mid `#7EB6EE`, horizon `#DCEBFA`.
   - **Golden Sunset (`15:30-18:00`)**: Zenith `#2A4878`, mid `#C87D65`, horizon `#F6A868`.
   - **Night (`18:30-05:30`)**: Zenith `#050A18`, mid `#0B1730`, horizon `#162644`.
   - Sync `scene.fog.color` and `renderer.setClearColor` with `horizonColor` on every mode/hour update.
2. **Drifting 3D Clouds (`1` `InstancedMesh`)**: `28-44` soft multi-puff clusters at `y = 360..620m`, radius `1200..7800m`, tinted by time of day (disabled motion when `prefers-reduced-motion`).
3. **Sun, Luminous Moon & Twinkling Starfield (`2` Draw Calls)**:
   - Day/sunset solar disc + Mie glow halo along `solarHour` arc.
   - Night moon billboard (`#FAF6E8` disc + `#88AEE8` glow, `elevation ~30-42 deg`) + `1,200-1,800` stars in a single `THREE.Points` (`elevation > 8 deg`, hidden when `uNightOpacity < 0.02`).

## 3. Multi-Species Botanical Foliage (`InstancedMesh` + GPU Wind)

Ban single-sphere lollipop trees. Plant city/site trees strictly inside mapped parks and courtyards (never lining empty farmland). Bake `80-180` triangle multi-puff or radiating-frond prototypes per species into `1` `InstancedMesh` draw call each:
- `shade-broadleaf`: tapered trunk + 4-5 asymmetric icosahedron leaf puffs with vertical AO gradient.
- `coastal-palm`: curved segmented trunk + 7-9 arching frond blades.
- `flowering-tree`: spreading crown (`#E99BB8` pink, `#E8B948` gold, `#B38ED6` lilac).
- `mountain-conifer`: tiered irregular cones.
- `ornamental-hedge`: beveled box hedges and shrub clusters.
- Vary scale (`0.82-1.24x`), Y rotation, and `setColorAt` with deterministic PRNG; apply lightweight `onBeforeCompile` vertex wind sway; dispose every geometry, material, and `CanvasTexture` on unmount. Foliage sets `castShadow = false` and reuses preallocated scratch objects in the wind and color updates (zero per-frame allocation).
