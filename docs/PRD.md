# Yêu cầu sản phẩm

Document Converter Pro phục vụ nhân viên xử lý PDF và ảnh tài liệu tiếng Việt trên Windows 10/11. Luồng chính gồm mở tài liệu, chọn trang hoặc vùng, nhận dạng cục bộ, đối chiếu kết quả và xuất bản sao.

| Giai đoạn | Kết quả nghiệm thu |
| --- | --- |
| 1 | Kiến trúc, thiết kế giao diện, kế hoạch kiểm thử và cấu trúc mã nguồn |
| 2 | Xuất DOCX/XLSX từ PDF văn bản hoặc scan, OCR Việt/Anh, chỉnh ảnh, kiểm tra và sửa kết quả trước khi xuất |
| 3 | Bộ công cụ PDF, chuyển ảnh, PDF tìm kiếm, xử lý hàng loạt và báo cáo |
| 4 | Mẫu trích xuất, cấu hình OCR lưu cục bộ, đánh giá hiệu năng, xác định giao diện tích hợp Investigation Manager |
| 5 | Đánh giá độ chính xác trên bộ tài liệu có đáp án, nghiệm thu Office và Windows sạch ngoại tuyến, kiểm kê giấy phép và phát hành portable |

## Điều kiện nghiệm thu

- Tệp nguồn giữ nguyên byte. Mọi đầu ra dùng tên mới. Hủy tác vụ trước khi công bố phải dọn đầu ra đang ghi.
- Số trang và thứ tự trang theo lựa chọn của người dùng. Ô trống để trống. Mã số giữ nguyên số 0 đầu chuỗi. Mọi dấu hiệu độ tin cậy chỉ phục vụ đối chiếu.
- Văn bản và dữ liệu ô có thể sửa trước khi xuất. Chế độ bố cục dùng mỗi trang như một ảnh để giữ hình thức tài liệu. Chế độ chỉnh sửa dùng đoạn văn và bảng Word.
- Phần mềm chạy khi mạng bị chặn sau khi đã chuẩn bị model. Nhật ký mặc định tắt. SQLite chỉ lưu cấu hình, mẫu và dữ liệu quản lý tác vụ.
- Bộ kiểm thử dùng tài liệu tổng hợp. Ghi CER, WER và số ô đúng trên tổng số ô có đáp án trước khi báo cáo chất lượng.

## Giới hạn cần xác nhận khi phát hành

Tài liệu nhiều cột, bảng không viền, phối cảnh phức tạp, ảnh mờ và bản viết tay cần đối chiếu thủ công. PDF/A, GPU, xử lý bảng gộp xuyên trang theo ngữ nghĩa và tích hợp Investigation Manager cần phạm vi kiểm thử riêng. Giữ bố cục chỉnh sửa được ở mức phần tử cần bộ dựng tài liệu riêng.

## Thứ tự cập nhật sau MVP

1. Mở rộng bộ tài liệu Việt có đáp án, ưu tiên bản scan mờ, biểu mẫu nhiều cột và bảng hành chính nhiều trang. Đo CER, WER, tỷ lệ khớp ô và lỗi mất trang, hàng, cột.
2. Dựa trên các ca sai để cải thiện thứ tự đọc, bảng không viền, ô gộp và nối bảng qua trang. Đối chiếu lại dữ liệu định danh và bản ghi lặp sau khi xuất XLSX.
3. Cải thiện trình kiểm tra OCR, ưu tiên đồng bộ vùng khi có tiền xử lý ảnh, đánh dấu ô cần xem lại và kiểm thử các thao tác sửa bảng, hoàn tác và xuất kết quả.
4. Kiểm thử tệp lớn, mức dùng RAM, tạm dừng và hủy hàng đợi, quyền truy cập tệp xuất và chạy ngoại tuyến. Kiểm tra hồi quy Word/Excel trên các ca đã sửa.
5. Xác định phạm vi tích hợp Investigation Manager, PDF/A và GPU theo nhu cầu. Chỉ chạy quy trình đóng gói khi người dùng yêu cầu.
