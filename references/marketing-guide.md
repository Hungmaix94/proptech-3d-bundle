# Marketing Guide / Hướng dẫn cho marketing

## Tiếng Việt

### 1. Cài skill

```bash
npx skills add Hungmaix94/proptech-3d-bundle --agent claude-code
```

### 2. Giao việc cho trợ lý AI

Dán đoạn dưới, thay ba chỗ trong ngoặc vuông:

```text
Dùng skill proptech-3d-bundle, hãy dựng mô hình 3D cho dự án [tên dự án] để đội marketing dùng.

Dữ liệu dự án lấy từ: [nơi lấy dữ liệu]
Mã dự án: [mã dự án]

Yêu cầu:
1. Xem kỹ ảnh tổng mặt bằng rồi đặt các dãy nhà, tháp, hồ nước đúng vị trí.
2. Thiếu thông tin thì hỏi tôi, không tự bịa.
3. Kiểm tra gói 3D cho đến khi không còn lỗi.
4. Lưu kết quả vào thư mục output.
5. Báo cáo ngắn bằng tiếng Việt dễ hiểu: có những tệp nào, thông tin nào là thật, thông tin nào là ước lượng.
6. Chỉ đọc dữ liệu, không tải gì lên.
```

### 3. Xem và lưu ảnh

Mỗi lần dựng xong, `viewer-3d.html` nằm cạnh `<slug>-bundle.zip`, không nằm trong gói zip.

1. Bấm đúp `viewer-3d.html` để mở bằng trình duyệt. Không cần mạng.
2. Kéo tệp `.zip` vào trang.
3. Kéo chuột để xoay, lăn chuột để phóng to. Bấm "Hiện khu xung quanh" để thấy hồ, đường và nhà lân cận.
4. Bấm "Lưu ảnh" để lấy ảnh PNG có sẵn chữ "Hình ảnh minh hoạ".

Tệp chỉ mở trên máy của bạn. Trang tự chặn mọi kết nối ra ngoài.

### 4. Cần nhớ

- Chiều cao, mặt đứng, màu sắc, mái và cây là ước lượng nếu dữ liệu gốc không có. Đội dự án phải duyệt trước khi quảng cáo.
- Gói 3D không có giá bán và tình trạng căn.
- Trình xem GLB thông thường có thể hiện khối đánh dấu căn và bật lớp đèn đêm giữa ban ngày. `viewer-3d.html` ẩn hai lớp này khi xem, không sửa tệp trong gói.

## English

1. Install: `npx skills add Hungmaix94/proptech-3d-bundle --agent claude-code`.
2. Paste the prompt above into your agent and replace the project name, data source and project slug.
3. Every build writes `viewer-3d.html` next to `<slug>-bundle.zip`, never inside it. Double-click it, drop the zip on the page, then orbit, toggle the surroundings and save labelled PNG images. It works offline and its content security policy blocks outbound requests.
4. Heights, facades, colours, roofs and trees are estimates unless the source data provides them. Get project approval before advertising. Prices and availability are never in the bundle.
5. Ordinary GLB viewers may show the unit marker boxes and keep the night-light layer on in daylight. `viewer-3d.html` hides both at view time and leaves the bundle files unchanged.

## Tested with / Đã thử với

- Claude Code on Linux: one agent run on one low-rise project, using the prompt without line 6. Line 6 was added afterwards.
- Viewer in headless Chromium on Linux: that low-rise bundle and `references/example-highrise`.
- Not tested: Windows, macOS, Firefox, Safari, other agents.
