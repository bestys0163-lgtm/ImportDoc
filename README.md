# ImportDoc AI

ImportDoc AI đọc chứng từ logistics, hỗ trợ kiểm tra chéo, đối chiếu với tờ khai hải quan và xuất Excel. Bản mặc định xử lý PDF, ảnh và Excel bằng bộ đọc ngoại tuyến, dùng Tesseract cho ảnh và PDF quét.

## Chạy trên máy tính

Mở Docker Desktop. Từ thư mục dự án, sao chép cấu hình mẫu nếu chưa có tệp config.yml, rồi chạy ứng dụng.

~~~powershell
if (-not (Test-Path -LiteralPath config.yml)) {
    Copy-Item -LiteralPath config.example.yml -Destination config.yml
}
docker compose -f docker/docker-compose.yml up -d --build
~~~

Mở [http://localhost:4009](http://localhost:4009). Dữ liệu của máy này được lưu trong volume Docker importdoc-ai_app-data.

## Cấu trúc mã nguồn

| Thư mục | Nội dung |
| --- | --- |
| src/backend | API, xử lý chứng từ, đối chiếu, xuất Excel và kiểm thử Python |
| src/frontend | Giao diện React và kiểm thử giao diện |
| docker | Cấu hình chạy cục bộ và triển khai Render |
| docs | Tài liệu trường dữ liệu và đối chiếu |

[Mở bản demo](https://importdoc.onrender.com/) · [Xem cách vận hành bằng Docker](docker/README.md)
