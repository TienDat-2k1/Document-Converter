# Changelog

## V2 · Chất lượng đầu ra

- Sửa lỗi bảng scan nhiều cột bị xoay và lệch phối cảnh. Dựng lưới theo đường kẻ, chọn chiều đọc theo mẫu ô và OCR theo vị trí ô. Excel giữ định danh dạng văn bản và bỏ suy đoán tiêu đề khi kết quả nhận dạng yếu.
- Tăng độ phân giải ảnh xem trước, thêm xoay góc nhìn, vừa chiều ngang và mức zoom 100%. Tọa độ OCR và vùng chọn vẫn đối chiếu với tài liệu nguồn.
- Phân tích PDF theo trang và vùng. Giữ chữ vector trong PDF hỗn hợp và OCR phần ảnh.
- OCR High Accuracy/Forensic, thử nhận dạng lại vùng khó, giữ tọa độ và kết quả OCR gốc để đối chiếu.
- Original Layout, Clean Data và Audit trong Excel. Layout Fidelity và Hybrid trong Word với nội dung chỉnh sửa được.
- Kiểm định đầu ra trước khi công bố, báo cáo lỗi theo vùng, xác nhận và OCR lại trong trình kiểm tra.
- Bộ benchmark giả lập và kiểm thử hồi quy cho dữ liệu, bảng, bố cục, tính toàn vẹn tệp và trạng thái xác nhận.

## 0.1.0 · 2026-12-16

- Giao diện PySide6 Việt/Anh, giao diện sáng/tối, xem trước tài liệu và xử lý trong worker.
- OCR Tesseract cục bộ, tiền xử lý ảnh, đối chiếu vùng và chỉnh sửa văn bản/bảng trước khi xuất.
- DOCX có chế độ chỉnh sửa hoặc ảnh trang. XLSX giữ mã số ở dạng Text và hỗ trợ nhiều chế độ Sheet. Có CSV và TXT.
- Công cụ PDF, chuyển đổi ảnh, PDF tìm kiếm được, hàng đợi xử lý hàng loạt và mẫu trích xuất lưu cục bộ.
- Script thiết lập và build portable, fixture tổng hợp, Pytest và smoke test.
