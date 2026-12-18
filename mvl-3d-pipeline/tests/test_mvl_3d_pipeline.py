import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.request
import zipfile
from unittest import mock

SKILL_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPTS_DIR = os.path.join(SKILL_ROOT, "scripts")
_REPO_PARENT_SCRIPTS = os.path.abspath(os.path.join(SKILL_ROOT, "..", "scripts"))
_GLOBAL_PROPTECH_SCRIPTS = os.path.expanduser("~/.agents/skills/" + "proptech-3d-bundle/scripts")
PROPTECH_SCRIPTS_DIR = _REPO_PARENT_SCRIPTS if os.path.isdir(_REPO_PARENT_SCRIPTS) else _GLOBAL_PROPTECH_SCRIPTS

sys.path.insert(0, SCRIPTS_DIR)
if os.path.isdir(PROPTECH_SCRIPTS_DIR):
    sys.path.insert(0, PROPTECH_SCRIPTS_DIR)

import mvl_mcp_to_intake  # noqa: E402
import upload_cms_bundle  # noqa: E402


class TestMvl3dPipeline(unittest.TestCase):
    def test_skill_md_frontmatter_clean_and_no_secret_leak(self):
        path = os.path.join(SKILL_ROOT, "SKILL.md")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("---\n"))
        self.assertIn("name: mvl-3d-pipeline", text)
        self.assertIn("version: 1.0.0", text)
        self.assertIn("license: MIT", text)
        self.assertIn("description:", text)
        self.assertIn("mvl-mcp", text)
        forbidden = (
            "\u2014",
            "\u2013",
            "\u00b7",
            "hf" + "_",
            "ghp" + "_",
            "gho" + "_",
            "sk-" + "or-",
            "Secret" + "Key",
            "Admin" + "@",
            "/Us" + "ers/",
            "/ho" + "me/",
            "C:\\Us" + "ers\\",
        )
        for root, dirs, files in os.walk(SKILL_ROOT):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for fn in sorted(files):
                if not fn.endswith((".md", ".py")):
                    continue
                with open(os.path.join(root, fn), encoding="utf-8") as fh:
                    content = fh.read()
                for bad in forbidden:
                    self.assertNotIn(bad, content, f"Forbidden token {repr(bad)} found in {fn}")

    def test_mvl_mcp_to_intake_unwraps_scrubs_and_feeds_fetch_project_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = os.path.join(tmp, "raw")
            mcp_dir = os.path.join(tmp, "mcp")
            out_dir = os.path.join(tmp, "intake")
            os.makedirs(raw_dir)

            with open(os.path.join(raw_dir, "realestate_projects_retrieve.json"), "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "success": True,
                        "data": {
                            "id": 425,
                            "slug": "demo-mvl",
                            "name": "Demo MVL",
                            "project_type": "high_rise",
                            "latitude": 20.986139,
                            "longitude": 105.839028,
                            "phone": "0912345678",
                            "banner_url": "https://cdn.example.com/banner.jpg",
                        },
                    },
                    fh,
                )
            with open(os.path.join(raw_dir, "realestate_project_buildings_list.json"), "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "data": {
                            "results": [
                                {"id": 11, "code": "HH3-A", "name": "Toa A", "available_units": 36},
                            ]
                        }
                    },
                    fh,
                )
            with open(os.path.join(raw_dir, "realestate_product_inventories_list.json"), "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "results": [
                            {
                                "code": "HH3-A1205",
                                "building": "11",
                                "floor": "12",
                                "axis": "05",
                                "price": 5200000000,
                                "status": "available",
                                "customer_name": "Nguyen Van A",
                            }
                        ]
                    },
                    fh,
                )
            with open(os.path.join(raw_dir, "realestate_projects_documents_search_list.json"), "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "results": [
                            {
                                "title": "Mat bang tang dien hinh",
                                "category": "floor_plan",
                                "download_url": "https://cdn.example.com/typ.png",
                            }
                        ]
                    },
                    fh,
                )

            summary = mvl_mcp_to_intake.convert_raw_mcp_dir(raw_dir, mcp_dir, slug="demo-mvl")
            self.assertEqual(summary["units_count"], 1)
            self.assertEqual(summary["buildings_count"], 1)
            self.assertEqual(summary["media_catalog_count"], 2)

            with open(os.path.join(mcp_dir, "units.json"), encoding="utf-8") as fh:
                units = json.load(fh)
            self.assertNotIn("price", units[0])
            self.assertNotIn("status", units[0])
            self.assertNotIn("customer_name", units[0])

            if os.path.isdir(PROPTECH_SCRIPTS_DIR):
                import fetch_project_inputs as fpi

                manifest = fpi.run_intake(slug="demo-mvl", out_dir=out_dir, mcp_dir=mcp_dir, skip_osm=True)
                self.assertEqual(manifest["source_mode"], "mcp")
                self.assertEqual(manifest["unit_count"], 1)
                self.assertEqual(manifest["building_count"], 1)

    def test_upload_cms_bundle_blocks_unconfirmed_prod_and_bad_zips(self):
        with tempfile.TemporaryDirectory() as tmp:
            good_zip = os.path.join(tmp, "demo-bundle.zip")
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("behavior.json", "{}")
                zf.writestr("project.glb", b"glTF\x02\x00\x00\x00")

            with self.assertRaises(PermissionError):
                upload_cms_bundle.run_upload(
                    project_id=425,
                    slug="the-queen",
                    zip_path=good_zip,
                    env="prod",
                    dry_run=True,
                )

            proc = subprocess.run(
                [
                    sys.executable,
                    os.path.join(SCRIPTS_DIR, "upload_cms_bundle.py"),
                    "--project-id", "425",
                    "--slug", "the-queen",
                    "--zip", good_zip,
                    "--env", "prod",
                    "--dry-run",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("BLOCKED", proc.stderr)

            bad_zip = os.path.join(tmp, "bad.zip")
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../escape.txt", "oops")
            with self.assertRaises(ValueError):
                upload_cms_bundle.validate_zip_archive(bad_zip)

            res = upload_cms_bundle.run_upload(
                project_id=425,
                slug="the-queen",
                zip_path=good_zip,
                env="dev",
                dry_run=True,
            )
            self.assertTrue(res["dry_run"])
            self.assertEqual(res["upload_url"], "https://app-sale-backend-production.up.railway.app/api/cms/projects/425/map3d-bundle/")

    def test_upload_cms_bundle_dry_run_on_real_the_queen_bundle(self):
        real_zip = os.environ.get("MVL_REAL_BUNDLE_ZIP", "").strip()
        if not real_zip or not os.path.isfile(real_zip):
            self.skipTest("Set MVL_REAL_BUNDLE_ZIP to run on a local bundle")
        res = upload_cms_bundle.run_upload(
            project_id=425,
            slug="the-queen",
            zip_path=real_zip,
            env="dev",
            dry_run=True,
        )
        self.assertTrue(res["dry_run"])
        self.assertEqual(set(res["zip"]["entries"]), {"behavior.json", "project.glb", "context.glb"})

    def test_upload_cms_bundle_mcp_dry_run_and_prod_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            good_zip = os.path.join(tmp, "demo-bundle.zip")
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("behavior.json", "{}")
                zf.writestr("project.glb", b"glTF\x02\x00\x00\x00")

            with self.assertRaises(PermissionError):
                upload_cms_bundle.run_upload(
                    project_id=228,
                    slug="the-queen",
                    zip_path=good_zip,
                    env="prod",
                    dry_run=True,
                    mcp_url="https://mcp.example.com/mcp",
                )

            res = upload_cms_bundle.run_upload(
                project_id=425,
                slug="the-queen",
                zip_path=good_zip,
                env="dev",
                dry_run=True,
                mcp_url="https://mcp.example.com/mcp",
            )
            self.assertTrue(res["dry_run"])
            self.assertEqual(res["mode"], "mcp")
            self.assertEqual(
                res["operations"],
                [
                    "sale_cms_projects_map3d_bundle_presign_create",
                    "PUT upload_url",
                    "sale_cms_projects_map3d_bundle_confirm_create",
                ],
            )

    def test_upload_cms_bundle_mcp_presigned_three_step_flow_and_no_auth_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            good_zip = os.path.join(tmp, "demo-bundle.zip")
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("behavior.json", "{}")
                zf.writestr("project.glb", b"glTF\x02\x00\x00\x00")

            seen_requests = []

            class _Resp:
                def __init__(self, status: int, body: bytes, headers: dict[str, str] | None = None):
                    self.status = status
                    self._body = body
                    self.headers = headers or {}

                def read(self) -> bytes:
                    return self._body

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            def fake_urlopen(req, timeout=30):
                seen_requests.append(req)
                url = req.full_url
                if url == "https://mcp.example.com/mcp":
                    payload = json.loads(req.data.decode("utf-8"))
                    method = payload["method"]
                    if method == "initialize":
                        body = {
                            "jsonrpc": "2.0",
                            "id": payload["id"],
                            "result": {"protocolVersion": "2025-06-18"},
                        }
                        return _Resp(200, json.dumps(body).encode("utf-8"))
                    if method == "tools/call":
                        op_id = payload["params"]["arguments"]["operation_id"]
                        if op_id == "sale_cms_projects_map3d_bundle_presign_create":
                            tool_payload = {
                                "status": 200,
                                "body": {
                                    "data": {
                                        "upload_url": "https://r2.example.com/uploads/tmp/demo.zip?sig=ok",
                                        "headers": {
                                            "Content-Type": "application/zip",
                                            "Authorization": "should-be-stripped",
                                        },
                                        "file_token": "tok-demo-123",
                                    }
                                },
                            }
                            body = {
                                "jsonrpc": "2.0",
                                "id": payload["id"],
                                "result": {
                                    "isError": False,
                                    "content": [{"type": "text", "text": json.dumps(tool_payload)}],
                                    "structuredContent": tool_payload,
                                },
                            }
                            return _Resp(200, json.dumps(body).encode("utf-8"))
                        if op_id == "sale_cms_projects_map3d_bundle_confirm_create":
                            confirm_payload = {
                                "status": 201,
                                "body": {
                                    "data": {
                                        "bundle": {
                                            "sha256": "abc123",
                                            "triangles": 100,
                                            "unit_count": 1,
                                            "building_count": 1,
                                            "floor_count": 1,
                                            "behavior_url": "https://cms/b.json",
                                            "project_glb_url": "https://cms/p.glb",
                                        }
                                    }
                                },
                            }
                            body = {
                                "jsonrpc": "2.0",
                                "id": payload["id"],
                                "result": {
                                    "isError": False,
                                    "content": [{"type": "text", "text": json.dumps(confirm_payload)}],
                                },
                            }
                            return _Resp(200, json.dumps(body).encode("utf-8"))
                if url == "https://r2.example.com/uploads/tmp/demo.zip?sig=ok":
                    self.assertEqual(req.get_method(), "PUT")
                    header_keys = {k.lower() for k, _v in req.header_items()}
                    self.assertNotIn("authorization", header_keys)
                    return _Resp(200, b"")
                raise AssertionError(f"Unexpected request URL: {url}")

            with mock.patch.object(urllib.request, "urlopen", side_effect=fake_urlopen):
                res = upload_cms_bundle.run_upload(
                    project_id=425,
                    slug="the-queen",
                    zip_path=good_zip,
                    env="dev",
                    verify_public=False,
                    mcp_url="https://mcp.example.com/mcp",
                    mcp_token="mvlc" + "_test_token",
                )

            self.assertEqual(res["mode"], "mcp")
            self.assertEqual(res["put_http"], 200)
            self.assertEqual(res["upload_http"], 201)
            self.assertEqual(res["bundle"]["sha256"], "abc123")
            self.assertEqual(len(seen_requests), 4)


if __name__ == "__main__":
    unittest.main()
