# Kiến trúc và giao diện

`main.py` khởi động Qt Widgets. `app/ui` quản lý biểu mẫu, bản xem trước và chỉnh sửa. `app/workers` chuyển công việc sang một worker tuyến tính. `app/services` điều phối mở nguồn, phân tích từng trang, xuất và công bố tệp. `app/core` chứa các kiểu miền và quy tắc chọn trang. Adapter trong `app/engines` xử lý PDF, ảnh, OCR và bảng. `app/exporters` ghi định dạng đầu ra. `app/database` lưu cấu hình và trạng thái SQLite.

## Quyết định kỹ thuật

- PyMuPDF đọc, render, nhận dạng bảng vector và sửa PDF. Toàn bộ lệnh PDF và OCR chạy tuần tự trong một worker vì các API MuPDF không hỗ trợ gọi song song từ nhiều luồng.
- Adapter Tesseract CLI cho phép lấy tọa độ và độ tin cậy TSV, dùng CPU và model cục bộ. PyMuPDF tích hợp Tesseract là phương án OCR cục bộ khi thiếu CLI, với tọa độ từ lớp chữ và độ tin cậy chưa xác định. OpenCV xử lý ảnh và phát hiện lưới bảng scan.
- DOCX dùng python-docx, XLSX dùng openpyxl, CSV dùng thư viện chuẩn. Chuỗi Excel được ghi kiểu Text ngay cả khi bắt đầu bằng dấu bằng.
- Kết quả ghi vào tệp staging cạnh thư mục đích và chỉ công bố khi hoàn tất. Bộ xử lý kiểm tra đĩa, cấp tên mới và dọn tệp staging. GUI không ghi nội dung OCR, mật khẩu hoặc đường dẫn nguồn vào SQLite.
- PyInstaller dạng thư mục được chọn để gom Qt, MuPDF và OpenCV bằng hook hiện có. Nuitka cần toolchain C và thêm thời gian cấu hình. Model, mẫu, cấu hình và dữ liệu dùng đường dẫn cạnh launcher.

## Thiết kế giao diện

Thanh điều hướng bên trái, vùng làm việc ở giữa và thanh tiến độ ở cuối. Các biểu mẫu dùng chung thao tác chọn hoặc kéo thả nguồn, chọn thư mục đích và chạy. OCR Studio mở trình đối chiếu hai cột với ảnh trái, văn bản hoặc bảng phải. Chọn dữ liệu làm nổi vùng tương ứng. Lịch sử chỉ hiển thị metadata khi người dùng bật lưu.

Segoe UI, teal #0F766E, xanh #2563EB, nền #F8FAFC, chữ #1E293B. Màu trạng thái là #16A34A, #F59E0B và #DC2626. Dùng Qt DPI scaling, nhãn tiếng Việt và tiếng Anh, chế độ sáng/tối.

## Phát hành

PyMuPDF có lựa chọn AGPLv3 hoặc thương mại. PySide6 có LGPL/GPL hoặc thương mại. Tesseract và model chính thức dùng Apache 2.0. Kiểm kê cả thư viện native, wheel bắc cầu và notice đi kèm trước khi phân phối. Tài liệu nhà cung cấp [PyMuPDF](https://pymupdf.io/licensing), [Qt](https://doc.qt.io/qtforpython-6/commercial/index.html), [Tesseract](https://tesseract-ocr.github.io/tessdoc/) và [PyInstaller](https://www.pyinstaller.org/en/stable/license.html).
