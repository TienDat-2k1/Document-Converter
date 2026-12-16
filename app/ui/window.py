"""Desktop navigation, conversion settings and job coordination."""
import csv
import json
from contextlib import closing
from dataclasses import replace
from itertools import islice
from pathlib import Path

from PySide6.QtCore import QDateTime, QSize, QThread, Qt, QUrl, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout,
                               QFrame, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QMainWindow, QMessageBox,
                               QProgressBar, QPushButton, QScrollArea, QSpinBox, QStyle,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from app.core.models import Cancelled, DocumentError, ExportOptions, Options, Paths
from app.database.storage import Storage
from app.exporters.office import csv_safe
from app.services.documents import Documents, IMAGE_FORMATS, Output
from app.core.quality import OutputFiles, output_status
from app.services.extraction import extract, validate_fields
from app.services.toolkit import toolkit
from app.ui.document_preview import DocumentPreview
from app.ui.preview import Preview
from app.ui.review import Review
from app.workers.worker import Worker

NAVIGATION = [
    ("home", "Trang chủ", "Home", "SP_DirHomeIcon"),
    ("word", "PDF sang Word", "PDF to Word", "SP_FileIcon"),
    ("excel", "PDF sang Excel", "PDF to Excel", "SP_FileIcon"),
    ("ocr", "OCR Studio", "OCR Studio", "SP_FileDialogContentsView"),
    ("pdf", "Công cụ PDF", "PDF Toolkit", "SP_FileDialogDetailedView"),
    ("image", "Chuyển đổi ảnh", "Image Converter", "SP_FileDialogListView"),
    ("search", "PDF tìm kiếm được", "Searchable PDF", "SP_FileDialogContentsView"),
    ("batch", "Xử lý hàng loạt", "Batch Processing", "SP_DirOpenIcon"),
    ("templates", "Mẫu trích xuất", "Extraction Templates", "SP_DialogApplyButton"),
    ("history", "Lịch sử", "History", "SP_FileDialogInfoView"),
    ("settings", "Cài đặt", "Settings", "SP_ComputerIcon"),
]
PDF_OPERATIONS = [
    ("merge", "Gộp", "Merge"), ("split", "Tách từng trang", "Split into pages"),
    ("extract", "Trích xuất trang", "Extract pages"), ("delete", "Xóa trang", "Delete pages"),
    ("rotate", "Xoay trang", "Rotate pages"), ("reorder", "Sắp xếp trang", "Reorder pages"),
    ("compress", "Nén không mất dữ liệu", "Lossless compression"), ("crop", "Cắt lề", "Crop margins"),
    ("number", "Đánh số trang", "Add page numbers"), ("watermark", "Đóng dấu chữ", "Add watermark"),
    ("redact", "Loại bỏ nội dung theo vùng", "Redact region"),
]


class SourceList(QListWidget):
    def __init__(self, multiple, parent=None):
        super().__init__(parent)
        self.multiple = multiple
        self.setAcceptDrops(True)
        self.setFixedHeight(112 if multiple else 88)

    def paths(self):
        return [Path(self.item(i).text()) for i in range(self.count())]

    def add_paths(self, candidates):
        valid = [path.resolve() for path in candidates if path.is_file() and path.suffix.lower() in IMAGE_FORMATS | {".pdf"}]
        if valid and not self.multiple:
            self.clear()
            valid = valid[:1]
        existing = set(self.paths())
        for path in dict.fromkeys(valid):
            if path not in existing:
                self.addItem(str(path))

    def dragEnterEvent(self, event):
        event.acceptProposedAction() if event.mimeData().hasUrls() else event.ignore()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        self.add_paths(Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile())
        event.acceptProposedAction()


class Window(QMainWindow):
    def __init__(self, paths: Paths, storage: Storage):
        super().__init__()
        self.paths, self.storage = paths, storage
        self.language = storage.get("language", "vi")
        self.dark = storage.get("dark", False)
        self.thread = self.worker = self.review = None
        self.last_output = paths.root / "output"
        self.fields = None
        self.setWindowTitle("Document Converter Pro")
        self.resize(1130, 790)
        self.setMinimumSize(780, 570)
        self.nav = QListWidget()
        self.nav.setObjectName("navigation")
        self.nav.setFixedWidth(210)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.setUniformItemSizes(True)
        self.nav.currentRowChanged.connect(self.show_tool)
        self.sidebar = QWidget()
        self.sidebar.setObjectName("sidebar")
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(12, 24, 12, 16)
        brand = QLabel("Document\nConverter Pro")
        brand.setObjectName("brand")
        side.addWidget(brand)
        side.addSpacing(12)
        side.addWidget(self.nav, 1)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setFixedWidth(170)
        footer = QHBoxLayout()
        footer.addWidget(self.status, 1)
        footer.addWidget(self.progress)
        self.pause = self.button(footer, "", self.toggle_pause)
        self.cancel = self.button(footer, "", self.cancel_job)
        self.pause.setEnabled(False)
        self.cancel.setEnabled(False)
        body = QVBoxLayout()
        body.setContentsMargins(22, 15, 22, 12)
        body.addWidget(self.scroll, 1)
        body.addLayout(footer)
        root = QWidget()
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.sidebar)
        layout.addLayout(body, 1)
        self.setCentralWidget(root)
        self.translate(0)

    def t(self, vi, en):
        return vi if self.language == "vi" else en

    def translate(self, selected):
        self.nav.blockSignals(True)
        self.nav.clear()
        for _, vi, en, icon in NAVIGATION:
            from PySide6.QtWidgets import QListWidgetItem
            item = QListWidgetItem(self.style().standardIcon(getattr(QStyle.StandardPixmap, icon)), self.t(vi, en))
            item.setSizeHint(QSize(179, 38))
            self.nav.addItem(item)
        self.nav.setCurrentRow(selected)
        self.nav.blockSignals(False)
        self.pause.setText(self.t("Tạm dừng", "Pause"))
        self.cancel.setText(self.t("Hủy", "Cancel"))
        self.status.setText(self.t("Sẵn sàng", "Ready"))
        self.theme()
        self.show_tool(selected)

    def theme(self):
        bg, surface, text, muted, line, teal = ("#111827", "#1E293B", "#F1F5F9", "#BBC9DB", "#38485D", "#115E59") if self.dark else (
            "#F8FAFC", "#FFFFFF", "#1E293B", "#52647A", "#DCE5EE", "#0F766E")
        self.setStyleSheet(f"""
            QWidget {{ background: {bg}; color: {text}; font-family: 'Segoe UI'; font-size: 14px; }}
            QWidget#sidebar, QListWidget#navigation {{ background: {surface}; }}
            QWidget#sidebar {{ border-right: 1px solid {line}; }}
            QLabel#brand {{ background: {surface}; color: {text}; font-size: 22px; font-weight: 700; padding-left: 9px; }}
            QLabel#title {{ font-size: 28px; font-weight: 700; margin-bottom: 6px; }}
            QLabel#muted {{ color: {muted}; }}
            QListWidget#navigation {{ border: none; outline: none; }}
            QListWidget#navigation::item {{ padding: 6px; border-radius: 6px; }}
            QListWidget#navigation::item:selected, QPushButton#primary {{ background: {teal}; color: white; }}
            QPushButton, QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTableWidget, QListWidget {{
                background: {surface}; border: 1px solid {line}; border-radius: 5px; padding: 5px 8px; }}
            QPushButton {{ min-height: 23px; }}
            QPushButton:hover {{ border-color: #2563EB; }}
            QPushButton:disabled {{ color: {muted}; background: {bg}; }}
            QPushButton#primary:disabled {{ color: {muted}; background: {line}; }}
            QPushButton#homecard {{ min-height: 58px; text-align: left; font-weight: 600; padding-left: 14px; }}
            QProgressBar {{ background: {surface}; border: 1px solid {line}; border-radius: 5px; text-align: center; }}
            QProgressBar::chunk {{ background: {teal}; }}
            QScrollBar:vertical {{ background: {bg}; width: 10px; }}
            QScrollBar::handle:vertical {{ background: {line}; border-radius: 4px; min-height: 28px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
        """)

    @staticmethod
    def button(layout, label, action, name=""):
        button = QPushButton(label)
        button.setObjectName(name)
        button.clicked.connect(action)
        layout.addWidget(button)
        return button

    def show_tool(self, index):
        if index < 0:
            return
        self.key, vi, en, _ = NAVIGATION[index]
        screen = QWidget()
        self.scroll.setWidget(screen)
        self.layout_ = QVBoxLayout(screen)
        self.layout_.setContentsMargins(4, 4, 8, 10)
        self.layout_.setSpacing(10)
        heading = QLabel(self.t(vi, en))
        heading.setObjectName("title")
        self.layout_.addWidget(heading)
        self.region, self.region_page, self.perspective = None, None, ()
        self.region_mode, self.region_layouts = False, ()
        self.fields, self.batch_grid = None, None
        if self.key == "home":
            self.home()
        elif self.key == "settings":
            self.settings()
        elif self.key == "history":
            self.history()
        else:
            self.conversion_form()
        self.layout_.addStretch(1)

    def home(self):
        self.note(self.t("Chuyển đổi và số hóa PDF, ảnh ngay trên máy tính.", "Convert and digitize PDFs and images on this computer."))
        grid = QGridLayout()
        for position, index in enumerate((1, 2, 3, 4, 5, 6, 7, 8)):
            _, vi, en, icon = NAVIGATION[index]
            card = QPushButton(self.t(vi, en))
            card.setIcon(self.style().standardIcon(getattr(QStyle.StandardPixmap, icon)))
            card.setObjectName("homecard")
            card.clicked.connect(lambda checked=False, key=index: self.nav.setCurrentRow(key))
            grid.addWidget(card, position // 2, position % 2)
        self.layout_.addLayout(grid)
        self.button(self.layout_, self.t("Mở thư mục kết quả", "Open output folder"), self.open_output)

    def note(self, text):
        label = QLabel(text)
        label.setObjectName("muted")
        label.setWordWrap(True)
        self.layout_.addWidget(label)
        return label

    def settings(self):
        lang = QComboBox()
        lang.addItem("Tiếng Việt", "vi")
        lang.addItem("English", "en")
        lang.setCurrentIndex(0 if self.language == "vi" else 1)
        dark = QCheckBox(self.t("Chế độ tối", "Dark mode"))
        dark.setChecked(self.dark)
        history = QCheckBox(self.t("Lưu lịch sử tác vụ", "Save job history"))
        history.setChecked(self.storage.get("history", False))
        form = QFormLayout()
        form.addRow(self.t("Ngôn ngữ giao diện", "Interface language"), lang)
        form.addRow(dark)
        form.addRow(history)
        self.layout_.addLayout(form)
        def save():
            self.language, self.dark = lang.currentData(), dark.isChecked()
            self.storage.set("language", self.language)
            self.storage.set("dark", self.dark)
            self.storage.set("history", history.isChecked())
            self.translate(10)
        self.button(self.layout_, self.t("Lưu cài đặt", "Save settings"), save, "primary")
        self.button(self.layout_, self.t("Mở thư mục model", "Open models folder"),
                    lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.paths.root / "models"))))
        self.note(self.t("Dùng model trong models/tessdata. Tiến trình OCR chạy trên CPU.",
                         "OCR uses the models in models/tessdata and runs on the CPU."))

    def history(self):
        grid = QTableWidget(0, 4)
        grid.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        grid.setHorizontalHeaderLabels([self.t("Thời gian", "Time"), self.t("Công cụ", "Tool"),
                                       self.t("Trạng thái", "Status"), self.t("Tệp", "Files")])
        grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        entries = self.storage.history()
        grid.setRowCount(len(entries))
        for r, row in enumerate(entries):
            for c, value in enumerate(row):
                text = QDateTime.fromString(value, Qt.DateFormat.ISODateWithMs).toLocalTime().toString("yyyy-MM-dd HH:mm") if c == 0 else str(value)
                grid.setItem(r, c, QTableWidgetItem(text))
        self.layout_.addWidget(grid)
        def clear():
            if QMessageBox.question(self, self.t("Lịch sử", "History"), self.t("Xóa toàn bộ lịch sử?", "Clear all history?")) == QMessageBox.StandardButton.Yes:
                self.storage.clear_history()
                grid.setRowCount(0)
        self.button(self.layout_, self.t("Xóa lịch sử", "Clear history"), clear)

    def combo(self, form, label, choices, default=None):
        control = QComboBox()
        for value, text in choices:
            control.addItem(text, value)
        index = control.findData(default)
        if index >= 0:
            control.setCurrentIndex(index)
        form.addRow(label, control)
        return control

    @staticmethod
    def spin(form, label, start, end, value):
        control = QSpinBox()
        control.setRange(start, end)
        control.setValue(value)
        form.addRow(label, control)
        return control

    def conversion_form(self):
        tabs = self.key
        self.note(self.t("Kéo thả PDF hoặc ảnh vào danh sách nguồn.", "Drag PDFs or images into the source list."))
        self.sources = SourceList(tabs in ("batch", "pdf"))
        self.sources.model().rowsInserted.connect(self.clear_region)
        self.sources.model().rowsRemoved.connect(self.clear_region)
        self.layout_.addWidget(self.sources)
        row = QHBoxLayout()
        self.button(row, self.t("Thêm tệp", "Add files"), self.choose_files)
        self.button(row, self.t("Xóa danh sách", "Clear list"), self.sources.clear)
        if tabs == "batch":
            self.button(row, self.t("Thêm thư mục", "Add folder"), self.choose_folder)
        else:
            self.button(row, self.t("Xem trước / chọn vùng", "Preview / select region"), self.region_dialog)
            self.button(row, self.t("Chọn một vùng / phối cảnh", "Single region / perspective")
                        if tabs in {"ocr", "word", "excel", "image"}
                        else self.t("Chọn một vùng", "Select a single region"), self.single_region_dialog)
        row.addStretch()
        self.layout_.addLayout(row)
        self.region_label = self.note("")
        self.region_label.hide()
        form = QFormLayout()
        self.form = form
        self.dest = QLineEdit(str(self.last_output))
        self.dest.setReadOnly(True)
        destination = QHBoxLayout()
        destination.addWidget(self.dest, 1)
        self.button(destination, self.t("Chọn", "Browse"), self.select_output)
        self.button(destination, self.t("Mở", "Open"), self.open_output)
        form.addRow(self.t("Thư mục kết quả", "Output folder"), destination)
        self.pages = QLineEdit()
        self.pages.setPlaceholderText(self.t("Tất cả, ví dụ 1,3-5", "All, e.g. 1,3-5"))
        form.addRow(self.t("Trang", "Pages"), self.pages)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(self.t("Mật khẩu PDF", "PDF password"), self.password)
        self.layout_.addLayout(form)
        self.format = self.operation = self.preset = self.lang = self.dpi = self.psm = None
        self.angle = self.label = self.table_strategy = self.paper = self.font = self.font_size = None
        self.word_mode = self.margin = self.alignment = self.breaks = self.pictures = self.sheet = None
        self.source_page = self.repeat_header = self.excel_table = self.excel_mode = None
        self.color = self.quality = self.width = self.height = None
        self.quality_report = None
        self.debug_pipeline = self.recover_tables = None
        if tabs not in {"pdf", "templates"}:
            self.quality_report = QCheckBox(self.t("Lưu thêm báo cáo chất lượng (.quality.json)",
                                                  "Save a quality report (.quality.json)"))
            form.addRow(self.quality_report)
        self.filters = {}
        if tabs == "pdf":
            self.operation = self.combo(form, self.t("Thao tác", "Operation"),
                                        [(key, self.t(vi, en)) for key, vi, en in PDF_OPERATIONS])
            self.angle = self.combo(form, self.t("Góc xoay", "Rotation"), [(a, f"{a}°") for a in (90, 180, 270)])
            self.label = QLineEdit()
            form.addRow(self.t("Nội dung dấu", "Watermark text"), self.label)
            self.operation.currentIndexChanged.connect(self.update_form)
        if tabs in ("word", "batch", "image"):
            formats = [("docx", "DOCX")]
            if tabs != "word":
                formats += [(key, key.upper()) for key in ("xlsx", "csv", "txt", "png", "jpg", "tiff", "pdf")]
                formats += [("searchable", self.t("PDF tìm kiếm", "Searchable PDF"))]
            self.format = self.combo(form, self.t("Định dạng", "Format"), formats, "png" if tabs == "image" else None)
        elif tabs in ("excel", "templates"):
            self.format = self.combo(form, self.t("Định dạng", "Format"),
                                     [(key, key.upper()) for key in (("xlsx", "csv") if tabs == "excel" else ("xlsx", "csv", "json"))])
        if tabs != "pdf":
            self.ocr_fields(form)
        if tabs in {"word", "excel", "image", "ocr", "batch"}:
            self.recover_tables = QCheckBox(self.t("Tối ưu bảng scan · tự chọn DPI và bộ lọc theo ô",
                                                   "Optimize scanned tables · automatic DPI and per-cell filters"))
            self.recover_tables.setChecked(True)
            form.addRow(self.recover_tables)
            self.debug_pipeline = QCheckBox(self.t("Debug Pipeline · lưu ảnh và OCR thô trong thư mục kết quả",
                                                    "Debug Pipeline · save images and raw OCR in the output folder"))
            form.addRow(self.debug_pipeline)
        if tabs in ("word", "image", "batch"):
            self.word_fields(form)
        if tabs in ("excel", "ocr", "image", "batch"):
            self.excel_fields(form)
        if tabs in ("image", "batch"):
            self.image_fields(form)
        if tabs == "templates":
            self.template_editor()
        if tabs == "batch":
            self.batch_grid = QTableWidget(0, 3)
            self.batch_grid.setHorizontalHeaderLabels([self.t("Tệp", "File"), self.t("Trạng thái", "Status"), self.t("Tiến độ", "Progress")])
            self.batch_grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
            self.batch_grid.setMinimumHeight(150)
            self.batch_grid.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            self.layout_.addWidget(self.batch_grid)
        actions = QHBoxLayout()
        self.button(actions, self.t("Nhận dạng và kiểm tra", "Recognize and review") if tabs == "ocr"
                    else self.t("Chạy", "Run"), lambda: self.run_job(tabs == "ocr"), "primary")
        if tabs in ("word", "excel"):
            self.button(actions, self.t("Kiểm tra trước khi xuất", "Review before export"), lambda: self.run_job(True))
        actions.addStretch()
        self.layout_.insertLayout(self.layout_.indexOf(form), actions)
        if self.format:
            self.format.currentIndexChanged.connect(self.update_form)
        self.update_form()

    def ocr_fields(self, form):
        defaults = self.storage.get("ocr", {})
        self.lang = QLineEdit(defaults.get("language", "vie+eng"))
        self.lang.setPlaceholderText("vie+eng")
        form.addRow(self.t("Mã ngôn ngữ OCR", "OCR language codes"), self.lang)
        presets = [("fast", "Fast · 150 DPI · PSM 6"), ("balanced", "Balanced · 300 DPI · PSM 3"),
                   ("high", "High Accuracy"), ("forensic", "Forensic Review"), ("custom", self.t("Tùy chỉnh", "Custom"))]
        self.preset = self.combo(form, self.t("Chế độ OCR", "OCR preset"), presets, defaults.get("preset", "balanced"))
        self.scan_rotation = self.combo(form, self.t("Chiều ảnh scan khi OCR", "Scan orientation for OCR"), [
            (None, self.t("Tự phát hiện", "Automatic")), (0, self.t("Giữ nguyên", "Keep as-is")),
            (3, self.t("Xoay phải 90°", "Rotate right 90°")), (2, self.t("Xoay 180°", "Rotate 180°")),
            (1, self.t("Xoay trái 90°", "Rotate left 90°")),
        ])
        self.dpi = self.combo(form, "DPI", [(v, str(v)) for v in (150, 200, 300, 400, 600)], defaults.get("dpi", 300))
        self.psm = self.combo(form, self.t("Phân đoạn Tesseract", "Tesseract segmentation"),
                              [(3, self.t("3 · Tự động", "3 · Automatic")), (6, self.t("6 · Khối văn bản", "6 · Text block")),
                               (7, self.t("7 · Một dòng", "7 · Single line")), (11, self.t("11 · Chữ rời", "11 · Sparse text"))],
                              defaults.get("psm", 3))
        row = QGridLayout()
        for i, (key, vi, en) in enumerate([
            ("deskew", "Chỉnh nghiêng", "Deskew"),
            ("denoise", "Khử nhiễu", "Denoise"), ("binarize", "Nhị phân", "Binarize"),
            ("contrast", "Tăng tương phản", "Contrast"), ("shadow", "Giảm bóng", "Remove shadows"),
            ("force_ocr", "OCR cả trang có chữ", "OCR pages with text"),
            ("adaptive_dpi", "DPI thích ứng", "Adaptive DPI"),
        ]):
            check = QCheckBox(self.t(vi, en))
            check.setChecked(defaults.get(key, key == "deskew" or self.key == "ocr"))
            if key not in {"force_ocr", "deskew", "adaptive_dpi"} and key not in defaults:
                check.setChecked(False)
            if key == "adaptive_dpi":
                check.setChecked(defaults.get(key, True))
            self.filters[key] = check
            row.addWidget(check, i // 3, i % 3)
        form.addRow(self.t("Tiền xử lý", "Preprocessing"), row)
        self.preset.currentIndexChanged.connect(self.update_form)

    def word_fields(self, form):
        self.word_mode = self.combo(form, self.t("Chế độ Word", "Word mode"),
                                    [("editable", "Editable"), ("fidelity", "Layout Fidelity"),
                                     ("hybrid", "Hybrid"), ("layout", self.t("Ảnh đối chiếu", "Page facsimile"))])
        self.paper = self.combo(form, self.t("Khổ giấy", "Paper"), [("original", self.t("Theo nguồn", "Source"))] + [(v, v) for v in ("A4", "A3", "Letter")])
        self.font = QLineEdit("Times New Roman")
        form.addRow(self.t("Font Word", "Word font"), self.font)
        self.font_size = self.spin(form, self.t("Cỡ chữ", "Font size"), 6, 72, 11)
        self.margin = self.spin(form, self.t("Lề (mm)", "Margins (mm)"), 0, 75, 25)
        self.alignment = self.combo(form, self.t("Căn đoạn", "Alignment"), [
            ("left", self.t("Trái", "Left")), ("center", self.t("Giữa", "Center")),
            ("right", self.t("Phải", "Right")), ("justify", self.t("Đều", "Justified"))])
        self.breaks = QCheckBox(self.t("Giữ ngắt trang", "Preserve page breaks"))
        self.pictures = QCheckBox(self.t("Giữ ảnh trong Word chỉnh sửa", "Include images in editable Word"))
        self.breaks.setChecked(True)
        self.pictures.setChecked(True)
        form.addRow(self.breaks)
        form.addRow(self.pictures)

    def excel_fields(self, form):
        self.excel_mode = self.combo(form, self.t("Chế độ Excel", "Excel mode"),
                                      [("original", "Original Layout"), ("clean", "Clean Data"), ("audit", "Audit Mode")])
        self.table_strategy = self.combo(form, self.t("Cấu trúc bảng", "Table structure"),
                                         [("auto", self.t("Tự động", "Automatic")), ("lines", self.t("Có đường kẻ", "Ruled")),
                                          ("text", self.t("Không viền", "Borderless"))])
        self.sheet = self.combo(form, self.t("Chia Sheet", "Sheet layout"), [
            ("table", self.t("Mỗi bảng một Sheet", "One per table")), ("page", self.t("Mỗi trang một Sheet", "One per page")),
            ("group", self.t("Gộp theo tiêu đề", "Group by headers"))])
        self.source_page = QCheckBox(self.t("Thêm số trang nguồn", "Include source page"))
        self.repeat_header = QCheckBox(self.t("Bỏ tiêu đề lặp ở trang kế tiếp", "Remove repeated headers on subsequent pages"))
        self.excel_table = QCheckBox(self.t("Tạo Excel Table", "Create Excel Table"))
        self.repeat_header.setChecked(True)
        self.excel_table.setChecked(True)
        for widget in (self.source_page, self.repeat_header, self.excel_table):
            form.addRow(widget)

    def image_fields(self, form):
        self.color = self.combo(form, self.t("Màu đầu ra", "Output color"),
                                [("color", self.t("Màu", "Color")), ("gray", "Grayscale"), ("bw", self.t("Đen trắng", "Black and white"))])
        self.quality = self.spin(form, self.t("Chất lượng JPG", "JPG quality"), 5, 100, 90)
        self.width = self.spin(form, self.t("Chiều rộng px · 0 tự động", "Width px · 0 automatic"), 0, 15000, 0)
        self.height = self.spin(form, self.t("Chiều cao px · 0 tự động", "Height px · 0 automatic"), 0, 15000, 0)

    def update_form(self, *_):
        kind = self.format.currentData() if self.format else ""
        custom = self.preset is not None and self.preset.currentData() == "custom"
        needs_dpi = kind in {"png", "jpg", "tiff", "pdf", "searchable"} or self.key == "search"
        if self.operation:
            op = self.operation.currentData()
            self.form.setRowVisible(self.angle, op == "rotate")
            self.form.setRowVisible(self.label, op == "watermark")
        for widget in (self.word_mode, self.paper, self.font, self.font_size,
                       self.margin, self.alignment, self.breaks, self.pictures):
            if widget:
                self.form.setRowVisible(widget, kind == "docx")
        for widget in (self.table_strategy, self.sheet, self.source_page, self.repeat_header, self.excel_table):
            if widget:
                self.form.setRowVisible(widget, kind in {"xlsx", "csv", "docx"} or self.key == "ocr")
        if self.excel_mode:
            self.form.setRowVisible(self.excel_mode, kind == "xlsx" or self.key == "ocr")
        if self.quality_report:
            self.form.setRowVisible(self.quality_report, kind in {"xlsx", "csv", "docx", "txt", "searchable"}
                                    or self.key in {"ocr", "search"})
        if self.debug_pipeline:
            office = kind in {"xlsx", "csv", "docx", "txt"} or self.key == "ocr"
            self.form.setRowVisible(self.debug_pipeline, office)
            self.form.setRowVisible(self.recover_tables, office and kind != "txt")
        for widget in (self.color, self.width, self.height, self.quality):
            if widget:
                self.form.setRowVisible(widget, kind in {"png", "jpg", "tiff", "pdf"} and (widget != self.quality or kind == "jpg"))
        if self.psm:
            self.form.setRowVisible(self.psm, custom)
            self.form.setRowVisible(self.dpi, custom or needs_dpi or kind == "docx")

    def select_output(self):
        selected = QFileDialog.getExistingDirectory(self, self.t("Thư mục kết quả", "Output folder"), str(self.last_output))
        if selected:
            self.last_output = Path(selected)
            self.dest.setText(selected)

    def open_output(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.last_output)))

    def choose_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, self.t("Chọn tệp", "Choose files"), "",
                                               "Documents (*.pdf *.png *.jpg *.jpeg *.tif *.tiff *.bmp *.webp)")
        self.sources.add_paths(Path(filename) for filename in files)

    def choose_folder(self):
        directory = QFileDialog.getExistingDirectory(self, self.t("Chọn thư mục nguồn", "Choose input folder"))
        if directory:
            self.sources.add_paths(sorted(Path(directory).iterdir()))

    def clear_region(self, *_):
        self.region, self.region_page, self.perspective = None, None, ()
        self.region_mode, self.region_layouts = False, ()
        if hasattr(self, "region_label"):
            self.region_label.hide()

    def region_dialog(self):
        sources = self.sources.paths()
        if not sources:
            self.error(self.t("Hãy thêm tệp nguồn.", "Add a source file."))
            return
        editable = self.key in {"ocr", "word", "excel", "image"}
        dialog = DocumentPreview(sources[0], self.password.text(), self.t, self, editable=editable,
                                 layouts=self.region_layouts, region_mode=self.region_mode,
                                 initial_page=self.region_page or 1)
        if dialog.exec() and editable:
            self.region_mode = dialog.enabled.isChecked()
            self.region_layouts = tuple(dialog.layouts.values())
            if self.region_mode:
                self.region, self.region_page, self.perspective = None, None, ()
            self.refresh_region_label()
        dialog.deleteLater()

    def refresh_region_label(self):
        if self.region_mode:
            pages = sum(any(region.kind != "ignore" for region in page.regions) for page in self.region_layouts)
            count = sum(region.kind != "ignore" for page in self.region_layouts for region in page.regions)
            self.region_label.setText(self.t(f"Chỉ xử lý {count} vùng trên {pages} trang.",
                                             f"Process {count} selected regions on {pages} pages."))
        elif self.region_page:
            self.region_label.setText(self.t("Đã chọn vùng trên trang", "Selected region on page") + f" {self.region_page}")
        else:
            self.region_label.hide()
            return
        self.region_label.show()

    def single_region_dialog(self):
        sources = self.sources.paths()
        if not sources:
            self.error(self.t("Hãy thêm tệp nguồn.", "Add a source file."))
            return
        number, ok = QInputDialog.getInt(self, self.t("Xem trước", "Preview"), self.t("Trang", "Page"), 1, 1, 100000)
        if not ok:
            return
        password = self.password.text()
        def work(worker):
            return Documents(self.paths, worker.stop, worker.update).preview(sources[0], number, password)
        self.start(work, lambda result: self.show_region(result, number))

    def show_region(self, result, number):
        data, count = result
        dialog = QDialog(self)
        available = dialog.screen().availableGeometry()
        dialog.resize(min(1120, available.width() - 40), min(780, available.height() - 60))
        dialog.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        dialog.setWindowTitle(self.t("Chọn vùng xử lý", "Select processing region"))
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(f"{self.t('Trang', 'Page')} {number}/{count}"))
        preview = Preview()
        layout.addWidget(preview, 1)
        preview.load(data)
        preview.selection_mode(True)
        view_tools = preview.controls(self.t)
        view_tools.addStretch()
        layout.addLayout(view_tools)
        options = QHBoxLayout()
        layout.addLayout(options)
        region, points = [], []
        mode = QCheckBox(self.t("Phối cảnh: chọn 4 góc theo chiều kim đồng hồ", "Perspective: select 4 corners clockwise"))
        mode.setEnabled(self.key in {"ocr", "word", "excel", "image"})
        options.addWidget(mode)
        mode.toggled.connect(lambda checked: (points.clear(), preview.mark(None), preview.selection_mode(not checked)))
        preview.region_selected.connect(lambda box: region.__setitem__(slice(None), box))
        def add_point(x, y):
            if mode.isChecked() and len(points) < 4:
                points.append((x, y))
                preview.warnings([(*point, min(1., point[0] + .008), min(1., point[1] + .008)) for point in points])
        preview.clicked.connect(add_point)
        self.button(options, self.t("Dùng vùng này", "Use selection"), dialog.accept, "primary")
        self.button(options, self.t("Bỏ vùng", "Clear selection"), lambda: (self.clear_region(), dialog.reject()))
        if dialog.exec():
            if mode.isChecked() and len(points) != 4 or not mode.isChecked() and not region:
                self.error(self.t("Chưa chọn đủ vùng.", "Complete the region selection first."))
                return
            self.region = tuple(region) if not mode.isChecked() else None
            self.perspective = tuple(points) if mode.isChecked() else ()
            self.region_page = number
            self.region_mode = False
            self.refresh_region_label()

    def template_editor(self):
        row = QHBoxLayout()
        self.template_list = QComboBox()
        row.addWidget(self.template_list, 1)
        self.button(row, self.t("Nạp", "Load"), self.load_template)
        self.button(row, self.t("Lưu mẫu", "Save template"), self.save_template)
        self.button(row, self.t("Nhập JSON", "Import JSON"), self.import_template)
        self.layout_.addLayout(row)
        self.fields = QTableWidget(0, 4)
        self.fields.setHorizontalHeaderLabels([self.t("Trường", "Field"), self.t("Biểu thức", "Regex"), self.t("Trang", "Page"), self.t("Vùng", "Region")])
        self.fields.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.fields.setMinimumHeight(170)
        self.layout_.addWidget(self.fields)
        row = QHBoxLayout()
        self.button(row, self.t("Thêm trường", "Add field"), lambda: self.add_field({}))
        self.button(row, self.t("Xóa trường", "Remove field"), lambda: self.fields.removeRow(self.fields.currentRow()) if self.fields.currentRow() >= 0 else None)
        self.button(row, self.t("Gán vùng đã chọn", "Assign selected region"), self.assign_field_region)
        self.layout_.addLayout(row)
        self.refresh_templates()

    def add_field(self, field):
        row = self.fields.rowCount()
        self.fields.insertRow(row)
        for col, key in enumerate(("name", "pattern", "page", "region")):
            value = field.get(key)
            self.fields.setItem(row, col, QTableWidgetItem(json.dumps(value) if key == "region" and value is not None else
                                                           str(value) if value is not None else ""))

    def assign_field_region(self):
        if self.region is None or self.fields.currentRow() < 0:
            self.error(self.t("Chọn vùng và hàng trường trước.", "Select a region and a field row first."))
            return
        row = self.fields.currentRow()
        self.fields.item(row, 2).setText(str(self.region_page))
        self.fields.item(row, 3).setText(json.dumps(self.region))

    def field_values(self):
        fields = []
        try:
            for r in range(self.fields.rowCount()):
                name, pattern, page, region = [self.fields.item(r, c).text() for c in range(4)]
                fields.append({"name": name, "pattern": pattern, "page": int(page) if page.strip() else None,
                               "region": json.loads(region) if region.strip() else None})
        except ValueError:
            raise DocumentError("Invalid extraction page or region JSON.") from None
        return validate_fields(fields)

    def refresh_templates(self):
        self.template_list.clear()
        self.template_list.addItems(list(self.storage.templates()))

    def fill_fields(self, fields):
        self.fields.setRowCount(0)
        for field in fields:
            self.add_field(field)

    def load_template(self):
        if self.template_list.currentText():
            self.fill_fields(self.storage.templates()[self.template_list.currentText()])

    def save_template(self):
        try:
            fields = self.field_values()
            name, ok = QInputDialog.getText(self, self.t("Lưu mẫu", "Save template"), self.t("Tên mẫu", "Template name"),
                                           text=self.template_list.currentText())
            if ok and name.strip():
                valid_name = name.strip()
                self.storage.save_template(valid_name, fields)
                output = Output(self.paths.root / "templates")
                safe_name = "".join(c if c.isalnum() or c in "-_ " else "_" for c in valid_name)[:80]
                from threading import Event
                with output.staging() as staged:
                    (staged / f"{safe_name}.json").write_text(json.dumps(fields, ensure_ascii=False, indent=2), encoding="utf-8")
                    output.publish(staged, Event())
                self.refresh_templates()
                self.template_list.setCurrentText(valid_name)
        except (DocumentError, OSError) as error:
            self.error(str(error))

    def import_template(self):
        selected, _ = QFileDialog.getOpenFileName(self, self.t("Nhập mẫu", "Import template"), str(self.paths.root / "templates"), "JSON (*.json)")
        if selected:
            try:
                self.fill_fields(validate_fields(json.loads(Path(selected).read_text(encoding="utf-8-sig"))))
            except (ValueError, OSError) as error:
                self.error(str(error))

    def options(self):
        selection, password = self.pages.text(), self.password.text()
        if not self.preset:
            return Options(pages=selection, password=password)
        values = {key: check.isChecked() for key, check in self.filters.items()}
        scan_rotation = self.scan_rotation.currentData()
        values["auto_rotate"] = scan_rotation is None
        language = self.lang.text().strip() or "vie+eng"
        dpi, psm, preset = self.dpi.currentData(), self.psm.currentData(), self.preset.currentData()
        self.storage.set("ocr", dict(language=language, dpi=dpi, psm=psm, preset=preset, **values))
        return Options(selection, password, language, preset, dpi, psm, **values,
                       recover_tables=self.recover_tables is None or self.recover_tables.isChecked(),
                       debug_directory=(self.last_output / "Debug Pipeline" if self.debug_pipeline
                                        and self.debug_pipeline.isChecked() else None),
                       scan_rotation=scan_rotation,
                       crop=None if self.key == "templates" else self.region,
                       region_page=self.region_page, perspective=self.perspective,
                       region_mode=self.region_mode, regions=self.region_layouts,
                       table_strategy=self.table_strategy.currentData() if self.table_strategy else "auto")

    def export_options(self):
        values = {"quality_report": self.quality_report is not None and self.quality_report.isChecked()}
        if self.word_mode:
            values.update(layout=self.word_mode.currentData() == "layout", paper=self.paper.currentData(),
                          word_mode=self.word_mode.currentData(), font=self.font.text() or "Times New Roman",
                          font_size=self.font_size.value(),
                          margin=self.margin.value() / 25.4, alignment=self.alignment.currentData(),
                          page_breaks=self.breaks.isChecked(), include_images=self.pictures.isChecked())
        if self.sheet:
            values.update(sheet_mode=self.sheet.currentData(), source_page=self.source_page.isChecked(),
                          repeat_header=self.repeat_header.isChecked(), excel_table=self.excel_table.isChecked(),
                          excel_mode=self.excel_mode.currentData())
        if self.color:
            values.update(image_color=self.color.currentData(), image_quality=self.quality.value(),
                          image_width=self.width.value(), image_height=self.height.value())
        return ExportOptions(**values)

    def run_job(self, review=False):
        sources = self.sources.paths()
        if not sources:
            self.error(self.t("Hãy thêm tệp nguồn.", "Add a source file."))
            return
        key = self.key
        if key == "pdf" and any(path.suffix.lower() != ".pdf" for path in sources):
            self.error(self.t("Công cụ này chỉ nhận PDF.", "This tool requires PDF input."))
            return
        directory = self.last_output
        options, export_options = self.options(), self.export_options()
        if key in {"excel", "ocr"} and self.region_page and not options.pages.strip():
            options = replace(options, pages=str(self.region_page))
        kind = self.format.currentData() if self.format else "searchable"
        if options.region_mode:
            if key != "ocr" and kind not in {"docx", "xlsx", "csv", "txt"}:
                self.error(self.t("Chọn Word, Excel, CSV hoặc TXT để xuất các vùng đã chọn.",
                                  "Choose Word, Excel, CSV or TXT to export the selected regions."))
                return
            review = True
            if export_options.layout:
                export_options = replace(export_options, layout=False, word_mode="editable")
        if review and export_options.layout:
            self.error(self.t("Chọn chế độ Word có thể chỉnh sửa để kiểm tra chữ.", "Use editable Word mode to review text."))
            return
        if key == "pdf":
            op, region = self.operation.currentData(), self.region
            selection = options.pages
            if op in {"redact", "crop"} and not selection and self.region_page:
                selection = str(self.region_page)
            angle, label = self.angle.currentData(), self.label.text()
            def work(worker):
                return toolkit(op, sources, directory, selection, options.password, region, angle, label,
                               worker.stop, worker.update)
        elif key == "templates":
            try:
                fields = self.field_values()
            except DocumentError as error:
                self.error(str(error))
                return
            def work(worker):
                return extract(Documents(self.paths, worker.stop, worker.update), sources[0], directory, fields, kind, options)
        elif key == "batch":
            self.batch_grid.setRowCount(len(sources))
            for index, source in enumerate(sources):
                self.batch_grid.setItem(index, 0, QTableWidgetItem(source.name))
                self.batch_grid.setItem(index, 1, QTableWidgetItem(self.t("Đang chờ", "Queued")))
                bar = QProgressBar()
                bar.setRange(0, 100)
                self.batch_grid.setCellWidget(index, 2, bar)
            def work(worker):
                return self.batch(worker, sources, directory, kind, options, export_options)
        else:
            def work(worker):
                documents = Documents(self.paths, worker.stop, worker.update)
                if review:
                    with closing(documents.analyze(sources[0], options, review=True, pictures=kind == "docx" and export_options.include_images)) as pages:
                        if options.region_mode:
                            return list(pages)
                        result = list(islice(pages, 101))
                    if len(result) > 100:
                        raise DocumentError("Review supports up to 100 pages per job. Select a page range.")
                    return result
                return documents.convert(sources[0], directory, kind, options, export_options)
        self.start(work, (lambda result: self.open_review(result, sources[0], directory, export_options, kind, options))
                   if review else self.outputs, key, len(sources), batch=key == "batch")

    def open_review(self, pages, source, output, options, kind, recognition):
        forensic = recognition.preset == "forensic"
        def export(values, chosen, dialog):
            override = replace(options, layout=False, forensic=forensic,
                               excel_mode="audit" if forensic else options.excel_mode)
            def work(worker):
                return Documents(self.paths, worker.stop, worker.update).export_review(values, source.name, output, chosen, override)
            self.start(work, self.outputs, "review", 1, dialog=dialog)
        def retry(page, boxes, settings, apply, dialog):
            def work(worker):
                return Documents(self.paths, worker.stop, worker.update).rerecognize(
                    source, page, boxes, recognition.password, *settings)
            self.start(work, apply, dialog=dialog)
        def retry_region(page, settings, apply, dialog):
            language, dpi = settings
            scoped = replace(recognition, language=language, dpi=dpi, preset="custom", force_ocr=True)
            def work(worker):
                documents = Documents(self.paths, worker.stop, worker.update)
                with closing(documents.analyze_regions(source, scoped, review=True,
                                                       only=(page.number, page.region_index))) as results:
                    return next(results)
            self.start(work, apply, dialog=dialog)

        def show_source(page, parent):
            dialog = DocumentPreview(source, recognition.password, self.t, parent, editable=False,
                                     layouts=recognition.regions, initial_page=page.number,
                                     focus_region=page.region_index - 1)
            dialog.exec()
            dialog.deleteLater()
        dictionary_path = self.paths.root / "config" / "ocr-dictionary.txt"
        try:
            if dictionary_path.is_file() and dictionary_path.stat().st_size <= 1_000_000:
                dictionary = dictionary_path.read_text(encoding="utf-8-sig").splitlines()
            else:
                dictionary = []
        except (OSError, UnicodeError):
            dictionary = []
            self.status.setText(self.t("Không đọc được từ điển OCR cục bộ.", "Could not load the local OCR dictionary."))
        self.review = Review(pages, self.language, export, self, retry=retry, recognition=recognition,
                             dictionary=dictionary, retry_region=retry_region if recognition.region_mode else None,
                             show_source=show_source)
        if kind in {"docx", "xlsx", "csv", "txt"}:
            self.review.formats.setCurrentText(kind.upper())
        if kind == "xlsx" and not recognition.region_mode:
            self.review.tabs.setCurrentIndex(1)
        self.review.show()

    def batch(self, worker, sources, directory, kind, options, export_options):
        rows, outputs = [], []
        quality_states = set()
        for index, source in enumerate(sources):
            try:
                worker.checkpoint()
                def progress(current, total):
                    worker.file_progress.emit(index, current, total)
                    worker.progress.emit(round(100 * (index + current / max(total, 1)) / len(sources)), 100)
                    worker.checkpoint()
                files = Documents(self.paths, worker.stop, progress).convert(source, directory, kind, options, export_options)
                outputs.extend(files)
                quality = output_status(files)
                quality_states.add(quality)
                state = {"success": "OK", "needs_review": "Needs review", "partial": "Partial"}[quality]
                detail = ", ".join(file.name for file in files)
            except Cancelled:
                state, detail = "Cancelled", ""
            except Exception as error:
                state, detail = "Error", str(error)
            worker.notice.emit(index, state if not detail or state == "OK" else f"{state}: {detail}")
            rows.append((source.name, state, detail))
            if worker.stop.is_set():
                rows.extend((rest.name, "Cancelled", "") for rest in sources[index + 1:])
                for pending in range(index + 1, len(sources)):
                    worker.notice.emit(pending, "Cancelled")
                break
        output = Output(directory)
        from threading import Event
        with output.staging() as stage:
            with (stage / "batch-report.csv").open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(("File", "Status", "Details"))
                writer.writerows([csv_safe(entry) for entry in row] for row in rows)
            outputs.extend(output.publish(stage, Event()))
        status = next((state for state in ("partial", "needs_review") if state in quality_states), "success")
        return OutputFiles(outputs, status)

    def start(self, work, done, operation=None, count=0, *, batch=False, dialog=None):
        if self.thread:
            return
        task = self.storage.start(operation, count) if operation else None
        self.job_outcome = "error"
        self.thread = QThread(self)
        self.worker = Worker(work)
        worker, thread = self.worker, self.thread
        self.job_stop = worker.stop
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self.set_progress)
        if batch:
            worker.notice.connect(self.batch_notice)
            worker.file_progress.connect(self.batch_progress)
        self.job_result = None
        self.job_done = done
        self.job_dialog = dialog
        self.job_task = task
        worker.result.connect(self.receive_result)
        worker.failed.connect(self.receive_error)
        worker.cancelled.connect(self.receive_cancel)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(self.job_finished, Qt.ConnectionType.QueuedConnection)
        thread.finished.connect(thread.deleteLater)
        self.nav.setEnabled(False)
        self.scroll.setEnabled(False)
        if dialog:
            dialog.setEnabled(False)
        self.pause.setEnabled(batch)
        self.cancel.setEnabled(True)
        self.progress.setRange(0, 0)
        self.status.setText(self.t("Đang xử lý…", "Processing…"))
        thread.start()

    @Slot()
    def job_finished(self):
        # Qt emits finished before the native thread has fully returned.
        thread = self.thread
        thread.wait()
        self.thread = self.worker = None
        self.nav.setEnabled(True)
        self.scroll.setEnabled(True)
        if self.job_dialog:
            self.job_dialog.setEnabled(True)
        self.pause.setEnabled(False)
        self.cancel.setEnabled(False)
        self.pause.setText(self.t("Tạm dừng", "Pause"))
        self.progress.setRange(0, 100)
        self.progress.setValue(100 if self.job_outcome == "done" else 0)
        self.storage.finish(self.job_task, self.job_outcome)
        if self.job_outcome == "done":
            self.status.setText(self.t("Hoàn thành", "Completed"))
            self.job_done(self.job_result)
        elif self.job_outcome == "cancelled":
            self.status.setText(self.t("Đã hủy", "Cancelled"))
            if self.job_result:
                self.outputs(self.job_result)
        else:
            self.status.setText(self.t("Lỗi xử lý", "Processing error"))
            self.error(self.job_result)

    @Slot(object)
    def receive_result(self, result):
        self.job_outcome = "cancelled" if self.job_stop.is_set() else "done"
        self.job_result = result

    @Slot(str)
    def receive_error(self, error):
        self.job_outcome, self.job_result = "error", error

    @Slot()
    def receive_cancel(self):
        self.job_outcome = "cancelled"

    @Slot(int, str)
    def batch_notice(self, index, text):
        self.batch_grid.item(index, 1).setText(text)
        if text == "OK":
            self.batch_progress(index, 100, 100)

    @Slot(int, int, int)
    def batch_progress(self, index, current, total):
        bar = self.batch_grid.cellWidget(index, 2)
        bar.setRange(0, total)
        bar.setValue(current)

    @Slot(int, int)
    def set_progress(self, current, total):
        self.progress.setRange(0, total)
        self.progress.setValue(current)

    def toggle_pause(self):
        if self.worker:
            paused = self.worker.paused
            if paused.is_set():
                paused.clear()
                self.pause.setText(self.t("Tạm dừng", "Pause"))
                self.status.setText(self.t("Đang xử lý…", "Processing…"))
            else:
                paused.set()
                self.pause.setText(self.t("Tiếp tục", "Resume"))
                self.status.setText(self.t("Đang chờ điểm tạm dừng…", "Waiting for pause checkpoint…"))

    def cancel_job(self):
        if self.worker:
            self.worker.stop.set()
            self.status.setText(self.t("Đang hủy…", "Cancelling…"))

    def outputs(self, paths):
        if not paths:
            return
        state = output_status(paths)
        prefix = {"success": self.t("Kết quả", "Output"),
                  "needs_review": self.t("Đã xuất, cần đối chiếu", "Exported, review needed"),
                  "partial": self.t("Cần đối chiếu · kiểm tra vùng, chiều xoay và OCR lại các ô khó đọc",
                                    "Review needed · check area, orientation and retry low-quality cells")}[state]
        self.status.setText(prefix + " · " + (paths[0].name if len(paths) == 1 else f"{len(paths)} " + self.t("tệp", "files")))
        message = QMessageBox(self)
        message.setWindowTitle("Document Converter Pro")
        message.setText(self.status.text())
        message.setInformativeText("\n".join(path.name for path in paths[:8]))
        open_dir = message.addButton(self.t("Mở thư mục", "Open folder"), QMessageBox.ButtonRole.ActionRole)
        message.addButton(QMessageBox.StandardButton.Close)
        message.exec()
        if message.clickedButton() == open_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths[0].parent)))

    def error(self, message):
        alert = QMessageBox(self)
        alert.setIcon(QMessageBox.Icon.Warning)
        alert.setWindowTitle("Document Converter Pro")
        alert.setTextFormat(Qt.TextFormat.PlainText)
        alert.setText(message)
        alert.exec()

    def closeEvent(self, event):
        if self.thread:
            self.cancel_job()
            event.ignore()
        else:
            event.accept()
