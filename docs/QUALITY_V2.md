# Kiểm định chất lượng đầu ra V2

## Audit và thay đổi

| Mức | Phát hiện trước V2 | Xử lý và kiểm thử |
| --- | --- | --- |
| Critical | PDF hỗn hợp có bảng vector có thể bỏ toàn bộ vùng scan. Khi OCR cả trang, lớp chữ gốc có thể bị thay bằng kết quả OCR. | Giữ chữ và bảng vector, OCR vùng ảnh, ánh xạ hộp về tọa độ trang và khử trùng ở vùng chồng lấn. Kiểm thử cả DOCX/XLSX gián tiếp qua mô hình trang và PDF tìm kiếm so sánh pixel với trang nguồn. |
| Critical | Tệp Word/Excel có thể được công bố trước khi phát hiện lỗi tuần tự hóa hoặc ô công thức. | Đọc lại trong staging, đối chiếu chữ, kích thước, kiểu ô và dữ liệu. Hủy công bố nếu sai. Kiểm thử cố ý chèn công thức vào tệp đầu ra. |
| High | Lưới không viền mất hàng khi ô trống, văn bản nhiều dòng trong ô bị dồn, và vùng gộp bất hợp lệ có thể xóa dữ liệu. | Khôi phục ô trống khi có hai mốc hàng tương thích, giữ ngắt dòng, kiểm tra vùng gộp hợp lệ và giữ bản ghi lặp. Nối tiếp trang khi vị trí cột và kiểu dữ liệu xác nhận đủ mạnh. |
| High | Kết quả OCR thiếu nguồn gốc hoặc bị xem như đã xác minh sau khi chỉnh sửa. | Lưu tọa độ và OCR trước khi nhận dạng lại từng ô, cung cấp các trạng thái riêng, khóa xác minh sau khi sửa và ghi Audit XLSX khi chọn. |
| High | Word chỉ dùng kiểu mặc định hoặc chèn ảnh nguyên trang. | Giữ các chế độ Word chỉnh sửa được với font, lề đoạn, hướng và kích thước giấy, đậm, nghiêng, gạch chân khi PDF cung cấp. Chế độ ảnh đối chiếu vẫn khả dụng riêng. |
| High | High Accuracy chỉ tăng DPI. | Thêm DPI thích ứng, OCR lớp hai cho dòng và ô có căn cứ, so sánh biến thể tonal, ghi cảnh báo bất đồng. Số và định danh đang có được giữ khi một ứng viên khác không chắc chắn. |
| Medium | Thứ tự đọc hai cột và tọa độ ô khó đối chiếu khi ảnh đã tiền xử lý. | Khôi phục thứ tự khi nhận diện được khoảng tách ổn định. Hiển thị tọa độ trong hệ ảnh OCR cho scan đã biến đổi, dùng tọa độ PDF cho trang native và hỗn hợp. |
| Medium | Review mất dấu nội dung gốc khi thực hiện cập nhật nhỏ. | Thao tác OCR lại theo ô, vùng, hàng, cột và văn bản được xem trước để xác nhận. Có thể lưu/nạp phiên JSON cục bộ, kèm lịch sử chỉnh sửa nếu người dùng bật. |
| Low | Kiểu Excel chưa tối ưu cho nhiều dòng và lọc. | Thêm Original Layout, Clean Data, Audit Mode, điều chỉnh kích thước và giữ số tiền, ngày, mã định danh theo ngữ nghĩa cột. |

## Engine cục bộ

Tesseract hiện là engine có model Việt/Anh sẵn trong workspace. Benchmark chạy trước/sau với cùng model và dữ liệu. App không tải model khi chạy. Forensic Review giữ kết quả ban đầu khi các biến thể OCR bất đồng, ghi trạng thái kiểm tra và hỗ trợ xác nhận thủ công.

| Ứng viên | Vai trò nghiên cứu | Trạng thái |
| --- | --- | --- |
| Tesseract | OCR Việt/Anh CPU và OCR từng vùng | Đã benchmark với cùng model trước/sau |
| PaddleOCR và PP-StructureV3 | OCR đa ngôn ngữ, layout và cấu trúc bảng | Đã đo PP-OCRv5 Latin qua RapidOCR/ONNX. PP-StructureV3 chưa được đo độc lập. |
| RapidOCR và ONNX Runtime | OCR nhẹ trên CPU. ONNX Runtime là backend suy luận. | Đã chạy RapidOCR 3.10.0, ONNX Runtime 1.28.0 và PP-OCRv5 Latin CPU trên cùng bộ dữ liệu. Dùng lại Tesseract OSD để xoay trang ở cả hai phép đo. |
| Docling | Layout và bảng với OCR adapter có thể thay | Đã rà soát yêu cầu prefetch model và cấu hình offline. Cần benchmark thực tế. |

Tài liệu kỹ thuật [PaddleOCR PP-StructureV3](https://www.paddleocr.ai/v3.3.2/en/version3.x/pipeline_usage/PP-StructureV3.html), [Docling offline](https://docling-project.github.io/docling/faq/), [Docling và RapidOCR](https://docling-project.github.io/docling/getting_started/installation/) và [kiểu chữ PyMuPDF](https://pymupdf.readthedocs.io/en/latest/classes/textpage.html).

## Chạy lại benchmark

Chạy `python -m scripts.benchmark_quality --output quality.json` với interpreter `.venv`. Driver tạo tài liệu giả lập, xóa chúng khi kết thúc và ghi chỉ số tổng hợp. Thời gian thực bao gồm Tesseract. Giờ CPU và RAM đỉnh trong báo cáo chỉ đo tiến trình Python. Bản hiện tại dùng CPU.

Kết quả bao gồm CER/WER, ô khớp chính xác, định danh và số tiền, hồ sơ hàng/cột, số vùng gộp và độ bao phủ trang. Kiểm tra Word đo cấu trúc OpenXML, khả năng chỉnh sửa và kiểu chữ trên fixture. Các giới hạn còn lại gồm chữ viết tay, tài liệu có con dấu thật, layout Word phức tạp với ngắt cột/header/footer gốc, và kiểm thử GPU.

## Kết quả trên bộ giả lập

Windows 11, Intel Core i5-1345U, 12 luồng logic. 11 ca, 12 trang và 48 ô bảng. Thời gian và RAM là số đo của từng lượt chạy trên cùng máy, không dùng làm cam kết hiệu năng. RAM đỉnh đo riêng tiến trình Python, nên bao gồm ONNX chạy trong tiến trình và không bao gồm tiến trình con Tesseract. Quy trình PP-OCR dùng trọng số Latin Mobile của Paddle qua RapidOCR, không dùng pipeline PP-StructureV3.

| Chỉ số | Tesseract trước V2 | Tesseract V2 | PP-OCRv5 Latin qua RapidOCR |
| --- | ---: | ---: | ---: |
| CER, PDF hỗn hợp có bảng vector | 100% | 0,53% | 14,97% |
| CER, scan 150 DPI | 1,07% | 0,00% | 16,04% |
| CER, ảnh xoay | 2,14% | 1,07% | 15,51% |
| CER, ảnh nén chất lượng thấp | 1,60% | 1,60% | 15,51% |
| Ô bảng khớp chính xác | 48/48 | 48/48 | 45/48 |
| Định danh và số tiền khớp chính xác | 20/20 | 20/20 | 20/20 |
| Trang đã xử lý | 12/12 | 12/12 | 12/12 |
| Thời gian xử lý 11 ca | 14,03 giây | 13,42 giây | 28,47 giây |
| RAM đỉnh tiến trình Python | 261 MiB | 265 MiB | 779 MiB |

Bản V2 thử DPI thấp ở ca scan bảng và ban đầu giảm từ 9/9 xuống 8/9 ô. Quy tắc giữ DPI danh định khi phát hiện lưới kẻ đưa kết quả về 9/9, với thời gian riêng ca này tăng từ 2,43 lên 3,25 giây. Tesseract tiếp tục là engine mặc định theo kết quả trên bộ mẫu này. Kết quả từng ca [baseline](benchmarks/tesseract-before.json), [Tesseract V2](benchmarks/tesseract-v2.json) và [RapidOCR Latin](benchmarks/rapidocr-latin.json).

20 bài Pytest và smoke test `main.py` đạt. Excel 16.0 mở XLSX Audit V2 và giữ được định danh `0000123`. DOCX V2 đã được đọc lại và kiểm tra hình học/kiểu chữ bằng thư viện Word. Lượt render tự động trong Microsoft Word không trả kết quả trong thời gian kiểm thử, nên chưa có số liệu so sánh ảnh trang PDF/DOCX.

## Dữ liệu rà soát

Tệp `.quality.json` chỉ gồm mã lỗi, trang và vị trí trong bảng. Audit XLSX và phiên JSON có thể chứa dữ liệu tài liệu cùng nội dung gốc và nội dung đã chỉnh sửa. Chỉ tạo phiên JSON khi người dùng chọn Lưu phiên. Từ điển gợi ý cục bộ dùng `config/ocr-dictionary.txt` UTF-8, mỗi dòng một mục.
