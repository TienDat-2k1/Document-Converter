# Document Converter Pro

Ứng dụng desktop Windows 10/11 x64 để chuyển đổi và số hóa PDF, ảnh tiếng Việt và tiếng Anh. OCR và xử lý tài liệu chạy cục bộ trên CPU.

## Chạy bản portable

Mở **DocumentConverterPro.exe** trong thư mục `dist/DocumentConverterPro`. Giữ EXE cùng thư mục `_internal` và `models`. Có thể di chuyển cả thư mục đến một vị trí có quyền ghi. Thư mục đi cùng EXE lưu model, mẫu JSON, SQLite, tệp tạm và kết quả. Khi nâng cấp, giữ thư mục `data` và các mẫu tự tạo trong `templates`.

## Sử dụng

- **PDF sang Word** có Editable, Layout Fidelity và Hybrid cho tài liệu chỉnh sửa được. Chế độ Ảnh đối chiếu chèn ảnh trang theo khổ giấy, lề và độ phân giải đã chọn. Mục chọn trang nhận danh sách như `1,3-5`.
- Với bản scan có dấu đỏ, chọn **Mực dấu đỏ** trong thiết lập Word để tự động tách dấu hoặc vẽ lại vùng dấu trên từng trang. **Giữ hình dấu trong Word** xuất phần mực màu thành ảnh. Trong cửa sổ kết quả, chọn **Bố cục in thực tế** để mở bản render bằng Word hoặc LibreOffice cục bộ và đối chiếu từng trang với nguồn.
- **PDF sang Excel** xuất XLSX hoặc CSV. Original Layout và Audit Mode tự kẻ viền ô, kể cả ô trống trong bảng, và giữ các ô gộp đã xác nhận cấu trúc. Clean Data xuất dữ liệu dạng phẳng. Audit ghi nguồn, tọa độ và trạng thái của ô. Có thể nhóm theo tiêu đề hoặc theo bố cục bảng tiếp trang tương thích. Khi mở CSV bằng Excel, dùng chức năng nhập dữ liệu và đặt kiểu Text cho mã định danh. XLSX lưu định danh ở kiểu Text.
- **Báo cáo chất lượng** là tệp tùy chọn. Bật **Lưu thêm báo cáo chất lượng (.quality.json)** khi cần lưu mã cảnh báo OCR và vị trí cần đối chiếu. Ứng dụng vẫn kiểm tra tệp xuất và hiển thị trạng thái chất lượng khi tùy chọn này tắt.
- **OCR Studio** hỗ trợ tiền xử lý, xem vùng nguồn, chỉnh sửa và xác nhận ô. Chọn **Nhận dạng lại** để so sánh ứng viên trước khi áp dụng. Forensic Review lưu kết quả ban đầu và xuất báo cáo đối chiếu. Mỗi phiên kiểm tra mở tối đa 100 trang.
- **Xem trước / chọn vùng** hiển thị thumbnail bên trái. Chọn thumbnail, bấm nút chuyển trang hoặc nhập số trang. Dùng **Ctrl + con lăn** để phóng to tại con trỏ, kéo bằng nút giữa để di chuyển, hoặc bấm **Vừa trang**, **Vừa chiều rộng** và **Kích thước thực**. Bấm **F11** để bật hoặc thoát toàn màn hình. PDF được render lại theo vùng đang nhìn khi phóng lớn.
- **Chọn vùng OCR** bằng cách bật **Vẽ / sửa vùng** và kéo trên trang. Kéo bên trong vùng để di chuyển hoặc dùng một trong tám điểm trên viền để đổi kích thước. Nút **Thêm vùng** cho phép vẽ chồng, ví dụ đặt một vùng **Bỏ qua** bên trong vùng **Bảng biểu**. **Sao chép sang các trang** áp dụng bố cục cho dải như `2,4-7`. **Lưu mẫu** và **Nạp mẫu** dùng tệp JSON trên máy.
- **Chỉ xử lý vùng đã chọn** giới hạn OCR và xuất ở các vùng **Văn bản**, **Bảng biểu** và **Hình ảnh**, sau khi trừ phần **Bỏ qua**. Xoay trang trong trình chọn vùng để chỉ định chiều OCR cho trang scan. Trong màn hình kiểm tra, chọn từng vùng để sửa, bấm **OCR lại vùng này** khi cần hoặc **Đối chiếu trang gốc** để tìm vùng trên trang nguồn. Word và Excel hỗ trợ cả ba loại nội dung.
- **Bảng scan có nhiều cột** được dựng lưới từ đường kẻ trước khi OCR theo ô. Nếu chiều tự động chưa phù hợp, đặt **Chiều ảnh scan khi OCR** trong màn hình chuyển đổi. Nút **Kiểm tra trước khi xuất** cho phép đối chiếu ô với ảnh đã căn chỉnh.
- **Tối ưu bảng scan** bật sẵn. Khi gặp scan có lưới và độ phân giải nguồn thấp, ứng dụng có thể giảm DPI yêu cầu xuống 300, tách đường kẻ rồi thử lại từng ô khó đọc. Tắt tùy chọn nếu muốn áp dụng cấu hình lọc thủ công cho cả bảng. Chọn **Gộp theo tiêu đề**, **Bỏ tiêu đề lặp ở trang kế tiếp** và **Thêm số trang nguồn** để tạo bảng thống kê nhiều trang.
- Trong thẻ **Bảng** của màn hình kiểm tra, chọn ô rồi nhấn **Phóng to ô**. Chọn **Kéo đường biên** để chỉnh vị trí đường kẻ. Có thể thêm đường ngang, đường dọc hoặc xóa đường phân chia trong lưới đều sau khi tách các ô gộp. Nội dung đã sửa được giữ khi thay đổi biên. Kiểm tra và nhận dạng lại những ô bị ảnh hưởng.
- **Debug Pipeline** mặc định tắt. Khi bật, thư mục kết quả chứa ảnh nguồn, ảnh căn chỉnh, ảnh đầu vào OCR, hộp tọa độ và kết quả đọc. Với bảng scan đã tách ô, có thêm mặt nạ đường kẻ, ảnh từng ô và các lần đọc thô. Những tệp này chứa nội dung tài liệu. Tùy chọn **Lưu thêm báo cáo chất lượng (.quality.json)** độc lập và mặc định tắt.
- **Cột COD** nhận dấu phẩy làm dấu nhóm hàng nghìn khi từng nhóm sau dấu phẩy có đúng ba chữ số. Các cột tiền khác tiếp tục dùng quy tắc số tiếng Việt đã có.
- **Công cụ PDF** có năm nhóm chức năng. Dùng **Lưới trang** để kéo thả, xoay, sao chép hoặc chèn trang qua nhiều bước rồi đối chiếu bản xuất với nguồn. **Nén PDF** hiển thị số byte trước và sau. **Bảo mật** hỗ trợ mật khẩu mở, quyền in/sao chép/chỉnh sửa, metadata và che thông tin. **Kiểm tra trước khi xuất** cho phép quay lại chỉnh sửa hoặc lưu bản đã xem với tên riêng. [Báo cáo chức năng, kiểm thử và giới hạn PDF Toolkit](docs/PDF_TOOLKIT.md).
- **Chuyển đổi ảnh** xuất từng trang PNG/JPG/TIFF hoặc gom ảnh thành PDF. Cũng có thể OCR ảnh ra Word, Excel hoặc TXT.
- **PDF tìm kiếm được** thêm lớp văn bản tiếng Việt/Anh vào trang scan và giữ ảnh đã nhúng trong PDF nguồn. DPI đã chọn dùng để render dữ liệu OCR. Với trang có lớp chữ nhưng cần OCR lại cả ảnh, bật OCR cả trang có chữ.
- **Xử lý hàng loạt** tiếp tục sau lỗi riêng từng tệp, xuất báo cáo CSV vào thư mục đích. Tạm dừng hoặc hủy tại điểm kiểm tra giữa trang hoặc tệp. Tiến trình Tesseract CLI có thể hủy trong khi nhận dạng.
- **Mẫu trích xuất** dùng tên trường, trang/vùng tùy chọn và regex. Nhóm bắt thứ nhất được xuất nếu có. JSON ghi `null` khi trường không có kết quả. Mẫu đã lưu có bản JSON trong `templates/`.
- **Cài đặt** cho phép bật tối, đổi ngôn ngữ, bật hoặc xóa lịch sử. Lịch sử mặc định tắt, SQLite lưu metadata tác vụ và cấu hình. Tệp nguồn được mở để đọc, đầu ra dùng tên duy nhất và vùng staging được dọn khi hoàn thành hoặc hủy.

## Phát triển và đóng gói

Cài Python 3.13 x64 và chuẩn bị thư mục Tesseract Windows 5.x với EXE, DLL và font PDF đi cùng. Script setup truy cập mạng vào lúc thiết lập để cài dependency và model. Có thể sao chép các model sang máy đích trước khi chạy ứng dụng. [Tesseract 5.5.0](https://github.com/tesseract-ocr/tesseract/releases/tag/5.5.0).

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/setup.ps1 -TesseractDirectory "C:\path\to\Tesseract-OCR"
```

Sau khi tạo `.venv`, mở thư mục dự án trong VS Code. Trong **Run and Debug** (`Ctrl+Shift+D`), chọn **Document Converter Pro (main.py)**. Bấm `Ctrl+F5` để chạy ứng dụng hoặc `F5` để dùng breakpoint. Cấu hình luôn mở `main.py` và đưa thông báo vào **Debug Console**.

Nếu muốn chạy `python main.py` trong terminal tích hợp, đóng terminal cũ bằng biểu tượng thùng rác rồi mở **Terminal → New Terminal** để VS Code nạp đường dẫn tới `.venv`.

Kiểm thử phát triển bằng `python -m pytest -q -s` với interpreter trong `.venv`. Thực hiện [đóng gói](docs/RELEASE.md) khi có yêu cầu phát hành.

Thêm model `<mã>.traineddata` vào `models/tessdata` để mở rộng ngôn ngữ, rồi nhập mã như `vie+eng` trong giao diện. Khi thiếu CLI, bản chạy từ mã nguồn dùng OCR tích hợp trong PDF engine ở chế độ phân đoạn tự động và chỉ có tọa độ, không có điểm tin cậy từng từ.

Mã nguồn nằm trong `app/core`, `app/engines`, `app/services`, `app/exporters`, `app/database`, `app/workers` và `app/ui`.

## Phạm vi nghiệm thu

Bảng không viền, ô gộp, thứ tự đọc phức tạp và scan chất lượng thấp cần đối chiếu. Chế độ Word Layout dùng ảnh từng trang. OCR hiện dùng CPU. PDF/A, GPU và tích hợp Investigation Manager thuộc các giai đoạn tiếp theo.

- [PRD và roadmap](docs/PRD.md)
- [Kiến trúc và thiết kế giao diện](docs/ARCHITECTURE.md)
- [Kiểm thử phát hành và giấy phép](docs/RELEASE.md)
- [Changelog](CHANGELOG.md)
- [Audit và benchmark chất lượng V2](docs/QUALITY_V2.md)
