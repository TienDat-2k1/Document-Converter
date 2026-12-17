# PDF Toolkit · Báo cáo chức năng và nghiệm thu

Trong **Công cụ PDF**, chọn nguồn và công cụ, sau đó nhấn **Kiểm tra trước khi xuất**. Cửa sổ đối chiếu hiển thị tài liệu gốc cạnh bản đã xử lý. Có thể kiểm tra từng tệp, thứ tự trang và dung lượng, quay lại chỉnh sửa hoặc lưu bản đang xem. Nếu trùng tên, ứng dụng thêm hậu tố như `(2)`.

## Kết quả rà soát

| Phạm vi | Trước khi sửa | Kết quả triển khai |
| --- | --- | --- |
| PDF Engine, phạm vi trang, xem trước, xuất tệp | Đã có xác thực mật khẩu, chọn khoảng, worker, cache ảnh, staging và cấp tên riêng | Dùng lại các thành phần này. Bổ sung kiểm tra nguồn, chọn chẵn/lẻ/toàn bộ và xác nhận bản xuất |
| Gộp, tách, trích, xóa, xoay, đổi thứ tự | Có trong dropdown. Tách từng trang bỏ liên kết và chú thích. Nhiều thao tác dựng lại toàn bộ cấu trúc trang | Sửa tài liệu trong bộ nhớ rồi ghi bản mới. Kiểm tra bookmark, liên kết, chú thích và biểu mẫu. Khi tách một khoảng liên tiếp, sao chép cả khoảng trong một lần |
| Cắt lề, đánh số, dấu chữ | Có chức năng cơ bản. Thiếu tùy chỉnh số trang và kiểm tra vị trí trên trang đã xoay | Ánh xạ vùng theo hướng trang hiển thị. Bổ sung vị trí, cỡ chữ, số bắt đầu và mẫu số trang |
| Nén và redaction | Có nén cấu trúc và dựng bản che bằng ảnh đã kiểm tra. Chưa có hồ sơ nén ảnh hoặc đối chiếu dung lượng | Ba mức nén, tỷ lệ giảm, cảnh báo chất lượng. Giữ bước xác minh riêng cho redaction |
| Công cụ còn thiếu | Lưới chỉnh sửa nhiều bước, chèn/sao chép trang, đổi khổ, quản lý quyền và metadata, so sánh, đề xuất trang trắng/trùng | Đã tích hợp các công cụ vào giao diện Việt/Anh. Từ Toolkit có thể mở luồng tạo PDF có thể tìm kiếm với nguồn đang chọn |
| Kiểm thử hồi quy | 58 ca hiện có đạt trước khi sửa | Bổ sung 16 ca Toolkit và giao diện Qt |

## Chức năng bàn giao

| Nhóm | Chức năng |
| --- | --- |
| Tổ chức trang | Gộp theo thứ tự danh sách có nút Lên/Xuống. Tách từng trang, từng khoảng hoặc mỗi N trang. Trích, xóa, xoay 90/180/270°, đảo thứ tự và nhập thứ tự mới |
| Lưới trang | Thumbnail tải theo vùng đang nhìn, chọn nhiều bằng Ctrl/Shift, chẵn/lẻ/toàn bộ, kéo thả, sao chép, chèn trang trắng A4 hoặc trang từ PDF khác. Có thu phóng, nhấp đúp xem chi tiết, số mới và số gốc, hoàn tác/làm lại tối đa 50 bước |
| Chỉnh sửa | Cắt lề theo vùng. Đổi khổ A4/A3/Letter hoặc kích thước tùy chỉnh theo point. Đánh số theo phạm vi với mẫu `{n}` và `{total}`. Thêm header/footer, dấu chữ hoặc ảnh PNG/JPEG |
| Nén và tối ưu | Chất lượng cao giữ ảnh gốc. Cân bằng và dung lượng thấp nén lại ảnh. Trang trắng và trang trùng được chọn sẵn trong lưới để người dùng kiểm tra trước khi nhấn Xóa |
| Bảo mật | AES-256, mật khẩu mở và mật khẩu chủ sở hữu, quyền in/sao chép/chỉnh sửa. Gỡ khóa bằng mật khẩu hợp lệ. Kiểm tra mã hóa, xem metadata và XMP, xóa từng trường. Cảnh báo dấu hiệu chữ ký trước khi sửa |
| Tiện ích | Thông tin, số trang, khổ trang và dung lượng ra JSON. So sánh hai PDF theo văn bản hoặc ảnh từng trang. Trích lớp chữ UTF-8 hoặc ảnh nhúng. Chuyển sang luồng OCR ngoại tuyến |

Có thể áp dụng cùng cấu hình cho nhiều PDF khi xoay, tách, trích, đổi khổ, đánh số, đóng dấu, nén, quản lý mật khẩu hoặc xuất thông tin. Lô có lỗi được thu hồi trước khi công bố. So sánh dùng hai tệp. Lưới trang bắt đầu với một tài liệu và nhận thêm trang qua **Chèn sau**. Cắt lề và redaction dùng một nguồn mỗi lần để vùng chọn gắn với đúng tài liệu.

## Thay đổi mã nguồn

- `app/services/pdf_plan.py` giữ định danh trang nguồn, phạm vi, thứ tự và nhóm tệp đầu ra.
- `app/engines/pdf_edits.py` xử lý khổ giấy, lớp chữ/hình, metadata và quyền. `app/engines/pdf_inspection.py` đọc thuộc tính, phát hiện dấu hiệu chữ ký, tìm trang và so sánh.
- `app/services/toolkit.py` ghi và mở lại PDF để kiểm tra số trang. Bản bảo vệ được kiểm tra mật khẩu và các bit quyền chính. `app/services/pdf_export.py` giữ tệp đã kiểm tra cho đến khi người dùng xác nhận.
- `app/ui/pdf_tools.py`, `pdf_organizer.py` và `pdf_workflow.py` điều phối các nhóm công cụ, lưới trang và duyệt bản xuất. Giao diện dùng lại Worker, DocumentPreview, cache raster và cửa sổ đối chiếu Results.
- PyMuPDF sẵn có đáp ứng thao tác trang, mã hóa, render và nén ảnh. Pillow xử lý và kiểm tra điểm ảnh cho redaction. Toolkit chạy bằng các thư viện cục bộ hiện có, không phát sinh yêu cầu cài pikepdf, pypdf hoặc model mới.

## Nghiệm thu

**74/74 kiểm thử đạt** trên Windows, Qt offscreen. Lượt chạy lại toàn bộ với kết nối socket ra ngoài bị chặn trong tiến trình Python đạt **74/74 trong 98,54 giây**. Smoke test `main.py --smoke-test` đã mở các màn hình, chạy OCR cục bộ và kiểm tra đầu ra Word, Excel, PDF có thể tìm kiếm.

| Tình huống | Kết quả quan sát |
| --- | --- |
| PDF native, nhiều khổ, trang xoay | Đúng nội dung và thứ tự sau tách/gộp/chèn. Bản sao xoay độc lập. Ảnh của vùng cắt trên trang xoay khớp ảnh nguồn. Đổi khổ giữ chữ, trường biểu mẫu và liên kết URI trong mẫu thử |
| PDF scan có lớp chữ, 351 trang | Mở lại đủ 351 trang ở cả ba mức nén. Tìm được chữ trên trang scan và trang cuối |
| Mật khẩu và dữ liệu nhạy cảm | Từ chối mật khẩu sai, xác minh quyền sau mã hóa, mở bản gỡ khóa, xóa riêng tác giả và XMP. Mở lại redaction để kiểm tra lớp chữ, ảnh, liên kết, chú thích và điểm ảnh đen trong vùng che |
| Giao diện và lô | Kiểm tra chọn Ctrl/Shift, di chuyển nhóm trang, sao chép, Undo/Redo, quay lại từ bản xem trước và nút xuất. Hủy giữa lúc tách dọn tệp tạm. Hai nguồn trùng tên, lỗi ở tệp thứ hai và tên đích đã tồn tại đều có ca kiểm thử |
| Tải lớn bổ sung | PDF tổng hợp 1.000 trang, 120.353.051 byte, gồm 10 trang chứa ảnh RGB. Xoay trang đầu/cuối rồi kiểm tra chữ, ảnh và góc xoay trên cả 1.000 trang mất 3,76 giây trên máy thử. SHA-256 của nguồn giữ nguyên |

Mẫu nén 351 trang có dung lượng đầu vào **12.272.244 byte**. Kết quả một lần chạy như sau.

| Chế độ | Dung lượng đầu ra | Mức giảm |
| --- | ---: | ---: |
| Chất lượng cao | 5.870.214 byte | 52,2% |
| Cân bằng | 2.315.868 byte | 81,1% |
| Dung lượng thấp | 339.223 byte | 97,2% |

## Giới hạn kỹ thuật

- Redaction dựng toàn bộ bản xuất từ ảnh 200 dpi và kiểm tra vùng che chỉ còn điểm ảnh đen. Bản này mất lớp chữ, bookmark, biểu mẫu, liên kết, chú thích và metadata. Cắt lề chỉ thay đổi vùng hiển thị.
- Phát hiện trắng/trùng và so sánh hình ảnh dùng ảnh render có cạnh dài tối đa 1.000 px. Chi tiết nhỏ hoặc nội dung ẩn có thể cho cùng hình ảnh. So sánh văn bản đánh dấu các trang thiếu lớp chữ. So sánh theo vị trí có thể báo khác biệt trên nhiều trang sau một trang chèn.
- Tách hoặc ghép có thể bỏ cấu trúc bookmark phức tạp, thuộc tính cấp tài liệu và tệp đính kèm của PDF phụ. Liên kết nội bộ cần đích còn tồn tại. Khi đổi khổ, chú thích trở thành nội dung in. Cần đối chiếu tọa độ đích và biểu mẫu phức tạp.
- Cảnh báo chữ ký dựa vào trường hoặc cờ chữ ký. Nghiệm thu dùng trường chữ ký tổng hợp. Việc xác thực chuỗi chứng thư nằm ngoài chức năng này.
- Mỗi lô dùng chung một mật khẩu nguồn. Khi thao tác tạo bản xuất không mã hóa từ nguồn mã hóa, giao diện yêu cầu xác nhận. Quyền in, sao chép và chỉnh sửa phụ thuộc trình đọc PDF thực thi.
- Hủy có hiệu lực giữa các trang, tệp và bước xử lý. Trong lúc thư viện nén ảnh hoặc lưu PDF, worker chờ lời gọi native trả về. Mức dùng RAM phụ thuộc tài nguyên nhúng và số trang.
- Phạm vi nghiệm thu là ứng dụng chạy từ mã nguồn, trên tài liệu tổng hợp. Bản EXE dùng quy trình phát hành riêng của repository.
