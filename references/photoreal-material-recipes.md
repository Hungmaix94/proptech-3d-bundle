# Photoreal Material Recipes (v2.2)

`scripts/material_recipes.py` derives every PBR map procedurally from the base-colour atlas, so one palette (`architecture_style`) drives base colour, roughness, metalness, normal relief and night emissive together. No external textures, no UV2, no baked AO images.

## 1. Surface recipes (`RECIPES`)

| Recipe | Roughness (G) | Metallic (B) | Height bias | Emissive | Typical atlas region |
|---|---|---|---|---|---|
| `glass` | 0.12 | 0.06 | -0.30 (recessed) | warm `255/214/150`, per-window on/off hash | `UV_DARK_GLASS`, tower windows |
| `stone_wall` | 0.78 | 0.00 | 0.00 | - | `UV_SHOP_WALL` |
| `plaster_wall` | 0.72 | 0.00 | 0.00 | - | `UV_TOWN_WALL`, light tower walls |
| `trim` | 0.60 | 0.00 | +0.12 | - | `UV_STONE_TRIM`, belts, mullions |
| `frame_metal` | 0.42 | 0.70 | +0.06 | - | dark window frames |
| `slate_roof` | 0.66 | 0.00 | +0.04 | - | `UV_SLATE_ROOF` |
| `terracotta_roof` | 0.80 | 0.00 | +0.05 | - | `UV_TERRA_ROOF` |
| `wrought_iron` | 0.38 | 0.85 | +0.08 | - | `UV_WROUGHT_IRON` balustrades |
| `teak_wood` | 0.58 | 0.00 | +0.02 | - | `UV_TEAK_WOOD` |
| `ground` | 0.92 | 0.00 | 0.00 | - | `DECOR__ground` (base colour only) |
| `water` | 0.08 | 0.02 | 0.00 | - | pools, fountains |

Pixel classification (`classify_pixel`) picks a recipe from the base colour when no atlas region is declared: blue-dominant dark pixels are glass, near-black pixels are frame metal, warm red-brown pixels are terracotta, very light pixels are plaster, neutral greys are stone, everything else is trim. Atlas regions (`ATLAS_REGION_RECIPES` in `generate_bundle.py`) override the guess per UV rectangle.

## 2. Map encoding

- **MR map**: glTF `metallicRoughnessTexture`, R = 255 (unused), G = roughness, B = metallic. Because G and B carry different meanings, the JPEG is written with **no chroma subsampling (4:4:4)** and quality `>= 90` (`jpeg_baseline.encode_rgb_jpeg`, default 92). `material_recipes.jpeg_info()` reads DQT/SOF0 to verify both.
- **Normal map**: tangent-space, OpenGL convention (+Y up), from the height field `recipe.height + 0.18 * (luminance - 0.5)` with a 3-tap gradient (`normal_strength` 2.2). Shells carry a `TANGENT` VEC4 attribute computed per primitive (`compute_tangents`, Lengyel method, handedness in `w`).
- **Emissive map**: only `glass` pixels glow; a deterministic hash per 24 px window cell turns ~62% windows full on, ~13% dim, the rest off, so night renders read as occupied towers. `emissiveFactor = [1, 1, 1]`; the viewer scales it by sky preset.
- **Base colour**: JPEG 4:4:4 q92 when opaque; PNG RGBA only for textures that need alpha (foliage mask cards, hand-made ground plans with transparent corners).
- **Foliage**: `DECOR__trees` use one 96 px RGBA leaf card (`leaf_card_rgba`) with `alphaMode = "MASK"`, `alphaCutoff = 0.5`, `doubleSided = true`; never BLEND (lint `OUTPUT_TREE_BLEND_NOT_MASK`).

## 3. Vertex AO (`scripts/vertex_ao.py`)

- 16 cosine-weighted hemisphere rays (deterministic golden-angle set, minimum elevation `sin >= 0.30`), 12 m radius, 1 m occupancy voxels built from every visible triangle plus the analytic ground plane `y = 0`.
- Written as `COLOR_0` `UNSIGNED_BYTE` normalized VEC4 (`ao, ao, ao, 255`) on `BLDG__*`, `DECOR__*` and `ZONE__*__MASS`; `UNIT__*` and `FLOOR__*` are skipped so sales-status tints stay exact.
- `render_style.ao_strength` (default 0.8) is a build-time parameter only; the viewer multiplies `COLOR_0` into base colour and ignores the field.
- Zero-height or zero-area nodes are reported in `stats["degenerate"]` and left without `COLOR_0`.

## 4. Texel density

`validate_bundle.py` measures `sqrt(uv_area * texW * texH / world_area)` per shell triangle (area-weighted) and warns `TEXEL_DENSITY_LOW` under 64 px/m for production bundles. The default facade atlas is 1024x512 (8 bays x 8 floors) tiled 3x across the plan width and one tile per 8 m of height, which yields ~96-135 px/m on 30 m towers.

## 5. Exceptions

- Tiny MR/normal atlases (`<= 64 px` on the short side, e.g. rooftop or street-furniture atlases of a few hundred bytes) stay PNG: lossless costs less than a JPEG header and `jpeg_baseline` gains nothing. `vertex_ao.py --jpeg` keeps every PNG under 128 px and every PNG with real alpha; `generate_bundle.py` embeds a `ground_plan_image` as JPEG 4:4:4 q92 only when the PNG has no alpha (otherwise the RGBA PNG is kept and the `DECOR__ground` material switches to `alphaMode MASK` / `alphaCutoff 0.5`, so transparent corners are cut instead of showing the grey RGB stored under alpha 0). `validate_bundle.py` decodes baseline JPEG ground plans (`jpeg_decode_rgb`) for the border-white check; progressive JPEG still raises `GROUND_IMAGE_UNCHECKED`.
