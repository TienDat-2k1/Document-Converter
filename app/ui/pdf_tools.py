"""Grouped offline tools and operation-specific controls for the PDF workspace."""
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QLineEdit, QListWidget,
                               QListWidgetItem, QPushButton, QSpinBox, QTreeWidget, QTreeWidgetItem)

from app.services.pdf_plan import META_FIELDS, PAGE_TOOLS, ToolkitOptions
from app.ui.widgets import line_icon, menu_button


GROUPS = [
    ("batch", "Tổ chức trang", "Organize pages", [
        ("merge", "Gộp PDF", "Merge PDFs", "Ghép theo thứ tự danh sách.", "Join files in source-list order."),
        ("organize", "Lưới trang", "Page organizer", "Kéo thả, sao chép, chèn và xoay trang.", "Drag, copy, insert and rotate pages."),
        ("split", "Tách PDF", "Split PDF", "Xuất theo trang, khoảng hoặc nhóm.", "Export individual pages, ranges or groups."),
        ("extract", "Trích trang", "Extract pages", "Xuất phần đã chọn.", "Save the selected pages."),
        ("delete", "Xóa trang", "Delete pages", "Giữ lại các trang còn lại.", "Keep the remaining pages."),
        ("rotate", "Xoay trang", "Rotate pages", "Đổi hướng các trang đã chọn.", "Rotate selected pages."),
        ("reorder", "Sắp xếp theo số", "Order by number", "Nhập thứ tự, ví dụ 3,1,2,2.", "Enter a sequence such as 3,1,2,2."),
        ("reverse", "Đảo thứ tự", "Reverse pages", "Đưa trang cuối lên đầu.", "Read pages last to first."),
    ]),
    ("pdf", "Chỉnh sửa PDF", "Edit PDF", [
        ("crop", "Cắt lề", "Crop margins", "Chọn vùng cần giữ trong bản xem trước.", "Draw the area to keep in the preview."),
        ("resize", "Đổi khổ giấy", "Resize pages", "Đặt vừa nội dung vào khổ mới.", "Fit the content onto new paper."),
        ("number", "Đánh số trang", "Number pages", "Đặt vị trí, cỡ chữ và số đầu tiên.", "Set the position, size and first number."),
        ("watermark", "Dấu chữ", "Text watermark", "Chèn chữ mờ vào giữa trang.", "Place translucent text in the center."),
        ("image_mark", "Dấu ảnh", "Image watermark", "Chèn hình ảnh vào giữa trang.", "Center a local image on each page."),
        ("header", "Đầu trang", "Header", "Thêm chữ vào lề trên.", "Add text at the top."),
        ("footer", "Chân trang", "Footer", "Thêm chữ vào lề dưới.", "Add text at the bottom."),
    ]),
    ("image", "Nén và tối ưu", "Optimize", [
        ("compress", "Nén PDF", "Compress PDF", "So sánh dung lượng trước khi xuất.", "Compare file sizes before saving."),
        ("blanks", "Tìm trang trắng", "Find blank pages", "Xem các trang đề xuất trước khi xóa.", "Review proposed pages before removal."),
        ("duplicates", "Tìm trang trùng", "Find duplicate pages", "So khớp hình ảnh và kiểm tra từng trang.", "Find and review visually matching pages."),
    ]),
    ("settings", "Bảo mật", "Security", [
        ("protect", "Đặt mật khẩu", "Protect PDF", "Mã hóa và đặt quyền sử dụng.", "Encrypt and choose document permissions."),
        ("unlock", "Gỡ mật khẩu", "Remove password", "Mở khóa bản sao bằng mật khẩu nguồn.", "Unlock a copy using the source password."),
        ("metadata", "Xóa metadata", "Remove metadata", "Chọn các trường cần xóa.", "Choose document properties to clear."),
        ("redact", "Che thông tin", "Redact region", "Xóa dữ liệu bằng bản sao ảnh đã kiểm tra.", "Remove underlying data using verified page images."),
    ]),
    ("search", "Tiện ích", "Utilities", [
        ("info", "Thông tin PDF", "PDF information", "Xem khổ trang, mã hóa và metadata.", "Inspect sizes, encryption and metadata."),
        ("compare", "So sánh hai PDF", "Compare PDFs", "Tìm các trang khác nhau.", "Find pages that differ."),
        ("images", "Trích ảnh", "Extract images", "Lưu ảnh nhúng trên trang.", "Save embedded images."),
        ("text", "Trích văn bản", "Extract text", "Lưu lớp chữ dưới dạng UTF-8.", "Save the text layer as UTF-8."),
        ("searchable", "PDF có thể tìm kiếm", "Searchable PDF", "Mở công cụ OCR với tệp đã chọn.", "Open the OCR workflow with the selected file."),
    ]),
]


class PdfTools:
    def __init__(self, window, layout, form):
        self.window, self.t, self.form = window, window.t, form
        t = self.t
        self.fields = {}
        self.session = None
        self.tree = QTreeWidget()
        self.tree.setObjectName("pdfTools")
        self.tree.setHeaderHidden(True)
        self.tree.setMinimumHeight(195)
        self.tree.setMaximumHeight(245)
        self.tree.setAccessibleName(t("Nhóm công cụ PDF", "PDF tool groups"))
        layout.insertWidget(1, self.tree)
        color = "#77D3B8" if window.dark else "#116A58"
        for icon, vi, en, operations in GROUPS:
            group = QTreeWidgetItem(self.tree, [t(vi, en)])
            group.setFlags(group.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            group.setIcon(0, line_icon(icon, color))
            for op, name, english, description, detail in operations:
                item = QTreeWidgetItem(group, [t(name, english)])
                item.setIcon(0, line_icon(icon, color))
                item.setData(0, Qt.ItemDataRole.UserRole, op)
                item.setToolTip(0, t(description, detail))
        first = self.tree.topLevelItem(0)
        first.setExpanded(True)
        self.tree.setCurrentItem(first.child(0))
        from app.ui.widgets import label
        self.description = label("", wrap=True)
        form.addRow(self.description)
        self.angle = self.combo("rotate", t("Góc xoay", "Rotation"), [(a, f"{a}°") for a in (90, 180, 270)])
        self.split = self.combo("split", t("Tách theo", "Split by"), [
            ("pages", t("Từng trang", "Individual pages")), ("ranges", t("Từng khoảng phân cách bằng dấu phẩy", "Comma-separated ranges")),
            ("count", t("Số trang mỗi tệp", "Pages per file"))])
        self.chunk = self.spin("split", t("Trang mỗi tệp", "Pages per file"), 1, 99999, 2)
        self.quality = self.combo("compress", t("Chất lượng", "Quality"), [
            ("high", t("Cao · giữ nguyên ảnh", "High · lossless")), ("balanced", t("Cân bằng · 150 dpi", "Balanced · 150 dpi")),
            ("small", t("Dung lượng thấp · 96 dpi", "Small · 96 dpi"))])
        self.compare = self.combo("compare", t("So sánh", "Compare"), [
            ("text", t("Nội dung văn bản", "Text content")), ("visual", t("Hình ảnh trang", "Rendered pages"))])
        self.paper = self.combo("resize", t("Khổ giấy", "Paper size"),
                                [(s, s) for s in ("A4", "A3", "Letter")] + [("custom", t("Tùy chỉnh", "Custom"))])
        self.width = self.spin("resize", t("Rộng (pt)", "Width (pt)"), 1, 14400, 595)
        self.height = self.spin("resize", t("Cao (pt)", "Height (pt)"), 1, 14400, 842)
        self.label = self.field("header footer watermark", t("Nội dung chữ", "Text"), QLineEdit())
        self.position = self.combo("number", t("Vị trí", "Position"), [
            (f"{v}-{h}", f"{vt} · {ht}") for v, vt in (("bottom", t("Dưới", "Bottom")), ("top", t("Trên", "Top")))
            for h, ht in (("center", t("Giữa", "Center")), ("left", t("Trái", "Left")), ("right", t("Phải", "Right")))])
        self.size = self.spin("number header footer watermark", t("Cỡ chữ (pt)", "Font size (pt)"), 1, 200, 12)
        self.start = self.spin("number", t("Số bắt đầu", "First number"), 0, 999999, 1)
        self.pattern = self.field("number", t("Định dạng số", "Number format"), QLineEdit("{n} / {total}"))
        self.image_path = None
        image = QPushButton(t("Chọn ảnh…", "Choose image…"))
        def pick_image():
            path, _ = QFileDialog.getOpenFileName(window, image.text(), "", "Images (*.png *.jpg *.jpeg)")
            if path:
                self.image_path = Path(path)
                image.setText(self.image_path.name)
        image.clicked.connect(pick_image)
        self.field("image_mark", t("Ảnh đóng dấu", "Watermark image"), image)
        self.user_pw = self.field("protect", t("Mật khẩu mở mới", "New open password"), QLineEdit())
        self.owner_pw = self.field("protect", t("Mật khẩu chủ sở hữu", "Owner password"), QLineEdit())
        for control in (self.user_pw, self.owner_pw):
            control.setEchoMode(QLineEdit.EchoMode.Password)
        self.permissions = []
        for vi, en in (("Cho in", "Allow printing"), ("Cho sao chép", "Allow copying"), ("Cho chỉnh sửa", "Allow editing")):
            control = self.field("protect", "", QCheckBox(t(vi, en)))
            control.setChecked(True)
            self.permissions.append(control)
        self.metadata = self.field("metadata", t("Trường cần xóa", "Fields to clear"), QListWidget())
        self.metadata.setMaximumHeight(110)
        for name in META_FIELDS:
            item = QListWidgetItem(name, self.metadata)
            item.setCheckState(Qt.CheckState.Unchecked)
        self.tree.currentItemChanged.connect(self.update)
        self.tree.itemExpanded.connect(self.collapse_others)
        for control in (self.split, self.paper, self.quality):
            control.currentIndexChanged.connect(self.update)

    def collapse_others(self, expanded):
        for i in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(i)
            if group is not expanded:
                group.setExpanded(False)
        if expanded.childCount():
            self.tree.setCurrentItem(expanded.child(0))

    @property
    def op(self):
        return self.tree.currentItem().data(0, Qt.ItemDataRole.UserRole)

    def field(self, ops, title, widget):
        if title:
            self.form.addRow(title, widget)
        else:
            self.form.addRow(widget)
        self.fields[widget] = ops.split()
        return widget

    def combo(self, ops, title, choices):
        widget = QComboBox()
        for key, name in choices:
            widget.addItem(name, key)
        return self.field(ops, title, widget)

    def spin(self, ops, title, low, high, value):
        widget = QSpinBox()
        widget.setRange(low, high)
        widget.setValue(value)
        return self.field(ops, title, widget)

    def attach_pages(self, pages):
        t = self.t
        self.selector = menu_button(t("Chọn nhanh", "Quick select"), [
            (t("Toàn bộ", "All pages"), lambda: pages.setText("all")),
            (t("Trang chẵn", "Even pages"), lambda: pages.setText("even")),
            (t("Trang lẻ", "Odd pages"), lambda: pages.setText("odd"))])
        self.form.addRow(self.selector)
        self.update()

    def update(self, *_):
        op = self.op
        if not op or not hasattr(self, "selector"):
            return
        w, t = self.window, self.t
        for widget, operations in self.fields.items():
            visible = op in operations
            if widget is self.chunk:
                visible &= self.split.currentData() == "count"
            if widget in (self.width, self.height):
                visible &= self.paper.currentData() == "custom"
            self.form.setRowVisible(widget, visible)
        self.form.setRowVisible(w.pages, op in PAGE_TOOLS)
        self.form.setRowVisible(self.selector, op in PAGE_TOOLS)
        w.region_menu.setVisible(op in {"crop", "redact"})
        w.region_label.setVisible(op in {"crop", "redact"} and bool(w.region))
        for button in w.pdf_source_order:
            button.setVisible(op in {"merge", "compare"})
        text = self.tree.currentItem().toolTip(0)
        if op == "compress" and self.quality.currentData() != "high":
            text += " " + t("Nén ảnh có thể làm mờ chữ nhỏ trên bản quét.", "Recompression may soften small print in scans.")
        self.description.setText(text)
        w.convert_button.setText(t("Mở tổ chức trang", "Open organizer") if op == "organize" else
                                 t("Mở công cụ OCR", "Open OCR tool") if op == "searchable" else
                                 t("Kiểm tra trước khi xuất", "Review before export"))

    def options(self):
        return ToolkitOptions(split=self.split.currentData(), chunk=self.chunk.value(), quality=self.quality.currentData(),
                              compare=self.compare.currentData(), paper=self.paper.currentData(), width=self.width.value(),
                              height=self.height.value(), position=self.position.currentData(), size=self.size.value(),
                              start=self.start.value(), pattern=self.pattern.text(), image=self.image_path,
                              user_password=self.user_pw.text(), owner_password=self.owner_pw.text(),
                              printing=self.permissions[0].isChecked(), copying=self.permissions[1].isChecked(),
                              modifying=self.permissions[2].isChecked(), metadata=tuple(self.metadata.item(i).text()
                              for i in range(self.metadata.count()) if self.metadata.item(i).checkState() == Qt.CheckState.Checked))
