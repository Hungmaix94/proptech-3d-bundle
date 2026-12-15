#!/usr/bin/env python3
"""blender_build_bundle.py — Cầu nối Blender 5.3.1 headless: nhập project.glb đã sinh, thêm phù điêu mặt dựng bằng Geometry Nodes, xuất lại GLB thuần (không extension), áp AO đỉnh và kiểm định.

Chạy:  blender -b --python scripts/blender_build_bundle.py -- --bundle <bundle_dir> [--relief-m 0.12] [--capture evals/photoreal_capture.json]
Ngoài Blender: python3 scripts/blender_build_bundle.py --bundle <bundle_dir> --dry-run (chỉ in kế hoạch, không cần bpy).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import blender_postprocess

RELIEF_GROUP_NAME = "ProptechFacadeRelief"
RELIEF_TARGET_SUFFIXES = blender_postprocess.RELIEF_TARGET_SUFFIXES
DEFAULT_RELIEF_M = 0.12
BLENDER_CANDIDATES = ("/Applications/Blender.app/Contents/MacOS/Blender", "/opt/homebrew/bin/blender", "/usr/local/bin/blender")
PRE_BLENDER_GLB = "project.pre-blender.glb"
MISSING_BLENDER_HINT = (
    "Không tìm thấy Blender. Đặt PROPTECH_BLENDER_BIN=<đường dẫn blender> (biến này được ưu tiên tuyệt đối và phải trỏ tới tệp có thật), "
    "hoặc cài Blender 5.x để có `blender` trong PATH / một trong: %s" % ", ".join(BLENDER_CANDIDATES))


def resolve_blender_bin(env: dict | None = None, which=shutil.which, isfile=os.path.isfile) -> str | None:
    env = os.environ if env is None else env
    override = env.get("PROPTECH_BLENDER_BIN")
    if override:
        return override if isfile(override) else None
    found = which("blender")
    if found:
        return os.path.realpath(found)
    for candidate in BLENDER_CANDIDATES:
        if isfile(candidate):
            return candidate
    return None


def parse_args(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bundle", required=True, help="thư mục gói đã có behavior.json + project.glb (từ generate_bundle.py)")
    ap.add_argument("--relief-m", type=float, default=DEFAULT_RELIEF_M, help="độ nhô mặt dựng đứng theo pháp tuyến (m)")
    ap.add_argument("--ao-strength", type=float, default=0.8)
    ap.add_argument("--capture", help="evals/photoreal_capture.json: chụp Day/Sunset/Night x 3 camera bằng Eevee")
    ap.add_argument("--dry-run", action="store_true", help="in kế hoạch, không cần bpy")
    return ap.parse_args(argv)


def relief_targets(gltf_nodes: list[dict]) -> list[str]:
    out = []
    for n in gltf_nodes:
        name = n.get("name", "")
        if "mesh" in n and blender_postprocess.is_relief_target(name):
            out.append(name)
    return out


def plan(bundle_dir: str, relief_m: float, ao_strength: float, capture: str | None) -> dict:
    import validate_bundle as vb

    proj = os.path.join(bundle_dir, "project.glb")
    gltf, _, size = vb.read_glb(proj)
    targets = relief_targets(gltf.get("nodes", []))
    return {
        "bundle": bundle_dir,
        "project_bytes": size,
        "relief_targets": targets,
        "relief_m": relief_m,
        "ao_strength": ao_strength,
        "capture": capture,
        "steps": [
            "import project.glb (bpy.ops.import_scene.gltf, keep node names and extras)",
            "build Geometry Nodes group %s: offset = Normal * relief_m * (1 - |Normal.y|) on %d targets" % (RELIEF_GROUP_NAME, len(targets)),
            "export GLB (no Draco, no KHR_*; export_apply=True, tangents on)",
            "blender_postprocess.restore_from_source: tên node + extras + ảnh gốc + mesh gốc (giữ COLOR_0 AO x tint loài cây) cho mọi node ngoài đích relief, bỏ extension, TANGENT chỉ khi normalTexture",
            "batch_draws.batch_node_primitives: gộp primitive opaque + atlas ô màu trơn",
            "vertex_ao.apply_vertex_ao(strength=%.2f) -> COLOR_0 chỉ nướng lại trên đích relief (__SHELL/__MASS)" % ao_strength,
            "validate_bundle.py --strict (0 errors, 0 warnings) + build-report.json {blender_version, warnings (khác 5.3.x), batch_draws, restore}",
        ] + (["render captures from %s" % capture] if capture else []),
    }


def build_relief_node_group(bpy, relief_m: float):
    ng = bpy.data.node_groups.get(RELIEF_GROUP_NAME)
    if ng is not None:
        return ng
    ng = bpy.data.node_groups.new(RELIEF_GROUP_NAME, "GeometryNodeTree")
    ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    n_in = ng.nodes.new("NodeGroupInput")
    n_out = ng.nodes.new("NodeGroupOutput")
    n_normal = ng.nodes.new("GeometryNodeInputNormal")
    n_sep = ng.nodes.new("ShaderNodeSeparateXYZ")
    n_abs = ng.nodes.new("ShaderNodeMath")
    n_abs.operation = "ABSOLUTE"
    n_sub = ng.nodes.new("ShaderNodeMath")
    n_sub.operation = "SUBTRACT"
    n_sub.inputs[0].default_value = 1.0
    n_mul = ng.nodes.new("ShaderNodeMath")
    n_mul.operation = "MULTIPLY"
    n_mul.inputs[1].default_value = relief_m
    n_scale = ng.nodes.new("ShaderNodeVectorMath")
    n_scale.operation = "SCALE"
    n_set = ng.nodes.new("GeometryNodeSetPosition")
    links = ng.links
    links.new(n_normal.outputs["Normal"], n_sep.inputs["Vector"])
    links.new(n_sep.outputs["Y"], n_abs.inputs[0])
    links.new(n_abs.outputs[0], n_sub.inputs[1])
    links.new(n_sub.outputs[0], n_mul.inputs[0])
    links.new(n_normal.outputs["Normal"], n_scale.inputs[0])
    links.new(n_mul.outputs[0], n_scale.inputs["Scale"])
    links.new(n_in.outputs["Geometry"], n_set.inputs["Geometry"])
    links.new(n_scale.outputs["Vector"], n_set.inputs["Offset"])
    links.new(n_set.outputs["Geometry"], n_out.inputs["Geometry"])
    return ng


def apply_relief(bpy, relief_m: float) -> list[str]:
    ng = build_relief_node_group(bpy, relief_m)
    touched = []
    for obj in bpy.data.objects:
        if obj.type != "MESH":
            continue
        if not blender_postprocess.is_relief_target(obj.name):
            continue
        mod = obj.modifiers.new(name=RELIEF_GROUP_NAME, type="NODES")
        mod.node_group = ng
        touched.append(obj.name)
    return touched


def export_glb(bpy, path: str) -> None:
    kwargs = dict(filepath=path, export_format="GLB", export_apply=True, export_tangents=True, export_extras=True,
                  export_yup=True, export_draco_mesh_compression_enable=False, export_image_format="AUTO",
                  export_materials="EXPORT", export_lights=False, export_cameras=False, export_animations=False)
    try:
        bpy.ops.export_scene.gltf(**kwargs)
    except TypeError:
        kwargs.pop("export_draco_mesh_compression_enable", None)
        bpy.ops.export_scene.gltf(**kwargs)


def render_captures(bpy, bundle_dir: str, capture_path: str) -> list[str]:
    with open(capture_path, encoding="utf-8") as fh:
        cap = json.load(fh)
    with open(os.path.join(bundle_dir, "behavior.json"), encoding="utf-8") as fh:
        slug = (json.load(fh).get("project_ref") or {}).get("slug") or os.path.basename(bundle_dir)
    out_dir = os.path.join(os.path.dirname(capture_path), "captures", slug)
    os.makedirs(out_dir, exist_ok=True)
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE_NEXT" if hasattr(bpy.types, "SceneEEVEE") else "BLENDER_EEVEE"
    w, h = cap["output"]["size_px"]
    scene.render.resolution_x, scene.render.resolution_y = int(w), int(h)
    sun = bpy.data.lights.new("ProptechSun", type="SUN")
    sun_obj = bpy.data.objects.new("ProptechSun", sun)
    scene.collection.objects.link(sun_obj)
    cam = bpy.data.cameras.new("ProptechCam")
    cam_obj = bpy.data.objects.new("ProptechCam", cam)
    scene.collection.objects.link(cam_obj)
    scene.camera = cam_obj
    import math
    written = []
    for mood in cap["moods"]:
        el = math.radians(mood["sun_elevation_deg"])
        az = math.radians(mood["sun_azimuth_deg"])
        sun_obj.rotation_euler = (math.pi / 2 - el, 0.0, -az)
        sun.energy = max(0.05, 4.0 * math.sin(max(0.0, el)) + 0.1)
        for camera in cap["cameras"]:
            px, py, pz = camera["position_m"]
            tx, ty, tz = camera["target_m"]
            cam_obj.location = (px, -pz, py)
            direction = (tx - px, -(tz - pz), ty - py)
            import mathutils
            cam_obj.rotation_euler = mathutils.Vector(direction).to_track_quat("-Z", "Y").to_euler()
            cam.angle = math.radians(camera["fov_deg"])
            fp = os.path.join(out_dir, "%s-%s.png" % (camera["key"], mood["key"]))
            scene.render.filepath = fp
            bpy.ops.render.render(write_still=True)
            written.append(fp)
    report = {"slug": slug, "images": written, "ssim": None, "reference_images": "chưa có ảnh CĐT"}
    with open(os.path.join(out_dir, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    return written


def run_in_blender(args: argparse.Namespace) -> int:
    import bpy

    bundle = os.path.abspath(args.bundle)
    proj = os.path.join(bundle, "project.glb")
    pre = os.path.join(bundle, PRE_BLENDER_GLB)
    shutil.copyfile(proj, pre)
    try:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.import_scene.gltf(filepath=proj)
        touched = apply_relief(bpy, args.relief_m)
        export_glb(bpy, proj)
        res = blender_postprocess.postprocess_bundle(bundle, source_glb=pre, ao_strength=args.ao_strength, blender_version=bpy.app.version_string)
    finally:
        if os.path.isfile(pre):
            os.remove(pre)
    validation = res["validation"]
    print("blender %s relief: %d node; restore: %s; batch: %d -> %d prim; AO: %d đỉnh; validate: %d lỗi, %d cảnh báo; draw %s"
          % (bpy.app.version_string, len(touched), res["restore"], res["batch_draws"]["primitives_before"], res["batch_draws"]["primitives_after"],
             res["vertex_ao"]["vertices"], len(validation["errors"]), len(validation["warnings"]),
             validation["measurements"].get("total", {}).get("draw_calls_visible")))
    for f in validation["errors"] + validation["warnings"]:
        print("  %s %s" % (f["code"], f.get("message", "")[:160]))
    for w in res["warnings"]:
        print("  CẢNH BÁO %s" % w)
    if args.capture:
        for fp in render_captures(bpy, bundle, args.capture):
            print("  chụp:", fp)
    return 0 if not validation["errors"] else 1


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if "--" in raw:
        raw = raw[raw.index("--") + 1:]
    args = parse_args(raw)
    if args.dry_run:
        print(json.dumps(plan(os.path.abspath(args.bundle), args.relief_m, args.ao_strength, args.capture), ensure_ascii=False, indent=2))
        return 0
    try:
        import bpy  # noqa: F401
    except ImportError:
        blender_bin = resolve_blender_bin()
        if not blender_bin:
            print(MISSING_BLENDER_HINT, file=sys.stderr)
            return 2
        cmd = [blender_bin, "-b", "--python", os.path.abspath(__file__), "--", "--bundle", os.path.abspath(args.bundle),
               "--relief-m", str(args.relief_m), "--ao-strength", str(args.ao_strength)]
        if args.capture:
            cmd += ["--capture", os.path.abspath(args.capture)]
        print("$", " ".join(cmd))
        return subprocess.call(cmd, timeout=1800)
    return run_in_blender(args)


if __name__ == "__main__":
    sys.exit(main())
