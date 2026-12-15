# Blender 5.3.1 Geometry Nodes Pipeline (optional bridge)

`scripts/blender_build_bundle.py` is an **optional second pass** after `generate_bundle.py`. The stdlib generator stays the source of truth for node names, behavior.json, materials and AO; Blender only adds procedural facade relief and renders the evaluation captures. Nothing in the viewer or CMS depends on Blender being installed.

## Flow

```bash
python3 scripts/generate_bundle.py <intake_dir> --out <bundle_dir>
python3 scripts/blender_build_bundle.py --bundle <bundle_dir> --dry-run        # prints the plan without bpy
blender -b --python scripts/blender_build_bundle.py -- --bundle <bundle_dir> --relief-m 0.12 \
        --capture evals/photoreal_capture.json
python3 scripts/validate_bundle.py --strict --json <bundle_dir>
```

Running the script with the system interpreter (no `bpy`) re-launches itself through the first Blender found, in this order: `PROPTECH_BLENDER_BIN` (absolute override, must exist), `blender` on PATH (symlinks are resolved to the real binary, because a macOS Blender launched through a symlink cannot find its bundled Python), then `/Applications/Blender.app/Contents/MacOS/Blender`, `/opt/homebrew/bin/blender`, `/usr/local/bin/blender`; exit code 2 with a hint when none exists. Timeout is 30 minutes. After export, `blender_postprocess.py` restores node names/extras, the original texture bytes and, for every node that is not a relief target (`BLDG__*__SHELL`, `ZONE__*__MASS`), the original mesh primitives from `project.pre-blender.glb` (so `COLOR_0` = AO x species tint on `DECOR__trees` survives the Blender round trip byte for byte), strips every `KHR_*` extension, keeps `TANGENT` only where a material has `normalTexture`, batches primitives (`batch_draws.py`), re-bakes vertex AO only on the relief targets (existing `COLOR_0` there is discarded first, so running the post-process twice yields the same bytes) and records `blender_version`, `warnings` (non-empty when the version is not `5.3.x`, D-7), `restore` + `batch_draws` in `build-report.json`. `blender --version` can take > 2 minutes on first launch (shader cache); run it in the background or with a timeout.

## What the Geometry Nodes group does

`ProptechFacadeRelief` (built in `build_relief_node_group`):

```
Group Input ─► Set Position ─► Group Output
                  ▲ Offset = Normal × (relief_m × (1 − |Normal.y|))
```

- Vertical faces (|Normal.y| ≈ 0) are pushed outward by `relief_m`, roofs and slabs stay put, so belts, pilasters and window bands gain physical depth that the vertex-AO pass then darkens correctly.
- Applied only to `BLDG__*__SHELL` and `ZONE__*__MASS`; `UNIT__*`, `FLOOR__*`, `DECOR__*` and `CONTEXT__*` are untouched, keeping pick shells and floor cuts exact.
- Export uses `export_apply=True`, `export_tangents=True`, no Draco, no `KHR_*` extensions, so `validate_bundle.py` still sees `extensionsUsed = []`.

## After export

1. `vertex_ao.apply_vertex_ao(target_names=...)` recomputes `COLOR_0` only on the displaced relief targets; every other node keeps its pre-Blender `COLOR_0`.
2. `validate_bundle.py --strict` must stay at 0 errors / 0 warnings (12 MB, 50 draw calls, texel density, no extensions).
3. `--capture` renders Day / Sunset / Night x 3 fixed cameras (Eevee, 1280x720) into `evals/captures/<slug>/` with `report.json`. SSIM stays `null` and the report says `chưa có ảnh CĐT` until developer renders are placed in `evals/reference/<slug>/`.

## Limits

- Blender's glTF importer may split or merge primitives by material; node names are preserved, so run `lint_io.py output <bundle_dir> --strict` afterwards.
- Textures embedded by the generator are re-embedded by the exporter; keep `export_image_format="AUTO"` so JPEG maps stay JPEG and the 1.5 MB image budget holds.
- The script does not create geometry from scratch; massing, amenities, trees and context still come from the intake-driven generator.
