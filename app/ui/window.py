"""Desktop navigation, conversion settings and job coordination."""
import csv
import json
from contextlib import closing
from dataclasses import replace
from itertools import islice
from pathlib import Path

from PySide6.QtCore import QDateTime, QSize, QThread, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog,
                               QFrame, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog,
                               QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
                               QMessageBox, QProgressBar, QPushButton, QScrollArea, QSizePolicy,
                               QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from app.core.models import Cancelled, DocumentError, ExportOptions, Options, Paths
from app.database.storage import Storage
from app.exporters.office import csv_safe
from app.services.documents import Documents, IMAGE_FORMATS, Output
from app.core.quality import OutputFiles, output_status
from app.services.extraction import extract, validate_fields
from app.ui.pdf_tools import PdfTools
from app.ui.pdf_workflow import PdfWorkflow
from app.ui.document_preview import DocumentPreview
from app.ui.preview import Preview
from app.ui.results import Results
from app.ui.review import Review
from app.ui.widgets import (FORMATS, RecognitionLanguage, card, form_layout, label, line_icon,
                            localized_error, menu_button, stylesheet)
from app.workers.worker import Worker

NAVIGATION = [
    ("home", "Trang chủ", "Home", "Chuyển đổi và số hóa tài liệu ngay trên máy tính.",
     "Convert and digitize documents on this computer."),
    ("word", "PDF sang Word", "PDF to Word", "Chuyển văn bản, hình ảnh và bố cục PDF thành tài liệu Word.",
     "Convert PDF text, images and layout into a Word document."),
    ("excel", "PDF sang Excel", "PDF to Excel", "Tách bảng dữ liệu từ PDF hoặc bản quét để dùng trong Excel.",
     "Extract tables from PDFs or scans for use in Excel."),
    ("ocr", "Nhận dạng văn bản", "OCR Studio", "Đọc chữ và bảng từ bản quét, rồi kiểm tra trước khi xuất.",
     "Read text and tables from scans, then check them before exporting."),
    ("pdf", "Công cụ PDF", "PDF Toolkit", "Gộp, tách hoặc chỉnh sửa các trang của tài liệu PDF.",
     "Merge, split or edit pages in a PDF."),
    ("image", "Chuyển đổi ảnh", "Image Converter", "Đổi định dạng hoặc xuất từng trang tài liệu thành ảnh.",
     "Change formats or save individual document pages as images."),
    ("search", "PDF có thể tìm kiếm", "Searchable PDF", "Thêm lớp văn bản để tìm kiếm và sao chép chữ trong PDF.",
     "Add a text layer so PDF text can be searched and copied."),
    ("batch", "Xử lý hàng loạt", "Batch Processing", "Áp dụng cùng một cấu hình cho nhiều tài liệu.",
     "Apply the same settings to several documents."),
    ("templates", "Mẫu trích xuất", "Extraction Templates", "Trích xuất các trường dữ liệu theo mẫu đã lưu.",
     "Extract fields from documents using a saved template."),
    ("history", "Lịch sử", "History", "Xem trạng thái các tác vụ đã ghi lại trên máy này.",
     "View the status of jobs recorded on this computer."),
    ("settings", "Cài đặt", "Settings", "Tùy chỉnh ngôn ngữ, giao diện và lịch sử tác vụ.",
     "Choose your language, appearance and job history preferences."),
]


class BatchOutput(OutputFiles):
    def __init__(self, paths, status, source_by_output):
        super().__init__(paths, status)
        self.source_by_output = source_by_output


class SourceList(QListWidget):
    rejected = Signal(int)

    def __init__(self, multiple, extensions, empty_text, parent=None):
        super().__init__(parent)
        self.multiple = multiple
        self.extensions = extensions
        self.setObjectName("sources")
        self.setAcceptDrops(True)
        self.setSelectionMode(self.SelectionMode.ExtendedSelection if multiple else self.SelectionMode.SingleSelection)
        self.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.setFixedHeight(120 if multiple else 87)
        self.empty = label(empty_text, "summary", wrap=True)
        self.empty.setParent(self.viewport())
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAccessibleDescription(empty_text)
        self.model().rowsInserted.connect(self.refresh_empty)
        self.model().rowsRemoved.connect(self.refresh_empty)
        self.refresh_empty()

    def paths(self):
        return [self.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.count())]

    def add_paths(self, candidates):
        valid, skipped = [], 0
        for path in candidates:
            if path.suffix.lower() in self.extensions and path.is_file():
                valid.append(path.resolve())
            else:
                skipped += 1
        if skipped:
            self.rejected.emit(skipped)
        if valid and not self.multiple:
            if valid[:1] == self.paths():
                return
            self.clear()
            valid = valid[:1]
        existing = set(self.paths())
        for path in dict.fromkeys(valid):
            if path not in existing:
                item = QListWidgetItem(path.name)
                item.setData(Qt.ItemDataRole.UserRole, path)
                item.setToolTip(str(path))
                self.addItem(item)
        if self.currentRow() < 0 and self.count():
            self.setCurrentRow(0)

    def refresh_empty(self, *_):
        empty = self.count() == 0
        self.setProperty("empty", empty)
        self.empty.setVisible(empty)
        self.style().unpolish(self)
        self.style().polish(self)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.empty.setGeometry(self.viewport().rect().adjusted(6, 0, -6, 0))

    def remove_selected(self):
        for row in sorted((self.row(item) for item in self.selectedItems()), reverse=True):
            self.takeItem(row)
        if self.count() and not self.selectedItems():
            self.setCurrentRow(max(self.currentRow(), 0))

    def shift_current(self, delta):
        row = self.currentRow()
        if row >= 0 and 0 <= row + delta < self.count():
            item = self.takeItem(row)
            self.insertItem(row + delta, item)
            self.setCurrentRow(row + delta)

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
        self.last_result = None
        self.result_dialog = None
        self.workspace_grid = None
        self.fields = None
        self.setWindowTitle("Document Converter Pro")
        available = self.screen().availableGeometry()
        self.resize(min(1190, available.width() - 32), min(765, available.height() - 50))
        self.setMinimumSize(650, 360)
        self.nav = QListWidget()
        self.nav.setObjectName("navigation")
        self.nav.setIconSize(QSize(18, 18))
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.setUniformItemSizes(True)
        self.nav.currentRowChanged.connect(self.show_tool)
        self.sidebar = QWidget()
        self.sidebar.setObjectName("sidebar")
        self.rail_compact = None
        side = self.rail_layout = QVBoxLayout(self.sidebar)
        side.setContentsMargins(13, 23, 13, 15)
        side.setSpacing(10)
        self.brand = label("Document\nConverter Pro", "brand")
        self.brand.setMinimumWidth(0)
        self.brand.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        side.addWidget(self.brand)
        self.brand_icon = label("")
        self.brand_icon.setPixmap(line_icon("word", "#AEE0D4").pixmap(QSize(23, 23)))
        self.brand_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.brand_icon.setToolTip("Document Converter Pro")
        side.addWidget(self.brand_icon)
        self.rail_heading = label("", "railLabel")
        side.addWidget(self.rail_heading)
        side.addWidget(self.nav, 1)
        self.offline = label("", "railLabel")
        side.addWidget(self.offline)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.status = label("", wrap=True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setFixedWidth(104)
        self.footer = QFrame()
        self.footer.setObjectName("footer")
        footer = QVBoxLayout(self.footer)
        footer.setContentsMargins(13, 8, 13, 8)
        footer.setSpacing(6)
        state = QHBoxLayout()
        state.addWidget(self.status, 1)
        state.addWidget(self.progress)
        self.pause = self.button(state, "", self.toggle_pause)
        self.cancel = self.button(state, "", self.cancel_job, "danger")
        footer.addLayout(state)
        self.action_row = QWidget()
        actions = QHBoxLayout(self.action_row)
        actions.setContentsMargins(0, 0, 0, 0)
        self.results_button = self.button(actions, "", self.show_results)
        actions.addStretch()
        self.review_button = self.button(actions, "", lambda: self.run_job(True))
        self.convert_button = self.button(actions, "", lambda: self.run_job(self.key == "ocr"), "primary")
        footer.addWidget(self.action_row)
        self.pause.setEnabled(False)
        self.cancel.setEnabled(False)
        self.pause.hide()
        self.cancel.hide()
        self.progress.hide()
        body = QVBoxLayout()
        body.setContentsMargins(22, 17, 22, 15)
        body.setSpacing(9)
        body.addWidget(self.scroll, 1)
        body.addWidget(self.footer)
        root = QWidget()
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.sidebar)
        layout.addLayout(body, 1)
        self.setCentralWidget(root)
        QShortcut(QKeySequence.StandardKey.Open, self, activated=lambda: self.invoke(self.add_button))
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=lambda: self.invoke(self.convert_button))
        QShortcut(QKeySequence("Ctrl+Shift+Return"), self, activated=lambda: self.invoke(self.review_button))
        QShortcut(QKeySequence("Ctrl+P"), self, activated=lambda: self.invoke(self.preview_button))
        self.translate(0)

    @staticmethod
    def invoke(button):
        if button is not None and button.isEnabled() and not button.isHidden():
            button.click()

    def t(self, vi, en):
        return vi if self.language == "vi" else en

    def translate(self, selected):
        self.nav.blockSignals(True)
        self.nav.clear()
        for key, vi, en, *_ in NAVIGATION:
            item = QListWidgetItem(line_icon(key, "#AEE0D4"), self.t(vi, en))
            item.setToolTip(self.t(vi, en))
            item.setData(Qt.ItemDataRole.AccessibleTextRole, self.t(vi, en))
            self.nav.addItem(item)
        self.nav.setCurrentRow(selected)
        self.nav.blockSignals(False)
        self.pause.setText(self.t("Tạm dừng", "Pause"))
        self.cancel.setText(self.t("Hủy tác vụ", "Cancel job"))
        self.results_button.setText(self.t("Kết quả gần nhất", "Latest output"))
        self.review_button.setText(self.t("Kiểm tra trước khi lưu", "Review before saving"))
        self.review_button.setToolTip(self.t("Kiểm tra và chỉnh sửa văn bản hoặc bảng trước khi xuất. Ctrl+Shift+Enter",
                                            "Check and edit text or tables before exporting. Ctrl+Shift+Enter"))
        self.convert_button.setToolTip("Ctrl+Enter")
        self.rail_heading.setText(self.t("CÔNG CỤ TÀI LIỆU", "DOCUMENT TOOLS"))
        self.offline.setText(self.t("●  Hoạt động ngoại tuyến", "●  Works offline"))
        self.setStyleSheet(stylesheet(self.dark))
        self.rail_compact = None
        self.show_tool(selected)
        self.reflow()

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
        self.key, vi, en, details_vi, details_en = NAVIGATION[index]
        previous_tools = getattr(self, "pdf_tools", None)
        if previous_tools and previous_tools.session:
            previous_tools.session[1].deleteLater()
        self.pdf_tools = None
        screen = QWidget()
        screen.setObjectName("workspace")
        self.scroll.setWidget(screen)
        self.layout_ = QVBoxLayout(screen)
        self.layout_.setContentsMargins(4, 4, 8, 10)
        self.layout_.setSpacing(10)
        self.layout_.addWidget(label(self.t(vi, en), "title"))
        self.layout_.addWidget(label(self.t(details_vi, details_en), wrap=True))
        self.region, self.region_page, self.perspective = None, None, ()
        self.region_mode, self.region_layouts = False, ()
        self.fields, self.batch_grid = None, None
        self.add_button = self.preview_button = self.sources = None
        self.workspace_grid = None
        self.status.setText(self.t("Sẵn sàng", "Ready"))
        conversion = self.key not in {"home", "settings", "history"}
        self.convert_button.setVisible(conversion)
        self.review_button.setVisible(self.key in {"word", "excel"})
        self.results_button.setVisible(self.last_result is not None)
        self.action_row.setVisible(conversion or self.last_result is not None)
        if self.key == "home":
            self.home()
        elif self.key == "settings":
            self.settings()
        elif self.key == "history":
            self.history()
        else:
            self.conversion_form()
        if self.key != "history":
            self.layout_.addStretch(1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.reflow()

    def reflow(self):
        if not hasattr(self, "sidebar"):
            return
        compact = self.width() < 795
        self.sidebar.setFixedWidth(62 if compact else 211)
        if compact != self.rail_compact:
            self.rail_compact = compact
            self.rail_layout.setContentsMargins(10 if compact else 13, 23, 10 if compact else 13, 15)
            self.brand.setVisible(not compact)
            self.brand_icon.setVisible(compact)
            self.rail_heading.setVisible(not compact)
            self.offline.setVisible(not compact)
            for index in range(self.nav.count()):
                item = self.nav.item(index)
                item.setText("" if compact else item.toolTip())
                item.setSizeHint(QSize(38 if compact else 150, 34))
        if self.workspace_grid is None:
            return
        wide = self.width() >= 1020
        if wide != self.workspace_wide:
            self.workspace_wide = wide
            for widget in (self.sources_panel, self.basics_panel, self.preview_panel):
                self.workspace_grid.removeWidget(widget)
            for widget in (self.ocr_panel, self.export_panel):
                self.advanced_grid.removeWidget(widget)
            self.workspace_grid.addWidget(self.sources_panel, 0, 0)
            self.workspace_grid.addWidget(self.basics_panel, 0 if wide else 1, 1 if wide else 0, 2 if wide else 1, 1)
            self.workspace_grid.addWidget(self.preview_panel, 1 if wide else 2, 0)
            self.advanced_grid.addWidget(self.ocr_panel, 0, 0)
            self.advanced_grid.addWidget(self.export_panel, 0 if wide else 1, 1 if wide else 0)
            for grid in (self.workspace_grid, self.advanced_grid):
                grid.setColumnStretch(0, 1)
                grid.setColumnStretch(1, int(wide))

    def home(self):
        grid = QGridLayout()
        grid.setSpacing(9)
        for position, index in enumerate((1, 2, 3, 4, 5, 6, 7, 8)):
            key, vi, en, *_ = NAVIGATION[index]
            tile = QPushButton(self.t(vi, en))
            tile.setIcon(line_icon(key, "#77D3B8" if self.dark else "#116A58"))
            tile.setObjectName("homecard")
            tile.clicked.connect(lambda checked=False, row=index: self.nav.setCurrentRow(row))
            grid.addWidget(tile, position // 2, position % 2)
        self.layout_.addLayout(grid)
        row = QHBoxLayout()
        self.button(row, self.t("Mở thư mục kết quả", "Open output folder"), self.open_output)
        row.addStretch()
        self.layout_.addLayout(row)

    def note(self, text):
        widget = label(text, wrap=True)
        self.layout_.addWidget(widget)
        return widget

    def settings(self):
        panel, layout = card(self.t("Tùy chọn ứng dụng", "Application preferences"))
        self.layout_.addWidget(panel)
        lang = QComboBox()
        lang.addItem("Tiếng Việt", "vi")
        lang.addItem("English", "en")
        lang.setCurrentIndex(0 if self.language == "vi" else 1)
        dark = QCheckBox(self.t("Chế độ tối", "Dark mode"))
        dark.setChecked(self.dark)
        history = QCheckBox(self.t("Lưu lịch sử tác vụ", "Save job history"))
        history.setChecked(self.storage.get("history", False))
        form = form_layout()
        form.addRow(self.t("Ngôn ngữ giao diện", "Interface language"), lang)
        form.addRow(dark)
        form.addRow(history)
        layout.addLayout(form)
        def save():
            self.language, self.dark = lang.currentData(), dark.isChecked()
            self.storage.set("language", self.language)
            self.storage.set("dark", self.dark)
            self.storage.set("history", history.isChecked())
            self.translate(10)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.button(actions, self.t("Lưu cài đặt", "Save settings"), save, "primary")
        self.button(actions, self.t("Mở thư mục nhận dạng", "Open OCR models folder"),
                    lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.paths.root / "models"))))
        actions.addStretch()
        layout.addWidget(label(self.t("Các gói ngôn ngữ nhận dạng nằm trong models/tessdata.",
                                      "OCR language files are stored in models/tessdata."), wrap=True))

    def history(self):
        grid = QTableWidget(0, 4)
        grid.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        grid.setHorizontalHeaderLabels([self.t("Thời gian", "Time"), self.t("Công cụ", "Tool"),
                                       self.t("Trạng thái", "Status"), self.t("Tệp", "Files")])
        grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        entries = self.storage.history()
        names = {key: self.t(vi, en) for key, vi, en, *_ in NAVIGATION}
        names["review"] = self.t("Lưu kết quả kiểm tra", "Save reviewed results")
        statuses = {"running": self.t("Đang xử lý", "Processing"), "done": self.t("Hoàn thành", "Completed"),
                    "cancelled": self.t("Đã hủy", "Cancelled"), "error": self.t("Lỗi", "Error"),
                    "interrupted": self.t("Bị gián đoạn", "Interrupted")}
        grid.setRowCount(len(entries))
        for r, row in enumerate(entries):
            time, tool, state, count = row
            date = QDateTime.fromString(time, Qt.DateFormat.ISODateWithMs).toLocalTime().toString("dd/MM/yyyy HH:mm")
            for c, text in enumerate((date, names.get(tool, tool), statuses.get(state, state), str(count))):
                grid.setItem(r, c, QTableWidgetItem(text))
        empty = label(self.t("Chưa có tác vụ được ghi lại. Có thể bật lưu lịch sử trong Cài đặt.",
                             "No jobs recorded. You can enable job history in Settings."), wrap=True)
        empty.setVisible(not entries)
        self.layout_.addWidget(empty)
        self.layout_.addWidget(grid, 1)
        def clear():
            confirm = QMessageBox(self)
            confirm.setWindowTitle(self.t("Xóa lịch sử", "Clear history"))
            confirm.setIcon(QMessageBox.Icon.Question)
            confirm.setText(self.t("Xóa toàn bộ lịch sử tác vụ trên máy này?", "Clear all job history on this computer?"))
            accept = confirm.addButton(self.t("Xóa lịch sử", "Clear history"), QMessageBox.ButtonRole.DestructiveRole)
            cancel = confirm.addButton(self.t("Hủy", "Cancel"), QMessageBox.ButtonRole.RejectRole)
            confirm.setDefaultButton(cancel)
            confirm.exec()
            if confirm.clickedButton() is accept:
                self.storage.clear_history()
                grid.setRowCount(0)
                empty.show()
                delete.setEnabled(False)
        row = QHBoxLayout()
        delete = self.button(row, self.t("Xóa lịch sử", "Clear history"), clear, "danger")
        delete.setEnabled(bool(entries))
        row.addStretch()
        self.layout_.addLayout(row)

    def combo(self, form, label, choices, default=None):
        control = QComboBox()
        control.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        control.setMinimumContentsLength(12)
        control.setAccessibleName(label)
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
        t = self.t
        self.workspace_grid = QGridLayout()
        self.workspace_grid.setSpacing(10)
        self.workspace_wide = None
        self.layout_.addLayout(self.workspace_grid)
        self.sources_panel, sources = card(t("Tài liệu nguồn", "Source documents"))
        drop = t("Kéo thả tệp PDF vào đây", "Drop PDF files here") if tabs == "pdf" else t(
            "Kéo thả PDF hoặc ảnh vào đây", "Drop PDFs or images here")
        self.sources = SourceList(tabs in {"batch", "pdf"}, {".pdf"} if tabs == "pdf" else IMAGE_FORMATS | {".pdf"}, drop)
        self.sources.rejected.connect(lambda count: self.status.setText(
            t(f"Bỏ qua {count} mục không phải tài liệu được hỗ trợ.", f"Skipped {count} unsupported items.")))
        self.sources.setAccessibleName(t("Danh sách tài liệu nguồn", "Source document list"))
        sources.addWidget(self.sources)
        self.source_count = label("")
        row = QHBoxLayout()
        self.add_button = self.button(row, t("Thêm tài liệu", "Add documents"), self.choose_files)
        self.add_button.setIcon(line_icon("plus", "#77D3B8" if self.dark else "#116A58"))
        self.add_button.setToolTip(t("Chọn tài liệu trên máy. Ctrl+O", "Choose local documents. Ctrl+O"))
        row.addStretch()
        self.remove_button = self.button(row, t("Bỏ tệp", "Remove"), self.sources.remove_selected, "danger")
        self.remove_button.setToolTip(t("Bỏ tài liệu đã chọn khỏi danh sách. Delete", "Remove selected sources. Delete"))
        self.source_menu = None
        if tabs == "pdf":
            self.pdf_source_order = [self.button(row, text, lambda _, d=delta: self.sources.shift_current(d))
                                     for text, delta in ((t("Lên", "Up"), -1), (t("Xuống", "Down"), 1))]
        if self.sources.multiple:
            self.source_menu = menu_button(t("Tệp", "Files"), [
                *([(t("Thêm cả thư mục…", "Add a folder…"), self.choose_folder)] if tabs == "batch" else []),
                (t("Xóa danh sách", "Clear list"), self.sources.clear),
            ])
            row.addWidget(self.source_menu)
        sources.addLayout(row)
        sources.addWidget(self.source_count)
        self.sources.model().rowsInserted.connect(self.clear_region)
        self.sources.model().rowsRemoved.connect(self.clear_region)
        self.sources.model().rowsInserted.connect(self.refresh_sources)
        self.sources.model().rowsRemoved.connect(self.refresh_sources)
        self.sources.itemSelectionChanged.connect(self.refresh_sources)
        self.sources.itemDoubleClicked.connect(self.region_dialog)
        remove = QShortcut(QKeySequence.StandardKey.Delete, self.sources, activated=self.sources.remove_selected)
        remove.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)

        self.preview_panel, preview_layout = card(t("Xem trước", "Preview"))
        preview_row = QHBoxLayout()
        region_editor = tabs in {"ocr", "word", "excel", "image"}
        self.preview_button = self.button(preview_row, t("Xem và chọn vùng", "View and select regions") if region_editor
                                          else t("Xem tài liệu", "View document"), self.region_dialog)
        self.preview_button.setIcon(line_icon("preview", "#77D3B8" if self.dark else "#116A58"))
        self.preview_button.setToolTip(t("Mở tài liệu gốc. Ctrl+P", "Open the source document. Ctrl+P"))
        self.region_menu = None
        if tabs != "batch":
            region_actions = [(t("Chọn một vùng…", "Select one region…"), self.single_region_dialog)]
            if region_editor:
                region_actions.append((t("Hiệu chỉnh phối cảnh…", "Correct perspective…"),
                                       lambda: self.single_region_dialog(perspective=True)))
            region_actions.append((t("Bỏ lựa chọn vùng", "Clear region selection"), self.clear_region))
            self.region_menu = menu_button(t("Vùng xử lý", "Regions"), region_actions)
            preview_row.addWidget(self.region_menu)
        preview_row.addStretch()
        preview_layout.addLayout(preview_row)
        self.region_label = label("", "summary", wrap=True)
        preview_layout.addWidget(self.region_label)
        self.region_label.hide()
        self.basics_panel, basics = card(t("Thiết lập cơ bản", "Basic settings"))
        self.form = form = form_layout()
        basics.addLayout(form)
        self.format = self.operation = self.preset = self.lang = self.dpi = self.psm = None
        self.angle = self.label = self.table_strategy = self.paper = self.word_font = self.font_size = None
        self.word_mode = self.margin = self.alignment = self.breaks = self.pictures = self.sheet = None
        self.source_page = self.repeat_header = self.excel_table = self.excel_mode = None
        self.color = self.quality = self.image_width = self.image_height = None
        self.quality_report = self.debug_pipeline = self.recover_tables = None
        self.filters = {}
        if tabs == "pdf":
            self.pdf_tools = PdfTools(self, basics, form)
        formats = {
            "word": ("docx",), "excel": ("xlsx", "csv"), "templates": ("xlsx", "csv", "json"),
            "batch": ("docx", "xlsx", "csv", "txt", "png", "jpg", "tiff", "pdf", "searchable"),
        }
        if tabs == "image":
            formats[tabs] = formats["batch"]
        if tabs in formats:
            self.format = self.combo(form, t("Đầu ra", "Output format"),
                                     [(key, t(*FORMATS[key])) for key in formats[tabs]],
                                     "png" if tabs == "image" else None)
        elif tabs in {"ocr", "search"}:
            form.addRow(t("Đầu ra", "Output format"),
                        label(t(*FORMATS["searchable"]) if tabs == "search"
                              else t("Chọn khi lưu kết quả", "Choose when saving results"), wrap=True))
        self.pages = QLineEdit()
        self.pages.setPlaceholderText(t("Tất cả · ví dụ 1,3-5", "All · e.g. 1,3-5"))
        self.pages.setToolTip(t("Để trống để xử lý tất cả trang. Dùng dấu phẩy để chọn nhiều trang hoặc khoảng trang.",
                                "Leave blank for all pages. Separate pages or page ranges with commas."))
        form.addRow(t("Trang xử lý", "Pages"), self.pages)

        self.advanced_button = self.button(self.layout_, "", self.toggle_advanced, "disclosure")
        self.advanced_button.setCheckable(True)
        self.advanced_body = QWidget()
        self.advanced_grid = QGridLayout(self.advanced_body)
        self.advanced_grid.setContentsMargins(0, 0, 0, 0)
        self.advanced_grid.setSpacing(10)
        self.ocr_panel, ocr = card(t("Nhận dạng và tài liệu", "Recognition and source"))
        self.ocr_form = form_layout()
        ocr.addLayout(self.ocr_form)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText(t("Chỉ dùng khi PDF được khóa", "Only for protected PDFs"))
        self.ocr_form.addRow(t("Mật khẩu PDF", "PDF password"), self.password)
        if tabs != "pdf":
            self.ocr_fields(form, self.ocr_form)
        ocr.addStretch()

        self.dest = QLineEdit(str(self.last_output))
        self.dest.setMinimumWidth(70)
        self.dest.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.dest.setReadOnly(True)
        self.dest.setToolTip(str(self.last_output))
        self.dest.setCursorPosition(len(self.dest.text()))
        destination = QHBoxLayout()
        destination.addWidget(self.dest, 1)
        change = self.button(destination, t("Đổi…", "Change…"), self.select_output)
        change.setAccessibleName(t("Đổi thư mục lưu kết quả", "Change output folder"))
        open_folder = self.button(destination, t("Mở", "Open"), self.open_output)
        open_folder.setAccessibleName(t("Mở thư mục lưu kết quả", "Open output folder"))
        form.addRow(t("Thư mục lưu", "Save folder"), destination)
        basics.addStretch()
        self.export_panel, export = card(t("Định dạng và báo cáo", "Formatting and reports"))
        self.export_form = form_layout()
        export.addLayout(self.export_form)
        export.addStretch()
        self.layout_.addWidget(self.advanced_body)
        self.toggle_advanced(False)
        if tabs not in {"pdf", "templates"}:
            self.quality_report = QCheckBox(t("Lưu báo cáo chất lượng", "Save quality report"))
            self.quality_report.setToolTip(t("Tạo thêm tệp .quality.json để tra các vùng cần kiểm tra sau khi xuất.",
                                             "Create a .quality.json file with areas to check after export."))
            self.export_form.addRow(self.quality_report)
        if tabs in {"word", "excel", "image", "ocr", "batch"}:
            self.recover_tables = QCheckBox(t("Tối ưu bảng từ bản quét", "Improve scanned tables"))
            self.recover_tables.setChecked(True)
            self.recover_tables.setToolTip(t("Tự chọn độ phân giải và bộ lọc cho từng ô khó đọc. Có thể mất thêm thời gian.",
                                              "Choose resolution and filters for hard-to-read cells. This may take longer."))
            self.ocr_form.addRow(self.recover_tables)
            self.debug_pipeline = QCheckBox(t("Lưu dữ liệu chẩn đoán", "Save diagnostic data"))
            self.debug_pipeline.setToolTip(t("Lưu ảnh trung gian và dữ liệu OCR thô trong thư mục Debug Pipeline.",
                                               "Save intermediate images and raw OCR in the Debug Pipeline folder."))
            self.export_form.addRow(self.debug_pipeline)
        if tabs in ("word", "image", "batch"):
            self.word_fields(self.export_form)
        if tabs in ("excel", "ocr", "image", "batch"):
            self.excel_fields(self.export_form)
        if tabs in ("image", "batch"):
            self.image_fields(self.export_form)
        if tabs == "templates":
            self.template_editor()
        if tabs == "batch":
            panel, progress_layout = card(t("Tiến độ từng tài liệu", "Per-document progress"))
            self.batch_grid = QTableWidget(0, 3)
            self.batch_grid.setHorizontalHeaderLabels([self.t("Tệp", "File"), self.t("Trạng thái", "Status"), self.t("Tiến độ", "Progress")])
            self.batch_grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
            self.batch_grid.setMinimumHeight(150)
            self.batch_grid.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            progress_layout.addWidget(self.batch_grid)
            self.layout_.insertWidget(self.layout_.indexOf(self.advanced_button), panel)
        actions = {"ocr": ("Nhận dạng và kiểm tra", "Recognize and review"),
                   "pdf": ("Áp dụng thao tác", "Apply operation"),
                   "templates": ("Trích xuất dữ liệu", "Extract data")}
        self.convert_button.setText(t(*actions.get(tabs, ("Bắt đầu chuyển đổi", "Start conversion"))))
        self.convert_button.setIcon(line_icon("arrow", "#FFFFFF"))
        if self.format:
            self.format.currentIndexChanged.connect(self.update_form)
        order = [
            self.add_button, self.sources, self.remove_button, self.source_menu, self.operation or self.format,
            self.angle, self.label, self.pages, self.lang, self.preset, self.dest, change, open_folder,
            self.preview_button, self.region_menu, self.advanced_button, self.password,
            self.scan_rotation if self.preset else None, self.dpi, self.psm, *self.filters.values(),
            self.recover_tables, self.quality_report, self.debug_pipeline, self.word_mode, self.paper, self.word_font,
            self.font_size, self.margin, self.alignment, self.breaks, self.pictures, self.excel_mode,
            self.table_strategy, self.sheet, self.source_page, self.repeat_header, self.excel_table, self.color,
            self.quality, self.image_width, self.image_height, self.review_button, self.convert_button,
        ]
        widgets = [widget for widget in order if widget is not None]
        for first, second in zip(widgets, widgets[1:]):
            QWidget.setTabOrder(first, second)
        self.reflow()
        self.refresh_sources()
        self.update_form()
        if tabs == "pdf":
            self.pdf_tools.attach_pages(self.pages)

    def toggle_advanced(self, visible):
        self.advanced_body.setVisible(visible)
        self.advanced_button.setText(self.t("Thiết lập nâng cao", "Advanced settings"))
        self.advanced_button.setIcon(line_icon("disclosed" if visible else "disclosure",
                                               "#77D3B8" if self.dark else "#116A58"))
        self.advanced_button.setAccessibleName(self.t("Thu gọn thiết lập nâng cao", "Collapse advanced settings") if visible
                                               else self.t("Mở thiết lập nâng cao", "Expand advanced settings"))

    def refresh_sources(self, *_):
        count = self.sources.count()
        selected = bool(self.sources.selectedItems())
        self.source_count.setText(self.t(f"{count} tài liệu đã thêm", f"{count} documents added") if count
                                  else self.t("Chưa có tài liệu", "No documents added"))
        self.remove_button.setEnabled(selected)
        self.preview_button.setEnabled(bool(count))
        if self.region_menu:
            self.region_menu.setEnabled(bool(count))
        self.refresh_job_actions()

    def refresh_job_actions(self):
        ready = self.thread is None and self.sources is not None and bool(self.sources.count())
        self.convert_button.setEnabled(ready)
        self.review_button.setEnabled(ready)

    def ocr_fields(self, basics, form):
        t = self.t
        defaults = self.storage.get("ocr", {})
        if self.key == "word":
            defaults = self.storage.get("word_ocr", {**defaults, "force_ocr": False})
        self.lang = RecognitionLanguage(t, defaults.get("language", "vie+eng"))
        basics.addRow(t("Ngôn ngữ OCR", "OCR language"), self.lang)
        presets = [
            ("fast", t("Nhanh", "Fast"), t("Dùng cho bản quét rõ, chữ đủ lớn.", "Good for clear scans with large text.")),
            ("balanced", t("Cân bằng", "Balanced"), t("Phù hợp với tài liệu thông thường.", "Suitable for typical documents.")),
            ("high", t("Độ chính xác cao", "High accuracy"), t("Dùng cho chữ nhỏ hoặc bản quét mờ. Xử lý lâu hơn.",
                                                               "Use for small text or blurry scans. Takes longer.")),
            ("forensic", t("Đối chiếu chi tiết", "Detailed review"), t("Dùng khi cần rà kỹ các vùng nhận dạng khó.",
                                                                      "Use when difficult areas need closer review.")),
            ("custom", t("Tùy chỉnh", "Custom"), t("Dùng độ phân giải và chế độ phân tích bố cục đã chọn.",
                                                   "Use your chosen resolution and layout analysis mode.")),
        ]
        self.preset = self.combo(basics, t("Chất lượng", "Quality"),
                                 [(key, name) for key, name, _ in presets], defaults.get("preset", "balanced"))
        for index, (_, _, hint) in enumerate(presets):
            self.preset.setItemData(index, hint, Qt.ItemDataRole.ToolTipRole)
        self.scan_rotation = self.combo(form, t("Hướng nhận dạng", "Scan orientation"), [
            (None, t("Tự phát hiện", "Automatic")), (0, t("Giữ nguyên", "Keep as-is")),
            (3, t("Xoay phải 90°", "Rotate right 90°")), (2, t("Xoay 180°", "Rotate 180°")),
            (1, t("Xoay trái 90°", "Rotate left 90°")),
        ])
        self.scan_rotation.setToolTip(t("Đặt hướng cho ảnh scan bị xoay. Dùng tự phát hiện khi các trang có hướng khác nhau.",
                                        "Set the orientation for rotated scans. Use automatic for mixed orientations."))
        self.dpi = self.combo(form, "DPI", [(v, str(v)) for v in (150, 200, 300, 400, 600)], defaults.get("dpi", 300))
        self.dpi.setToolTip(t("Độ phân giải khi chuyển trang thành ảnh. DPI cao làm rõ chữ nhỏ và tốn thêm thời gian, bộ nhớ. "
                              "Với OCR, chọn chất lượng Tùy chỉnh để dùng giá trị này.",
                              "Higher raster resolution can help with small text and uses more time and memory. "
                              "Choose the Custom quality preset to use this value for OCR."))
        self.psm = self.combo(form, t("Phân tích bố cục", "Layout analysis"),
                              [(3, t("Tự động", "Automatic")), (6, t("Một khối văn bản", "Single text block")),
                               (7, t("Một dòng", "Single line")), (11, t("Chữ rải rác", "Sparse text"))],
                              defaults.get("psm", 3))
        self.psm.setToolTip(t("Cách Tesseract tìm chữ. Dùng Tự động cho cả trang, Một dòng cho vùng chỉ có một dòng, "
                              "hoặc Chữ rải rác cho nhãn. Có hiệu lực với chất lượng Tùy chỉnh.",
                              "Controls how Tesseract finds text. Use Automatic for full pages, Single line for one-line "
                              "regions, or Sparse text for labels. Applies to the Custom preset."))
        self.ocr_preset_help = label(t("Chọn chất lượng Tùy chỉnh để đặt DPI và chế độ phân tích bố cục cho OCR.",
                                       "Choose Custom quality to set the DPI and layout analysis for OCR."), wrap=True)
        form.addRow(self.ocr_preset_help)
        filters = (
            ("deskew", t("Chỉnh nghiêng", "Deskew"), t("Căn lại dòng chữ khi bản quét bị lệch nhẹ.",
                                                       "Straighten text lines in slightly tilted scans.")),
            ("denoise", t("Khử nhiễu", "Denoise"), t("Giảm đốm trên ảnh scan. Có thể làm mờ nét chữ mảnh.",
                                                     "Reduce speckles in scans. May soften fine strokes.")),
            ("binarize", t("Nhị phân hóa", "Binarize"), t("Đổi ảnh sang đen trắng để tách chữ khỏi nền xám. "
                                                          "Có thể làm mất chi tiết nhạt.",
                                                          "Separate text from gray backgrounds. Faint features may disappear.")),
            ("contrast", t("Tăng tương phản", "Increase contrast"), t("Làm rõ chênh lệch giữa chữ mờ và nền.",
                                                                       "Increase separation between faint text and background.")),
            ("shadow", t("Giảm bóng", "Reduce shadows"), t("Làm đều sáng khi ảnh chụp có bóng hoặc tối ở mép.",
                                                           "Even out lighting in photos with shadows or dark edges.")),
            ("force_ocr", t("Nhận dạng cả trang đã có chữ", "OCR pages that already have text"),
             t("Đọc lại chữ từ ảnh, kể cả khi PDF đã có lớp văn bản. Dùng nếu lớp chữ gốc sai hoặc thiếu; xử lý lâu hơn.",
               "Recognize the page image even when the PDF has a text layer. Use if that layer is incorrect or incomplete.")),
            ("adaptive_dpi", t("DPI thích ứng", "Adaptive DPI"), t("Tăng độ phân giải theo kích thước chữ nhỏ ở chế độ chính xác cao "
                                                                  "hoặc đối chiếu chi tiết. Có thể xử lý lâu hơn.",
                                                                  "Adjust resolution for small text in high accuracy or detailed review. "
                                                                  "This may take longer.")),
        )
        filters_layout = QVBoxLayout()
        filters_layout.setSpacing(2)
        for key, title, hint in filters:
            check = QCheckBox(title)
            check.setToolTip(hint)
            check.setChecked(defaults.get(key, key == "deskew" or self.key == "ocr"))
            if key not in {"force_ocr", "deskew", "adaptive_dpi"} and key not in defaults:
                check.setChecked(False)
            if key == "adaptive_dpi":
                check.setChecked(defaults.get(key, True))
            self.filters[key] = check
            filters_layout.addWidget(check)
        form.addRow(filters_layout)
        self.preset.currentIndexChanged.connect(self.update_form)

    def word_fields(self, form):
        if self.key == "word":
            self.stamp_regions = {}
            self.stamp_mode = self.combo(form, self.t("Mực dấu đỏ", "Red seal ink"), [
                ("auto", self.t("Tự động tách dấu khi OCR", "Mask detected seals for OCR")),
                ("manual", self.t("Chỉ tách trong vùng đã chọn", "Mask only selected seal regions")),
                ("off", self.t("Giữ nguyên ảnh OCR", "Use original OCR image"))])
            choose_stamp = QPushButton(self.t("Chọn hoặc vẽ lại vùng dấu…", "Select or redraw seal region…"))
            choose_stamp.clicked.connect(lambda: self.single_region_dialog(stamp=True))
            form.addRow(choose_stamp)
            self.keep_stamps = QCheckBox(self.t("Giữ hình dấu trong Word", "Include seal images in Word"))
            form.addRow(self.keep_stamps)
        self.word_mode = self.combo(form, self.t("Chế độ Word", "Word mode"),
                                    [("editable", self.t("Dễ chỉnh sửa", "Editable")),
                                     ("fidelity", self.t("Ưu tiên bố cục gốc", "Layout fidelity")),
                                     ("hybrid", self.t("Cân bằng bố cục và chỉnh sửa", "Hybrid")),
                                     ("layout", self.t("Giữ trang dưới dạng ảnh", "Page facsimile"))], "hybrid")
        self.paper = self.combo(form, self.t("Khổ giấy", "Paper"), [("original", self.t("Theo nguồn", "Source"))] + [(v, v) for v in ("A4", "A3", "Letter")])
        self.word_font = QLineEdit("Times New Roman")
        form.addRow(self.t("Phông chữ", "Word font"), self.word_font)
        self.font_size = self.spin(form, self.t("Cỡ chữ", "Font size"), 6, 72, 11)
        self.margin = self.spin(form, self.t("Lề (mm)", "Margins (mm)"), -1, 75, -1)
        self.margin.setSpecialValueText(self.t("Theo nguồn", "From source"))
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
                                      [("original", self.t("Giữ bố cục gốc", "Original layout")),
                                       ("clean", self.t("Dữ liệu gọn", "Clean data")),
                                       ("audit", self.t("Kèm dữ liệu đối chiếu", "Audit mode"))])
        self.table_strategy = self.combo(form, self.t("Cấu trúc bảng", "Table structure"),
                                         [("auto", self.t("Tự động", "Automatic")), ("lines", self.t("Có đường kẻ", "Ruled")),
                                          ("text", self.t("Không viền", "Borderless"))])
        self.sheet = self.combo(form, self.t("Chia trang tính", "Sheet layout"), [
            ("table", self.t("Mỗi bảng một trang tính", "One per table")), ("page", self.t("Mỗi trang một trang tính", "One per page")),
            ("group", self.t("Gộp theo tiêu đề", "Group by headers"))])
        self.source_page = QCheckBox(self.t("Thêm số trang nguồn", "Include source page"))
        self.repeat_header = QCheckBox(self.t("Bỏ tiêu đề lặp ở trang kế tiếp", "Remove repeated headers on subsequent pages"))
        self.excel_table = QCheckBox(self.t("Định dạng bảng trong Excel", "Create Excel table"))
        self.repeat_header.setChecked(True)
        self.excel_table.setChecked(True)
        for widget in (self.source_page, self.repeat_header, self.excel_table):
            form.addRow(widget)

    def image_fields(self, form):
        self.color = self.combo(form, self.t("Màu đầu ra", "Output color"),
                                [("color", self.t("Màu", "Color")), ("gray", self.t("Thang xám", "Grayscale")),
                                 ("bw", self.t("Đen trắng", "Black and white"))])
        self.quality = self.spin(form, self.t("Chất lượng JPG", "JPG quality"), 5, 100, 90)
        self.image_width = self.spin(form, self.t("Chiều rộng (px)", "Width (px)"), 0, 15000, 0)
        self.image_height = self.spin(form, self.t("Chiều cao (px)", "Height (px)"), 0, 15000, 0)
        for control in (self.image_width, self.image_height):
            control.setSpecialValueText(self.t("Tự động", "Automatic"))

    def update_form(self, *_):
        kind = self.format.currentData() if self.format else ""
        custom = self.preset is not None and self.preset.currentData() == "custom"
        needs_dpi = kind in {"png", "jpg", "tiff", "pdf", "searchable"} or self.key == "search"
        for widget in (self.word_mode, self.paper, self.word_font, self.font_size,
                       self.margin, self.alignment, self.breaks, self.pictures):
            if widget:
                self.export_form.setRowVisible(widget, kind == "docx")
        for widget in (self.table_strategy, self.sheet, self.source_page, self.repeat_header, self.excel_table):
            if widget:
                self.export_form.setRowVisible(widget, kind in {"xlsx", "csv", "docx"} or self.key == "ocr")
        if self.excel_mode:
            self.export_form.setRowVisible(self.excel_mode, kind == "xlsx" or self.key == "ocr")
        if self.quality_report:
            self.export_form.setRowVisible(self.quality_report, kind in {"xlsx", "csv", "docx", "txt", "searchable"}
                                           or self.key in {"ocr", "search"})
        if self.debug_pipeline:
            office = kind in {"xlsx", "csv", "docx", "txt"} or self.key == "ocr"
            self.export_form.setRowVisible(self.debug_pipeline, office)
            self.ocr_form.setRowVisible(self.recover_tables, office and kind != "txt")
        for widget in (self.color, self.image_width, self.image_height, self.quality):
            if widget:
                self.export_form.setRowVisible(widget, kind in {"png", "jpg", "tiff", "pdf"} and (widget != self.quality or kind == "jpg"))
        if self.psm:
            self.preset.setToolTip(self.preset.currentData(Qt.ItemDataRole.ToolTipRole) or "")
            self.ocr_form.setRowVisible(self.psm, custom)
            self.ocr_form.setRowVisible(self.dpi, custom or needs_dpi or kind == "docx")
            self.ocr_form.setRowVisible(self.ocr_preset_help, not custom)
        self.export_panel.setVisible(any(self.export_form.isRowVisible(row)
                                         for row in range(self.export_form.rowCount())))

    def select_output(self):
        selected = QFileDialog.getExistingDirectory(self, self.t("Thư mục kết quả", "Output folder"), str(self.last_output))
        if selected:
            self.last_output = Path(selected)
            self.dest.setText(selected)
            self.dest.setToolTip(selected)
            self.dest.setCursorPosition(len(selected))

    def open_output(self):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.last_output))):
            self.status.setText(self.t("Không mở được thư mục lưu kết quả.", "Couldn't open the output folder."))

    def choose_files(self):
        filters = (self.t("Tài liệu PDF", "PDF documents") + " (*.pdf)" if self.key == "pdf" else
                   self.t("PDF và ảnh", "PDF and images") + " (*.pdf *.png *.jpg *.jpeg *.tif *.tiff *.bmp *.webp)")
        files, _ = QFileDialog.getOpenFileNames(self, self.t("Thêm tài liệu", "Add documents"), "", filters)
        self.sources.add_paths(Path(filename) for filename in files)

    def choose_folder(self):
        directory = QFileDialog.getExistingDirectory(self, self.t("Chọn thư mục nguồn", "Choose input folder"))
        if directory:
            self.sources.add_paths(sorted(Path(directory).iterdir()))

    def clear_region(self, *_):
        if self.key == "word" and hasattr(self, "stamp_regions"):
            self.stamp_regions.clear()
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
        index = max(0, self.sources.currentRow())
        dialog = DocumentPreview(sources[index], self.password.text(), self.t, self, editable=editable,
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
        elif self.perspective:
            self.region_label.setText(self.t("Đã chọn 4 góc phối cảnh trên trang", "4 perspective corners on page")
                                      + f" {self.region_page}")
        elif self.region_page:
            self.region_label.setText(self.t("Đã chọn vùng trên trang", "Selected region on page") + f" {self.region_page}")
        else:
            self.region_label.hide()
            return
        self.region_label.show()

    def single_region_dialog(self, *, perspective=False, stamp=False):
        sources = self.sources.paths()
        if not sources:
            self.error(self.t("Hãy thêm tệp nguồn.", "Add a source file."))
            return
        title = self.t("Hiệu chỉnh phối cảnh", "Correct perspective") if perspective else self.t(
            "Chọn một vùng", "Select one region")
        number, ok = QInputDialog.getInt(self, title, self.t("Số trang", "Page number"), self.region_page or 1, 1, 100000)
        if not ok:
            return
        password = self.password.text()
        scoped = replace(self.options(), pages=str(number), region_mode=False) if stamp else None
        def work(worker):
            service = Documents(self.paths, worker.stop, worker.update)
            if stamp:
                with closing(service.analyze(sources[0], scoped, word_layout=True, stamp_preview=True)) as pages:
                    return next(pages).preview, None
            return service.preview(sources[0], number, password)
        self.start(work, lambda result: self.show_region(result, number, perspective=perspective, stamp=stamp))

    def show_region(self, result, number, *, perspective=False, stamp=False):
        data, count = result
        dialog = QDialog(self)
        available = dialog.screen().availableGeometry()
        dialog.resize(min(1120, available.width() - 40), min(780, available.height() - 60))
        dialog.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        t = self.t
        dialog.setWindowTitle(t("Hiệu chỉnh phối cảnh", "Correct perspective") if perspective
                              else t("Chọn một vùng", "Select one region"))
        layout = QVBoxLayout(dialog)
        page_label = str(number) if count is None else f"{number}/{count}"
        layout.addWidget(label(f"{t('Trang', 'Page')} {page_label}", "section"))
        preview = Preview()
        preview.load(data)
        preview.selection_mode(not perspective)
        view_tools = preview.controls(t)
        if not perspective:
            pan = self.button(view_tools, t("Di chuyển", "Pan"), lambda checked: preview.selection_mode(not checked), "mode")
            pan.setCheckable(True)
        view_tools.addStretch()
        layout.addLayout(view_tools)
        layout.addWidget(preview, 1)
        options = QHBoxLayout()
        layout.addLayout(options)
        region, points = [], []
        instructions = label("", wrap=True)
        options.addWidget(instructions, 1)
        reset = self.button(options, t("Chọn lại", "Reset"), lambda: reset_selection())
        self.button(options, t("Hủy", "Cancel"), dialog.reject)
        apply = self.button(options, t("Áp dụng", "Apply"), dialog.accept, "primary")
        for button in (reset, apply):
            button.setAutoDefault(False)

        def update_selection():
            ready = len(points) == 4 if perspective else bool(region)
            apply.setEnabled(ready)
            reset.setEnabled(bool(points or region))
            if perspective:
                hint = t(f"Chọn 4 góc theo chiều kim đồng hồ · {len(points)}/4",
                         f"Select 4 corners clockwise · {len(points)}/4")
            else:
                hint = t("Đã chọn 1 vùng", "1 region selected") if ready else t(
                    "Kéo chuột để khoanh vùng xử lý.", "Drag to select the processing area.")
            instructions.setText(hint)

        def reset_selection():
            points.clear()
            region.clear()
            preview.mark(None)
            preview.warnings([])
            update_selection()

        def set_region(box):
            region[:] = box
            update_selection()

        def add_point(x, y):
            if perspective and len(points) < 4:
                points.append((x, y))
                preview.warnings([(*point, min(1., point[0] + .008), min(1., point[1] + .008)) for point in points])
                update_selection()

        preview.region_selected.connect(set_region)
        preview.clicked.connect(add_point)
        update_selection()
        if dialog.exec():
            if stamp:
                self.stamp_regions[number] = tuple(region)
                self.stamp_mode.setCurrentIndex(self.stamp_mode.findData("manual"))
                dialog.deleteLater()
                return
            self.region = None if perspective else tuple(region)
            self.perspective = tuple(points)
            self.region_page = number
            self.region_mode = False
            self.refresh_region_label()
        dialog.deleteLater()

    def template_editor(self):
        panel, layout = card(self.t("Trường cần trích xuất", "Fields to extract"))
        self.layout_.insertWidget(self.layout_.indexOf(self.advanced_button), panel)
        row = QHBoxLayout()
        self.template_list = QComboBox()
        self.template_list.setAccessibleName(self.t("Mẫu đã lưu", "Saved templates"))
        self.template_list.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.template_list.setMinimumContentsLength(10)
        row.addWidget(self.template_list, 1)
        row.addWidget(menu_button(self.t("Quản lý mẫu", "Manage templates"), [
            (self.t("Nạp mẫu đã chọn", "Load selected template"), self.load_template),
            (self.t("Lưu mẫu…", "Save template…"), self.save_template),
            (self.t("Nhập mẫu từ JSON…", "Import template from JSON…"), self.import_template),
        ]))
        layout.addLayout(row)
        self.fields = QTableWidget(0, 4)
        self.fields.setHorizontalHeaderLabels([self.t("Trường", "Field"), self.t("Biểu thức", "Regex"), self.t("Trang", "Page"), self.t("Vùng", "Region")])
        hints = [
            self.t("Tên dùng để nhận biết trường trong tệp kết quả.", "Name used to identify the field in the output file."),
            self.t("Mẫu tìm nội dung trong tài liệu. Có thể để trống nếu đã gán vùng.",
                   "Pattern used to find text. You can leave this blank for an assigned region."),
            self.t("Số trang chứa trường cần trích xuất.", "Number of the page containing the field."),
            self.t("Chọn vùng trong bản xem trước, sau đó bấm Gán vùng.", "Select an area in the preview, then choose Assign region."),
        ]
        for column, hint in enumerate(hints):
            self.fields.horizontalHeaderItem(column).setToolTip(hint)
        self.fields.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.fields.setMinimumHeight(170)
        layout.addWidget(self.fields)
        row = QHBoxLayout()
        self.button(row, self.t("Thêm trường", "Add field"), lambda: self.add_field({}))
        self.button(row, self.t("Xóa trường", "Remove field"), lambda: self.fields.removeRow(self.fields.currentRow())
                    if self.fields.currentRow() >= 0 else None, "danger")
        self.button(row, self.t("Gán vùng", "Assign region"), self.assign_field_region)
        row.addStretch()
        layout.addLayout(row)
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
        settings_key = "word_ocr" if self.key == "word" else "ocr"
        self.storage.set(settings_key, dict(language=language, dpi=dpi, psm=psm, preset=preset, **values))
        return Options(selection, password, language, preset, dpi, psm, **values,
                       stamp_mode=self.stamp_mode.currentData() if self.key == "word" else "auto",
                       stamp_regions=tuple(self.stamp_regions.items()) if self.key == "word" else (),
                       keep_stamps=self.key == "word" and self.keep_stamps.isChecked(),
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
                          word_mode=self.word_mode.currentData(), font=self.word_font.text() or "Times New Roman",
                          font_size=self.font_size.value(),
                          margin=(25 if self.margin.value()<0 else self.margin.value()) / 25.4,
                          word_source_margins=self.margin.value()<0, alignment=self.alignment.currentData(),
                          page_breaks=self.breaks.isChecked(), include_images=self.pictures.isChecked())
        if self.sheet:
            values.update(sheet_mode=self.sheet.currentData(), source_page=self.source_page.isChecked(),
                          repeat_header=self.repeat_header.isChecked(), excel_table=self.excel_table.isChecked(),
                          excel_mode=self.excel_mode.currentData())
        if self.color:
            values.update(image_color=self.color.currentData(), image_quality=self.quality.value(),
                          image_width=self.image_width.value(), image_height=self.image_height.value())
        return ExportOptions(**values)

    def run_job(self, review=False):
        if self.thread or self.sources is None:
            return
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
            PdfWorkflow(self).start()
            return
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
                    with closing(documents.analyze(sources[0], options, review=True, word_layout=kind == "docx",
                                                   pictures=kind == "docx" and export_options.include_images)) as pages:
                        if options.region_mode:
                            return list(pages)
                        result = list(islice(pages, 101))
                    if len(result) > 100:
                        raise DocumentError("Review supports up to 100 pages per job. Select a page range.")
                    return result
                return documents.convert(sources[0], directory, kind, options, export_options)
        self.start(work, (lambda result: self.open_review(result, sources[0], directory, export_options, kind, options))
                   if review else self.outputs, key, len(sources), batch=key == "batch",
                   sources=sources, password=options.password)

    def open_review(self, pages, source, output, options, kind, recognition):
        forensic = recognition.preset == "forensic"
        def export(values, chosen, dialog):
            override = replace(options, layout=False, forensic=forensic,
                               excel_mode="audit" if forensic else options.excel_mode)
            def work(worker):
                return Documents(self.paths, worker.stop, worker.update).export_review(values, source.name, output, chosen, override)
            self.start(work, self.outputs, "review", 1, dialog=dialog, sources=(source,), password=recognition.password)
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
            self.review.formats.setCurrentIndex(self.review.formats.findData(kind))
        if kind == "xlsx" and not recognition.region_mode:
            self.review.tabs.setCurrentIndex(1)
        self.review.show()

    def batch(self, worker, sources, directory, kind, options, export_options):
        rows, outputs = [], []
        source_by_output = {}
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
                source_by_output.update(dict.fromkeys(files, source))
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
        return BatchOutput(outputs, status, source_by_output)

    def start(self, work, done, operation=None, count=0, *, batch=False, dialog=None, sources=(), password="", cleanup=None):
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
        self.job_cleanup = cleanup
        self.job_dialog = dialog
        self.job_task = task
        self.job_sources = tuple(sources)
        self.job_password = password
        self.job_operation = operation
        self.job_is_batch = batch
        worker.result.connect(self.receive_result)
        worker.failed.connect(self.receive_error)
        worker.cancelled.connect(self.receive_cancel)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(self.job_finished, Qt.ConnectionType.QueuedConnection)
        thread.finished.connect(thread.deleteLater)
        self.nav.setEnabled(False)
        self.scroll.setEnabled(False)
        self.refresh_job_actions()
        if dialog:
            dialog.setEnabled(False)
        self.pause.setEnabled(batch)
        self.pause.setVisible(batch)
        self.cancel.setEnabled(True)
        self.cancel.show()
        self.progress.setRange(0, 0)
        self.progress.show()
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
        self.refresh_job_actions()
        if self.job_dialog:
            self.job_dialog.setEnabled(True)
        self.pause.setEnabled(False)
        self.cancel.setEnabled(False)
        self.pause.hide()
        self.cancel.hide()
        self.progress.hide()
        self.pause.setText(self.t("Tạm dừng", "Pause"))
        self.progress.setRange(0, 100)
        self.progress.setValue(100 if self.job_outcome == "done" else 0)
        self.storage.finish(self.job_task, self.job_outcome)
        if self.job_cleanup:
            self.job_cleanup()
            self.job_cleanup = None
        if self.job_outcome == "done":
            self.status.setText(self.t("Hoàn thành", "Completed"))
            self.job_done(self.job_result)
        elif self.job_outcome == "cancelled":
            self.status.setText(self.t("Đã hủy", "Cancelled"))
            if isinstance(self.job_result, list) and self.job_result:
                self.outputs(self.job_result)
            elif hasattr(self.job_result, "discard"):
                self.job_result.discard()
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
        state, _, detail = text.partition(": ")
        statuses = {"OK": self.t("Đã lưu", "Saved"), "Needs review": self.t("Cần kiểm tra", "Needs review"),
                    "Partial": self.t("Kết quả một phần", "Partial"), "Cancelled": self.t("Đã hủy", "Cancelled"),
                    "Error": self.t("Lỗi", "Error")}
        item = self.batch_grid.item(index, 1)
        item.setText(statuses.get(state, state))
        item.setToolTip(localized_error(detail, self.t) if detail else item.text())
        if state in {"OK", "Needs review", "Partial"}:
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
        if self.worker and not self.worker.paused.is_set() and not self.worker.stop.is_set() and total:
            if self.job_is_batch:
                self.status.setText(self.t(f"Đang xử lý · {current}%", f"Processing · {current}%"))
            else:
                self.status.setText(self.t(f"Đang xử lý · {current}/{total}", f"Processing · {current}/{total}"))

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
            self.cancel.setEnabled(False)
            self.pause.setEnabled(False)
            self.status.setText(self.t("Đang hủy…", "Cancelling…"))

    def outputs(self, paths):
        if not paths:
            return
        state = output_status(paths)
        prefix = {"success": self.t("Đã lưu kết quả", "Output saved"),
                  "needs_review": self.t("Đã lưu · cần đối chiếu", "Saved · review needed"),
                  "partial": self.t("Đã lưu một phần · cần đối chiếu", "Partially saved · review needed")}[state]
        if self.job_outcome == "cancelled":
            prefix = self.t("Đã hủy · kết quả đã lưu", "Cancelled · saved results")
        summary = prefix + " · " + self.t(f"{len(paths)} tệp", f"{len(paths)} files")
        self.status.setText(summary)
        result_detail = self.t(f"{len(paths)} tệp đầu ra", f"{len(paths)} output files")
        if self.job_outcome == "cancelled":
            result_detail = self.t("Các tệp được lưu trước khi tác vụ bị hủy.", "Files saved before the job was cancelled.")
        elif state != "success":
            result_detail = summary
        mapping = getattr(paths, "source_by_output", {})
        self.last_result = (tuple(paths), self.job_sources, self.job_password, mapping, result_detail)
        self.last_pdf_password = getattr(self, "result_pdf_password", "")
        self.result_pdf_password = ""
        if self.result_dialog is not None:
            self.result_dialog.close()
        self.results_button.show()
        self.action_row.show()
        self.show_results()

    def show_results(self):
        if self.last_result is None:
            return
        if self.result_dialog is None:
            self.result_dialog = Results(*self.last_result, self.t, self, output_password=self.last_pdf_password)
            self.result_dialog.finished.connect(self.results_closed)
        self.result_dialog.show()
        self.result_dialog.raise_()
        self.result_dialog.activateWindow()

    def results_closed(self):
        self.result_dialog = None

    def error(self, message):
        alert = QMessageBox(self)
        alert.setIcon(QMessageBox.Icon.Warning)
        alert.setWindowTitle("Document Converter Pro")
        alert.setTextFormat(Qt.TextFormat.PlainText)
        alert.setText(localized_error(message, self.t))
        alert.addButton(self.t("Đóng", "Close"), QMessageBox.ButtonRole.RejectRole)
        alert.exec()

    def closeEvent(self, event):
        if self.thread:
            self.cancel_job()
            event.ignore()
        else:
            event.accept()
