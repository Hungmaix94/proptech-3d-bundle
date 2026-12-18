#!/usr/bin/env python3
"""Tải gói <slug>-bundle.zip lên App Sale CMS kèm kiểm tra cấu trúc zip và khóa an toàn Production."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import stat
import sys
import urllib.error
import urllib.request
import uuid
import zipfile
from typing import Any

ENV_URLS = {
    "dev": {
        "erp_login": "https://api.mvl.glinteco.com/api/auth/login/",
        "cms_base": "https://app-sale-backend-production.up.railway.app",
    },
    "prod": {
        "erp_login": "https://api.maivietland.vn/api/auth/login/",
        "cms_base": "https://api-gateway.maivietland.vn/sale",
    },
}

DEFAULT_ENV_FILE = os.environ.get("MVL_ENV_FILE", ".env.test")
MAX_ZIP_BYTES = 30 * 1024 * 1024


def validate_zip_archive(zip_path: str) -> dict[str, Any]:
    """Kiểm tra trước tệp zip gói 3D: tồn tại, <= 30 MiB, không symlink/traversal, đủ behavior.json + project.glb."""
    if not os.path.isfile(zip_path):
        raise ValueError(f"Không tìm thấy tệp zip: {zip_path}")
    size_bytes = os.path.getsize(zip_path)
    if size_bytes <= 0 or size_bytes > MAX_ZIP_BYTES:
        raise ValueError(f"Kích thước tệp zip vượt ngưỡng 30 MiB hoặc rỗng: {size_bytes} bytes")
    if not zipfile.is_zipfile(zip_path):
        raise ValueError(f"Tệp không phải định dạng ZIP hợp lệ: {zip_path}")

    entries: list[str] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise ValueError(f"Từ chối symlink bên trong zip: {info.filename}")
            if "\\" in info.filename or info.filename.startswith("/"):
                raise ValueError(f"Từ chối đường dẫn tuyệt đối hoặc dấu '\\': {info.filename}")
            norm = posixpath.normpath(info.filename)
            if norm == ".." or norm.startswith("../"):
                raise ValueError(f"Từ chối đường dẫn vượt cấp (path traversal): {info.filename}")
            if not info.is_dir():
                entries.append(info.filename)

    if "behavior.json" not in entries or "project.glb" not in entries:
        raise ValueError(f"Thiếu tệp bắt buộc ở gốc zip (cần behavior.json và project.glb, hiện có: {entries})")

    h = hashlib.sha256()
    with open(zip_path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)

    return {
        "zip_path": os.path.abspath(zip_path),
        "size_bytes": size_bytes,
        "sha256": h.hexdigest(),
        "entries": entries,
    }


def _read_credentials(env_file: str) -> tuple[str, str]:
    user = os.environ.get("MVL_USERNAME", "").strip()
    pwd = os.environ.get("MVL_PASSWORD", "").strip()
    if user and pwd:
        return user, pwd

    if os.path.isfile(env_file):
        parsed: dict[str, str] = {}
        with open(env_file, encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                parsed[k.strip()] = v.strip().strip("'\"")
        user = user or parsed.get("TEST_USERNAME", "").strip()
        pwd = pwd or parsed.get("TEST_PASSWORD", "").strip()

    if not user or not pwd:
        raise RuntimeError(
            "Thiếu tài khoản đăng nhập ERP (đặt MVL_USERNAME/MVL_PASSWORD hoặc kiểm tra TEST_USERNAME/TEST_PASSWORD trong .env.test)."
        )
    return user, pwd


def _http_json(url: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _upload_multipart_zip(url: str, token: str, zip_path: str) -> tuple[int, dict[str, Any]]:
    boundary = f"----MVL3DBundle{uuid.uuid4().hex}"
    filename = os.path.basename(zip_path)
    with open(zip_path, "rb") as fh:
        zip_bytes = fh.read()

    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="bundle_zip"; filename="{filename}"\r\n'
        f"Content-Type: application/zip\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    body = head + zip_bytes + tail

    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body)),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_text = exc.read().decode("utf-8", "ignore")[:500]
        raise RuntimeError(f"CMS trả lỗi HTTP {exc.code}: {err_text}") from exc


def _mcp_rpc(
    mcp_url: str,
    mcp_token: str,
    method: str,
    params: dict[str, Any] | None,
    req_id: int,
    *,
    protocol_version: str = "2025-03-26",
    timeout: int = 60,
) -> dict[str, Any]:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        body["params"] = params
    req = urllib.request.Request(
        mcp_url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {mcp_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "MCP-Protocol-Version": protocol_version,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_text = exc.read().decode("utf-8", "ignore")[:500]
        raise RuntimeError(f"MCP trả lỗi HTTP {exc.code}: {err_text}") from exc
    if "error" in payload:
        raise RuntimeError(f"MCP trả lỗi JSON-RPC: {payload['error']}")
    return payload.get("result") or {}


def _extract_mcp_call_payload(result: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    if result.get("isError"):
        content = result.get("content") or []
        msg = content[0].get("text") if content and isinstance(content[0], dict) else str(result)
        raise RuntimeError(f"MCP tool báo lỗi: {msg}")
    call_payload = result.get("structuredContent")
    if not isinstance(call_payload, dict):
        content = result.get("content") or []
        text = content[0].get("text") if content and isinstance(content[0], dict) else ""
        call_payload = json.loads(text)
    http_status = int(call_payload.get("status") or 0)
    if http_status <= 0 or http_status >= 400:
        raise RuntimeError(f"CMS qua MCP trả lỗi HTTP {http_status}: {call_payload.get('body')}")
    raw_body = call_payload.get("body")
    if isinstance(raw_body, dict) and isinstance(raw_body.get("data"), dict):
        return http_status, raw_body["data"]
    return http_status, raw_body if isinstance(raw_body, dict) else {}


def _upload_presigned_zip(upload_url: str, headers: dict[str, str] | None, zip_path: str) -> int:
    with open(zip_path, "rb") as fh:
        zip_bytes = fh.read()
    put_headers = {
        str(k): str(v)
        for k, v in (headers or {"Content-Type": "application/zip"}).items()
        if str(k).lower() != "authorization"
    }
    put_headers.setdefault("Content-Type", "application/zip")
    put_headers["Content-Length"] = str(len(zip_bytes))
    req = urllib.request.Request(upload_url, data=zip_bytes, headers=put_headers, method="PUT")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        err_text = exc.read().decode("utf-8", "ignore")[:500]
        raise RuntimeError(f"Tải tệp lên storage trả lỗi HTTP {exc.code}: {err_text}") from exc


def _run_mcp_presigned_upload(
    mcp_url: str,
    mcp_token: str,
    project_id: int,
    zip_path: str,
    zip_info: dict[str, Any],
) -> tuple[int, int, dict[str, Any]]:
    init_res = _mcp_rpc(
        mcp_url,
        mcp_token,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "mvl-3d-pipeline", "version": "1.0.0"},
        },
        1,
        protocol_version="2025-06-18",
        timeout=30,
    )
    protocol_version = str(init_res.get("protocolVersion") or "2025-03-26")

    presign_res = _mcp_rpc(
        mcp_url,
        mcp_token,
        "tools/call",
        {
            "name": "call_api",
            "arguments": {
                "operation_id": "sale_cms_projects_map3d_bundle_presign_create",
                "path_params": {"project_id": project_id},
                "body": {
                    "file_name": os.path.basename(zip_path),
                    "file_size": zip_info["size_bytes"],
                    "content_type": "application/zip",
                },
            },
        },
        2,
        protocol_version=protocol_version,
        timeout=60,
    )
    _, presign_data = _extract_mcp_call_payload(presign_res)
    upload_url = str(presign_data.get("upload_url") or "").strip()
    file_token = str(presign_data.get("file_token") or "").strip()
    if not upload_url.startswith(("http://", "https://")) or not file_token:
        raise RuntimeError("MCP presign không trả về upload_url hoặc file_token hợp lệ.")

    put_status = _upload_presigned_zip(upload_url, presign_data.get("headers"), zip_path)

    confirm_res = _mcp_rpc(
        mcp_url,
        mcp_token,
        "tools/call",
        {
            "name": "call_api",
            "arguments": {
                "operation_id": "sale_cms_projects_map3d_bundle_confirm_create",
                "path_params": {"project_id": project_id},
                "body": {"file_token": file_token},
            },
        },
        3,
        protocol_version=protocol_version,
        timeout=120,
    )
    confirm_status, confirm_data = _extract_mcp_call_payload(confirm_res)
    return put_status, confirm_status, confirm_data


def run_upload(
    project_id: int,
    slug: str,
    zip_path: str,
    env: str = "dev",
    confirm_prod: str | None = None,
    env_file: str = DEFAULT_ENV_FILE,
    dry_run: bool = False,
    verify_public: bool = True,
    mcp_url: str | None = None,
    mcp_token: str | None = None,
) -> dict[str, Any]:
    """Thực thi kiểm tra an toàn + (nếu không dry-run) tải gói 3D lên CMS (trực tiếp hoặc qua mvl-mcp) và kiểm tra URL công khai."""
    if env not in ENV_URLS:
        raise ValueError(f"Môi trường không hợp lệ: {env}")

    if env == "prod":
        expected = f"UPLOAD-PROD-{slug}"
        if confirm_prod != expected:
            raise PermissionError(
                f"Khóa an toàn Production: từ chối đẩy lên môi trường thật khi chưa có --confirm-prod \"{expected}\" sau khi người dùng đã duyệt."
            )

    zip_info = validate_zip_archive(zip_path)
    cfg = ENV_URLS[env]
    resolved_mcp_url = (mcp_url if mcp_url is not None else os.environ.get("MVL_MCP_URL", "")).strip()
    resolved_mcp_token = (mcp_token if mcp_token is not None else os.environ.get("MVL_MCP_TOKEN", "")).strip()
    public_behavior_url = f"{cfg['cms_base']}/api/public/projects/{slug}/map3d-bundle/behavior.json"
    public_glb_url = f"{cfg['cms_base']}/api/public/projects/{slug}/map3d-bundle/project.glb"

    if resolved_mcp_url:
        if dry_run:
            return {
                "dry_run": True,
                "mode": "mcp",
                "env": env,
                "project_id": project_id,
                "slug": slug,
                "mcp_url": resolved_mcp_url,
                "operations": [
                    "sale_cms_projects_map3d_bundle_presign_create",
                    "PUT upload_url",
                    "sale_cms_projects_map3d_bundle_confirm_create",
                ],
                "public_behavior_url": public_behavior_url,
                "public_glb_url": public_glb_url,
                "zip": zip_info,
            }
        if not resolved_mcp_token:
            raise RuntimeError("Thiếu token MCP (truyền --mcp-token hoặc đặt biến môi trường MVL_MCP_TOKEN).")
        put_status, confirm_status, confirm_data = _run_mcp_presigned_upload(
            resolved_mcp_url,
            resolved_mcp_token,
            project_id,
            zip_path,
            zip_info,
        )
        bundle_meta = confirm_data.get("bundle") or {}

        public_check: dict[str, Any] = {}
        if verify_public:
            with urllib.request.urlopen(urllib.request.Request(public_behavior_url, method="GET"), timeout=30) as r1:
                public_check["behavior_http"] = r1.status
                public_check["behavior_bytes"] = len(r1.read())
            with urllib.request.urlopen(urllib.request.Request(public_glb_url, method="HEAD"), timeout=30) as r2:
                public_check["project_glb_http"] = r2.status
                public_check["project_glb_bytes"] = int(r2.headers.get("Content-Length") or 0)

        return {
            "dry_run": False,
            "mode": "mcp",
            "env": env,
            "project_id": project_id,
            "slug": slug,
            "mcp_url": resolved_mcp_url,
            "put_http": put_status,
            "upload_http": confirm_status,
            "bundle": {
                "sha256": bundle_meta.get("sha256"),
                "triangles": bundle_meta.get("triangles"),
                "unit_count": bundle_meta.get("unit_count"),
                "building_count": bundle_meta.get("building_count"),
                "floor_count": bundle_meta.get("floor_count"),
                "behavior_url": bundle_meta.get("behavior_url"),
                "project_glb_url": bundle_meta.get("project_glb_url"),
            },
            "public_check": public_check,
        }

    upload_url = f"{cfg['cms_base']}/api/cms/projects/{project_id}/map3d-bundle/"

    if dry_run:
        return {
            "dry_run": True,
            "env": env,
            "project_id": project_id,
            "slug": slug,
            "upload_url": upload_url,
            "public_behavior_url": public_behavior_url,
            "public_glb_url": public_glb_url,
            "zip": zip_info,
        }

    user, pwd = _read_credentials(env_file)
    _, login_res = _http_json(cfg["erp_login"], {"username": user, "password": pwd})
    token = (((login_res.get("data") or {}).get("tokens") or {}).get("access") or "").strip()
    if not token:
        raise RuntimeError("Đăng nhập ERP thất bại: không nhận được access token.")

    status, upload_res = _upload_multipart_zip(upload_url, token, zip_path)
    bundle_meta = (upload_res.get("data") or {}).get("bundle") or {}

    public_check: dict[str, Any] = {}
    if verify_public:
        with urllib.request.urlopen(urllib.request.Request(public_behavior_url, method="GET"), timeout=30) as r1:
            public_check["behavior_http"] = r1.status
            public_check["behavior_bytes"] = len(r1.read())
        with urllib.request.urlopen(urllib.request.Request(public_glb_url, method="HEAD"), timeout=30) as r2:
            public_check["project_glb_http"] = r2.status
            public_check["project_glb_bytes"] = int(r2.headers.get("Content-Length") or 0)

    return {
        "dry_run": False,
        "env": env,
        "project_id": project_id,
        "slug": slug,
        "upload_http": status,
        "upload_url": upload_url,
        "bundle": {
            "sha256": bundle_meta.get("sha256"),
            "triangles": bundle_meta.get("triangles"),
            "unit_count": bundle_meta.get("unit_count"),
            "building_count": bundle_meta.get("building_count"),
            "floor_count": bundle_meta.get("floor_count"),
            "behavior_url": bundle_meta.get("behavior_url"),
            "project_glb_url": bundle_meta.get("project_glb_url"),
        },
        "public_check": public_check,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project-id", type=int, required=True, help="ID dự án trong CMS/ERP (ví dụ 425)")
    ap.add_argument("--slug", required=True, help="Slug dự án (ví dụ the-queen)")
    ap.add_argument("--zip", required=True, help="Đường dẫn tới tệp <slug>-bundle.zip")
    ap.add_argument("--env", choices=["dev", "prod"], default="dev", help="Môi trường đích (mặc định: dev)")
    ap.add_argument("--confirm-prod", help="Chuỗi xác nhận UPLOAD-PROD-<slug> bắt buộc khi dùng --env prod")
    ap.add_argument("--env-file", default=DEFAULT_ENV_FILE, help="Đường dẫn .env.test chứa TEST_USERNAME/TEST_PASSWORD")
    ap.add_argument("--dry-run", action="store_true", help="Chỉ kiểm tra cấu trúc zip và in URL đích, không gọi mạng")
    ap.add_argument("--no-verify", action="store_true", help="Bỏ qua bước kiểm tra HTTP 200 đường dẫn công khai sau khi upload")
    ap.add_argument("--mcp-url", default=None, help="Endpoint mvl-mcp (hoặc đặt biến MVL_MCP_URL) để đẩy gói qua presigned URL")
    ap.add_argument("--mcp-token", default=None, help="Token mvl-mcp (hoặc đặt biến MVL_MCP_TOKEN)")
    args = ap.parse_args(argv)

    try:
        res = run_upload(
            project_id=args.project_id,
            slug=args.slug,
            zip_path=args.zip,
            env=args.env,
            confirm_prod=args.confirm_prod,
            env_file=args.env_file,
            dry_run=args.dry_run,
            verify_public=not args.no_verify,
            mcp_url=args.mcp_url,
            mcp_token=args.mcp_token,
        )
    except PermissionError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
