---
name: mvl-3d-pipeline
version: 1.0.0
license: MIT
description: Quy trình nối mvl-mcp (list_apis / call_api lấy dữ liệu dự án ERP + URL ký sẵn S3/R2 App Sale) -> chuẩn hóa --mcp-dir -> dựng, tối ưu Blender 5.x và kiểm định bằng proptech-3d-bundle -> tải gói 3D lên CMS an toàn và bật hiển thị 3D. Yêu cầu tài khoản hoặc token đã xác thực.
---

# MVL 3D Pipeline (mvl-mcp + proptech-3d-bundle + CMS Upload)

Thư mục skill đồng hành bên trong `proptech-3d-bundle`, nối luồng chạy trọn vòng cho MVL từ dữ liệu thật qua `mvl-mcp` tới lúc gói 3D lên CMS và hiển thị trên web. Mọi thao tác đọc nội bộ và đẩy gói lên CMS đều yêu cầu tài khoản MVL hoặc `mvl-mcp` token đã được cấp quyền (`project_public.edit_content`, `project_public.publish`); tuyệt đối không lưu mật khẩu hay token trong mã nguồn hoặc tài liệu.

## Thực tế kiến trúc hiện tại

- **`mvl-mcp` (`list_apis` / `call_api`)**: kết nối cả danh mục API ERP lẫn nhóm API 3D của App Sale (giới hạn qua `MCP_SALE_ALLOWED_OPERATIONS`), tách quyền theo từng namespace (`erp` và `appsale`). Agent có thể **đọc** dữ liệu dự án từ ERP và **tải gói 3D qua URL ký sẵn S3/R2** hoặc **bật/tắt `map3d_public_enabled`** trên App Sale mà không cần giữ tài khoản hay mật khẩu trực tiếp.
- **App Sale Backend**: hỗ trợ đồng thời cổng đẩy trực tiếp `POST /api/cms/projects/{id}/map3d-bundle/` (`multipart/form-data`, tới `30 MiB`) và cặp API 2 bước cho MCP là `POST /api/cms/projects/{id}/map3d-bundle/presign/` + `POST /api/cms/projects/{id}/map3d-bundle/confirm/`.
- **Cấu hình server cần bật để dùng chế độ MCP cho App Sale**:
  - Trên `ai-agent-api` / `ai-agent-catalog`: bật `APP_SALE_BASE_URL` và `MCP_CATALOG_ENABLED=True` để phát hành `mcp:catalog:sale:web`.
  - Trên `ai-agent-mcp`: đặt `APP_SALE_INTERNAL_BASE_URL`, `MCP_CATALOG_SOURCES=erp:web,sale:web`, `APP_SALE_HTTP_TIMEOUT_SECONDS=60` và danh sách an toàn `MCP_SALE_ALLOWED_OPERATIONS`.

---

## Chuẩn bị biến đường dẫn dùng chung

Đặt biến theo vị trí cài đặt (mặc định tương thích cả khi chạy trong kho `proptech-3d-bundle` lẫn khi cài qua `npx skills add`):

```bash
PYTHON_BIN="${PYTHON_BIN:-python3}"
SK="${PROPTECH_SKILL_DIR:-../scripts}"       # hoặc "$HOME/.agents/skills/proptech-3d-bundle/scripts"
PIPE="${MVL_PIPELINE_DIR:-.}"                # hoặc "$HOME/.agents/skills/mvl-3d-pipeline"
WORK_DIR="${WORK_DIR:-./work}"
```

## Luồng 5 bước chuẩn

### Bước 1 - Kéo dữ liệu thật & tài liệu ảnh từ `mvl-mcp` + Production Public API

1. **Từ `mvl-mcp` (`list_apis` / `call_api`)** (hoặc `PROPTECH_API_BASE="https://api-gateway.maivietland.vn/sale/api/public"`):
   - Tìm dự án: `realestate_projects_list` (`search`, chọn bản ghi `used_by_app_sale = true` để lấy `id` dự án và `slug`).
   - Chi tiết dự án: `realestate_projects_retrieve` (`id`).
   - Tòa, phân khu, tiện ích, bảng hàng:
     - `realestate_project_buildings_list` (`project`)
     - `realestate_project_subdivisions_list` (`project`)
     - `realestate_project_amenities_list` (`project`)
     - `realestate_product_inventories_list` (`project`, `page`, `page_size=100`)
   - Tài liệu & ảnh mặt bằng/phối cảnh:
     - `realestate_projects_documents_browse_retrieve` (`project_pk`)
     - `realestate_projects_documents_search_list` (`project_pk`, `page`, `page_size=100`)
2. **Chuẩn hóa JSON từ `mvl-mcp` sang định dạng `--mcp-dir`**:
   Lưu các tệp JSON thô vừa gọi từ `mvl-mcp` vào `<raw_dir>`, rồi chạy:
   ```bash
   "$PYTHON_BIN" "$PIPE/scripts/mvl_mcp_to_intake.py" \
     --raw-dir <raw_dir> \
     --mcp-dir "$WORK_DIR/mcp/<slug>" \
     --slug <slug>
   ```
   Script sẽ tự mở lớp vỏ `{ "data": ... }` / `{ "results": ... }`, lọc sạch toàn bộ trường giá/tình trạng bán/thông tin cá nhân (`price`, `status`, `phone`, `email`, `customer_name`, `cccd`...), tạo danh sách ảnh `media-catalog.json` (thêm `--download-media` nếu muốn tải trực tiếp ảnh công khai về `<mcp_dir>/media`), và nạp vào bước intake của `proptech-3d-bundle`:
   ```bash
   "$PYTHON_BIN" "$SK/fetch_project_inputs.py" <slug> \
     --mcp-dir "$WORK_DIR/mcp/<slug>" \
     --out "$WORK_DIR/intake/<slug>"
   ```
   *(Nếu không cần mở rộng dữ liệu tài liệu từ `mvl-mcp`, có thể gọi thẳng `PROPTECH_API_BASE="https://api-gateway.maivietland.vn/sale/api/public" "$PYTHON_BIN" "$SK/fetch_project_inputs.py" <slug> --out "$WORK_DIR/intake/<slug>"`).*

### Bước 2 - Soạn `site_plan.json`, dựng & kiểm định gói 3D bằng `proptech-3d-bundle`

1. Xem ảnh trong `$WORK_DIR/intake/<slug>/media/` để lập `site_plan.json` chuẩn (mặt bằng tổng thể `ground_plan_image` + `ground_uv_corners_m`, mặt bằng từng tầng `floor_plan_image` / `floor_plan_by_floor` / `floor_plan_uv`, `architecture_style`, `highrise_facade`, `podium_blocks_m`, `contiguous_rows`, `amenities`).
2. Chạy sinh, tối ưu Blender 5.x cục bộ (tùy chọn nhưng khuyến nghị để có độ nổi mặt dựng và đổ bóng chân đế) và kiểm định nghiêm ngặt (`0` lỗi / `0` cảnh báo):
   ```bash
   OUT="$WORK_DIR/bundles/<slug>"
   "$PYTHON_BIN" "$SK/generate_bundle.py" "$WORK_DIR/intake/<slug>" --out "$OUT" --skip-input-lint
   "$PYTHON_BIN" "$SK/blender_build_bundle.py" --bundle "$OUT"
   "$PYTHON_BIN" "$SK/validate_bundle.py" "$OUT" --strict
   "$PYTHON_BIN" "$SK/lint_io.py" output "$OUT" --strict
   "$PYTHON_BIN" "$SK/package_cms_zip.py" "$OUT" --out "$OUT/<slug>-bundle.zip"
   ```

### Bước 3 - Sao lưu bản cũ, tải lên CMS an toàn & bật hiển thị 3D

- Luôn giữ bản sao lưu ổn định trước khi ghi đè gói mới.
- Kiểm thử khô trước để kiểm tra cấu trúc zip, kích thước `<= 30 MiB` và địa chỉ đích:
  ```bash
  "$PYTHON_BIN" "$PIPE/scripts/upload_cms_bundle.py" \
    --project-id <id> \
    --slug <slug> \
    --zip "$WORK_DIR/bundles/<slug>/<slug>-bundle.zip" \
    --env dev \
    --dry-run
  ```
- **Cách 1: Tải trực tiếp bằng tài khoản ERP lên Dev Online** (`https://app-sale-backend-production.up.railway.app/api/cms/projects/<id>/map3d-bundle/`):
  ```bash
  "$PYTHON_BIN" "$PIPE/scripts/upload_cms_bundle.py" \
    --project-id <id> \
    --slug <slug> \
    --zip "$WORK_DIR/bundles/<slug>/<slug>-bundle.zip" \
    --env dev
  ```
  Script đọc `MVL_USERNAME`/`MVL_PASSWORD` (hoặc `TEST_USERNAME`/`TEST_PASSWORD` trong tệp trỏ bởi `MVL_ENV_FILE`, mặc định `.env.test`), đăng nhập `https://api.mvl.glinteco.com/api/auth/login/`, tải tệp zip lên CMS và kiểm tra ngay đường dẫn công khai `behavior.json` + `project.glb` trả `HTTP 200` (không bao giờ in mật khẩu hay token).
- **Cách 2: Đẩy qua `mvl-mcp` với URL ký sẵn S3/R2 (không cần mật khẩu ERP)**:
  ```bash
  MVL_MCP_URL="https://<ai-mcp-domain>/mcp" MVL_MCP_TOKEN="<token>" \
  "$PYTHON_BIN" "$PIPE/scripts/upload_cms_bundle.py" \
    --project-id <id> \
    --slug <slug> \
    --zip "$WORK_DIR/bundles/<slug>/<slug>-bundle.zip" \
    --env dev \
    --mcp-url "$MVL_MCP_URL" \
    --mcp-token "$MVL_MCP_TOKEN"
  ```
  Luồng chạy 3 bước tự động: gọi `call_api(sale_cms_projects_map3d_bundle_presign_create)` để lấy `upload_url` và `file_token`, gửi `PUT` nhị phân lên S3/R2 (gỡ bỏ hoàn toàn header `Authorization` để không rò rỉ token MCP sang storage), rồi gọi `call_api(sale_cms_projects_map3d_bundle_confirm_create)` để giải nén và kích hoạt gói 3D.
- **Bước 3b - Bật công tắc hiển thị 3D (tùy chọn via `mvl-mcp`)**:
  Gọi `call_api` với `operation_id: "sale_cms_projects_map3d_settings_partial_update"`, `path_params: {"project_id": <id>}`, `body: {"map3d_public_enabled": true}` (yêu cầu user có quyền `project_public.publish` và token không phải `read_only`).
- **Khóa an toàn Production**: Mặc định `--env dev`. Nếu chạy `--env prod` mà thiếu `--confirm-prod "UPLOAD-PROD-<slug>"` (chỉ dùng khi người dùng duyệt tường minh), script sẽ từ chối ngay với mã thoát `2` (áp dụng cho cả chế độ trực tiếp và `--mcp-url`).

### Bước 4 - Kiểm thử trình duyệt Dev Online

1. Mở `https://appsale-production.up.railway.app/du-an/<slug>/ban-do?view=3d` trên trình duyệt thực tế, kiểm tra `0` lỗi console/WebGL, thử cắt tầng, chọn căn, chuyển hướng nắng ngày/hoàng hôn/đêm và quay video hoặc chụp ảnh nghiệm thu.

### Bước 5 - Bàn giao kết quả

- Gửi kèm đường link kiểm tra trực tiếp tới đúng đối tượng (tòa/tầng/căn) trên Dev Online cùng ảnh/video kiểm thử thực tế.
