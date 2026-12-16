# Nghiệm thu và giấy phép

Khi có yêu cầu đóng gói, chạy `powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/build.ps1` từ thư mục dự án sau khi đã chuẩn bị môi trường và model theo README.

Bản kiểm thử dùng Windows x64, Python 3.13, PySide6 Essentials, PyInstaller one-folder, model Tesseract Fast 4.1.0 và CLI Tesseract 5.5.0.20241111.

## Kết quả kiểm thử địa phương

Kết quả cho đợt V2 nằm trong [Kiểm định chất lượng đầu ra](QUALITY_V2.md).

- Pytest chạy 11 bài kiểm thử trên Windows 11, gồm OCR Việt, ảnh nghiêng/nén, bảng có và không viền, ô gộp scan, PDF lỗi, PDF mật khẩu, PDF 90 trang, redact, trích xuất và giao diện worker.
- Mẫu tổng hợp kiểm tra tiêu đề tiếng Việt cho CER và WER bằng 0. Bảng scan tổng hợp khớp 9/9 ô. Đây là kết quả của các mẫu thử cụ thể.
- Microsoft Word 16.0 mở DOCX hai bảng. Microsoft Excel 16.0 mở trực tiếp XLSX xuất từ ứng dụng, đọc mã có số 0 đầu và nhận Excel Table.
- Smoke test bản portable kiểm tra giao diện, OCR, DOCX, XLSX và PDF tìm kiếm sau khi di chuyển vào đường dẫn có dấu tiếng Việt, với PATH chỉ chứa thư mục hệ thống. Kiểm thử trên máy Windows 10/11 sạch và trên bộ dữ liệu nghiệp vụ là điều kiện còn lại cho phát hành sản xuất.

## Các bước nghiệm thu

1. Chạy Pytest trên tài liệu tổng hợp, kiểm tra tệp nguồn, dữ liệu định danh, cấu trúc Office, xử lý vùng che và tìm kiếm PDF.
2. Chạy EXE ở đường dẫn có dấu cách và thư mục làm việc khác. Kiểm tra mọi màn hình bằng smoke test.
3. Trong Windows 10 và 11 sạch, ngắt mạng và bỏ Python khỏi PATH. Mở bản scan và xuất DOCX, XLSX cùng PDF tìm kiếm. Mở DOCX và XLSX bằng Microsoft Office. Đổi tên thư mục ứng dụng và lặp lại.
4. Tính CER, WER và độ chính xác theo ô trên bộ dữ liệu tiếng Việt được phép sử dụng, phân theo chất lượng scan và loại bảng.

| Thành phần | Giấy phép hoặc điều kiện |
| --- | --- |
| PyMuPDF / MuPDF | AGPLv3 hoặc giấy phép thương mại từ Artifex |
| PySide6, Shiboken, Qt | LGPLv3/GPL hoặc thương mại tùy mô-đun |
| PyInstaller | Ngoại lệ phân phối bootloader GPL. Một số phần dùng Apache 2.0 |
| Tesseract và tessdata_fast | Apache 2.0. DLL của bản build Windows có notice riêng |
| NumPy, Pillow, OpenCV, lxml | Giấy phép wheel và thư viện native trong thư mục licenses |
| python-docx, openpyxl và dependency | Giấy phép trong metadata từng wheel |
| Python | PSF và thông báo bên thứ ba kèm runtime |

Trước khi phân phối, xác nhận giấy phép MuPDF, nghĩa vụ Qt và notice tương ứng với Python runtime cùng toàn bộ DLL Tesseract. Script thu thập notice có sẵn từ wheel và thư mục Tesseract đầu vào.
