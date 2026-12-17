"""Offline comparison of the source with files that were actually saved."""
import csv
from html import escape
from itertools import islice

from docx import Document
from docx.text.paragraph import Paragraph
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QImage, QTextDocument
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QPushButton, QSplitter, QTableWidget,
                               QTableWidgetItem, QTextBrowser, QVBoxLayout, QWidget)

from app.services.documents import IMAGE_FORMATS
from app.ui.document_preview import DocumentPreview
from app.ui.widgets import label

MAX_ROWS, MAX_COLUMNS = 200, 40
MAX_WORD_BLOCKS, MAX_WORD_IMAGES = 500, 24
MAX_TEXT = 200_000


def word_content(path):
    document = Document(path)
    images = {}
    fragments = []
    limited = False
    for index, block in enumerate(document.iter_inner_content()):
        if index >= MAX_WORD_BLOCKS:
            limited = True
            break
        if isinstance(block, Paragraph):
            runs = []
            for run in block.runs:
                text = escape(run.text).replace("\n", "<br>")
                for active, tag in ((run.bold, "b"), (run.italic, "i"), (run.underline, "u")):
                    if active:
                        text = f"<{tag}>{text}</{tag}>"
                runs.append(text)
                for image_link in run._r.xpath(".//a:blip"):
                    if len(images) >= MAX_WORD_IMAGES:
                        limited = True
                        break
                    relation = image_link.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed")
                    if relation in document.part.related_parts:
                        image = QImage.fromData(document.part.related_parts[relation].blob)
                        if not image.isNull():
                            address = f"preview-image:{len(images)}"
                            images[address] = image
                            runs.append(f'<br><img src="{address}" width="{min(460, image.width())}">')
            if runs or block.text:
                fragments.append("<p>" + ("".join(runs) or escape(block.text)) + "</p>")
        else:
            grid = [tuple(islice(row.cells, MAX_COLUMNS)) for row in islice(block.rows, MAX_ROWS)]
            rows = []
            for r, row in enumerate(grid):
                cells = []
                for c, cell in enumerate(row):
                    xml = cell._tc
                    if (c and row[c - 1]._tc is xml) or (r and c < len(grid[r - 1]) and grid[r - 1][c]._tc is xml):
                        continue
                    width = 1
                    while c + width < len(row) and row[c + width]._tc is xml:
                        width += 1
                    height = 1
                    while r + height < len(grid) and c < len(grid[r + height]) and grid[r + height][c]._tc is xml:
                        height += 1
                    text = escape(cell.text).replace("\n", "<br>")
                    cells.append(f'<td colspan="{width}" rowspan="{height}">{text}</td>')
                rows.append("<tr>" + "".join(cells) + "</tr>")
            limited |= len(block.rows) > MAX_ROWS or len(block.columns) > MAX_COLUMNS
            fragments.append('<table border="1" cellspacing="0" cellpadding="5">' + "".join(rows) + "</table>")
    return "".join(fragments), images, limited


def result_content(path, sheet_name):
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return "word", word_content(path)
    if suffix == ".xlsx":
        workbook = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        try:
            sheet = workbook[sheet_name] if sheet_name else workbook.active
            if sheet is None or not hasattr(sheet, "iter_rows"):
                return "sheet", (workbook.sheetnames, [], False)
            rows = list(sheet.iter_rows(max_row=min(sheet.max_row or MAX_ROWS + 1, MAX_ROWS + 1),
                                        max_col=min(sheet.max_column or MAX_COLUMNS + 1, MAX_COLUMNS + 1),
                                        values_only=True))
            limited = len(rows) > MAX_ROWS or any(len(row) > MAX_COLUMNS for row in rows)
            names = [worksheet.title for worksheet in workbook.worksheets]
            names.remove(sheet.title)
            names.insert(0, sheet.title)
            return "sheet", (names, rows, limited)
        finally:
            workbook.close()
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as stream:
        content = stream.read(MAX_TEXT + 1)
    if suffix == ".csv":
        rows = list(islice(csv.reader(content.splitlines(keepends=True)), MAX_ROWS + 1))
        limited = len(content) > MAX_TEXT or len(rows) > MAX_ROWS or any(len(row) > MAX_COLUMNS for row in rows)
        return "sheet", ([], rows, limited)
    return "text", (content[:MAX_TEXT], len(content) > MAX_TEXT)


class LoadSignals(QObject):
    finished = Signal(int, object, str)


class LoadResult(QRunnable):
    def __init__(self, generation, path, sheet):
        super().__init__()
        self.generation, self.path, self.sheet = generation, path, sheet
        self.signals = LoadSignals()

    def run(self):
        try:
            if self.path.suffix.lower() == ".docx" and self.sheet == "print":
                from app.services.word_print import render_print
                result = "print", render_print(self.path)
            else:
                result = result_content(self.path, self.sheet)
        except Exception as error:
            self.signals.finished.emit(self.generation, None, str(error))
        else:
            self.signals.finished.emit(self.generation, result, "")


class Results(QDialog):
    def __init__(self, outputs, sources, password, source_by_output, status, translate, parent=None,
                 *, preview=False, output_password="", page_summary=None):
        super().__init__(parent)
        self.t = t = translate
        self.outputs, self.sources = outputs, sources
        self.password, self.source_by_output = password, source_by_output
        self.output_password = output_password
        self.source_view = self.output_view = None
        self.generation = 0
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        title = t("Kiểm tra trước khi xuất", "Review before export") if preview else t("Kiểm tra kết quả đã lưu", "Review saved results")
        self.setWindowTitle(title)
        available = self.screen().availableGeometry()
        self.resize(min(1220, available.width() - 34), min(780, available.height() - 54))
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        layout.addWidget(label(title if preview else t("Kết quả đã lưu", "Saved results"), "title"))
        layout.addWidget(label(status, "summary", wrap=True))
        self.split = QSplitter()
        self.split.setChildrenCollapsible(False)
        self.source_choice, self.source_body = self.pane(t("Tài liệu gốc", "Source document"))
        self.output_choice, self.output_body = self.pane(t("Kết quả chuyển đổi", "Converted output"))
        self.sheet_choice = QComboBox()
        self.sheet_choice.setAccessibleName(t("Trang tính", "Worksheet"))
        self.sheet_choice.hide()
        self.output_body.addWidget(self.sheet_choice)
        self.word_view_mode = QComboBox()
        self.word_view_mode.addItem(t("Nội dung Word", "Word content"), "")
        self.word_view_mode.addItem(t("Bố cục in thực tế", "Actual print layout"), "print")
        self.output_body.addWidget(self.word_view_mode)
        self.word_view_mode.activated.connect(lambda: self.load_output(self.word_view_mode.currentData()))
        self.preview_status = label("", wrap=True)
        self.output_body.addWidget(self.preview_status)
        for index in range(2):
            self.split.setStretchFactor(index, 1)
        self.split.setSizes([600, 600])
        layout.addWidget(self.split, 1)
        actions = QHBoxLayout()
        actions.addStretch()
        buttons = [
            (t("Đóng", "Close"), self.close, ""),
            (t("Mở thư mục lưu", "Open output folder"), lambda: self.open_path(self.selected_output.parent), ""),
            (t("Mở tệp kết quả", "Open output file"), lambda: self.open_path(self.selected_output), "primary"),
        ]
        if preview:
            buttons = [(t("Quay lại chỉnh sửa", "Back to editing"), self.reject, ""),
                       (t("Xuất kết quả", "Export files"), self.accept, "primary")]
            if page_summary:
                buttons.insert(0, (t("Thứ tự trang", "Page order"), page_summary, ""))
        for title, action, role in buttons:
            button = QPushButton(title)
            button.setObjectName(role)
            button.setAutoDefault(False)
            button.clicked.connect(action)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.open_status = label("", wrap=True)
        self.open_status.hide()
        layout.addWidget(self.open_status)
        for path in sources:
            self.add_file(self.source_choice, path)
        for path in outputs:
            self.add_file(self.output_choice, path)
        self.source_choice.currentIndexChanged.connect(self.load_source)
        self.output_choice.currentIndexChanged.connect(self.select_output)
        self.sheet_choice.activated.connect(lambda _: self.load_output(self.sheet_choice.currentText()))
        self.finished.connect(self.stop_previews)
        self.select_output()
        if self.source_view is None:
            self.load_source()

    def pane(self, title):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.addWidget(label(title, "section"))
        choices = QComboBox()
        choices.setAccessibleName(title)
        choices.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        choices.setMinimumContentsLength(12)
        layout.addWidget(choices)
        self.split.addWidget(panel)
        return choices, layout

    @staticmethod
    def add_file(choices, path):
        choices.addItem(path.name, path)
        choices.setItemData(choices.count() - 1, str(path), Qt.ItemDataRole.ToolTipRole)

    @property
    def selected_output(self):
        return self.output_choice.currentData()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "split"):
            orientation = Qt.Orientation.Horizontal if event.size().width() >= 728 else Qt.Orientation.Vertical
            if self.split.orientation() != orientation:
                self.split.setOrientation(orientation)
                self.split.setSizes([600, 600])

    def open_path(self, path):
        opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        self.open_status.setVisible(not opened)
        if not opened:
            self.open_status.setText(self.t("Không mở được đường dẫn. Kiểm tra tệp hoặc ứng dụng mặc định.",
                                             "Couldn't open this path. Check the file or the default application."))

    @staticmethod
    def dispose(widget):
        if widget is not None:
            if isinstance(widget, DocumentPreview):
                widget.shutdown()
            widget.hide()
            widget.deleteLater()

    def load_source(self, *_):
        self.dispose(self.source_view)
        source = self.source_choice.currentData()
        self.source_view = (DocumentPreview(source, self.password, self.t, self, editable=False, embedded=True)
                            if source else label(self.t("Không có tài liệu gốc để đối chiếu.",
                                                       "No source document is available."), wrap=True))
        self.source_body.addWidget(self.source_view, 1)
        if isinstance(self.source_view, DocumentPreview) and getattr(self.output_view, "print_session", None):
            self.source_view.page_input.valueChanged.connect(self.output_view.go)
            self.output_view.page_input.valueChanged.connect(self.source_view.go)

    def select_output(self, *_):
        source = self.source_by_output.get(self.selected_output)
        if source is not None:
            self.source_choice.setCurrentIndex(self.sources.index(source))
        self.sheet_choice.clear()
        self.sheet_choice.hide()
        self.word_view_mode.setVisible(self.selected_output.suffix.lower() == ".docx")
        self.word_view_mode.setCurrentIndex(0)
        self.load_output()

    def load_output(self, sheet=""):
        self.generation += 1
        self.dispose(self.output_view)
        self.output_view = None
        path = self.selected_output
        suffix = path.suffix.lower()
        self.preview_status.hide()
        if suffix in IMAGE_FORMATS | {".pdf"}:
            self.output_view = DocumentPreview(path, self.output_password, self.t, self, editable=False, embedded=True)
            self.output_body.addWidget(self.output_view, 1)
        elif suffix in {".docx", ".xlsx", ".csv", ".txt", ".json"}:
            self.preview_status.setText(self.t("Đang mở kết quả…", "Opening result…"))
            self.preview_status.show()
            loader = LoadResult(self.generation, path, sheet)
            loader.signals.finished.connect(self.loaded, Qt.ConnectionType.QueuedConnection)
            QThreadPool.globalInstance().start(loader)
        else:
            self.preview_status.setText(self.t("Dùng nút Mở tệp kết quả để xem định dạng này.",
                                                 "Use Open output file to view this format."))
            self.preview_status.show()

    @Slot(int, object, str)
    def loaded(self, generation, result, error):
        if generation != self.generation:
            return
        t = self.t
        if result is None:
            if self.word_view_mode.isVisible() and self.word_view_mode.currentData() == "print":
                self.preview_status.setText(t("Word hoặc LibreOffice chưa kết xuất được bản in. Có thể chọn Nội dung Word để đọc.",
                                              "Word or LibreOffice could not render the print layout. Select Word content to read the file."))
            else:
                self.preview_status.setText(t("Không đọc được bản xem trước. Bạn vẫn có thể mở tệp kết quả.",
                                              "Couldn't read the preview. You can still open the output file."))
            self.preview_status.setToolTip(error)
            return
        self.preview_status.setToolTip("")
        kind, content = result
        hint = ""
        if kind == "print":
            session, path = content
            src = self.source_view
            viewer = DocumentPreview(path, "", self.t, self, editable=False, embedded=True,
                                     initial_page=max(1, getattr(src, "number", 1)))
            viewer.print_session = session
            self.output_view = viewer
            if isinstance(src, DocumentPreview):
                src.page_input.valueChanged.connect(viewer.go)
                viewer.page_input.valueChanged.connect(src.go)
        elif kind == "sheet":
            names, rows, limited = content
            if names and not self.sheet_choice.count():
                self.sheet_choice.addItems(names)
                self.sheet_choice.setVisible(len(names) > 1)
            table = QTableWidget()
            table.setAccessibleName(t("Xem trước bảng kết quả", "Output table preview"))
            table.setEditTriggers(table.EditTrigger.NoEditTriggers)
            table.setAlternatingRowColors(True)
            table.setRowCount(min(len(rows), MAX_ROWS))
            columns = min(max(map(len, rows), default=0), MAX_COLUMNS)
            table.setColumnCount(columns)
            table.setHorizontalHeaderLabels([get_column_letter(index + 1) for index in range(columns)])
            for row_index, row in enumerate(rows[:MAX_ROWS]):
                for column, value in enumerate(row[:MAX_COLUMNS]):
                    if value is not None:
                        item = QTableWidgetItem(str(value))
                        item.setToolTip(str(value))
                        table.setItem(row_index, column, item)
            table.resizeColumnsToContents()
            for column in range(columns):
                table.setColumnWidth(column, min(220, max(68, table.columnWidth(column))))
            self.output_view = table
            if limited:
                hint = t(f"Đang xem tối đa {MAX_ROWS} hàng và {MAX_COLUMNS} cột đầu.",
                         f"Showing up to the first {MAX_ROWS} rows and {MAX_COLUMNS} columns.")
        else:
            browser = QTextBrowser()
            browser.setAccessibleName(t("Xem trước nội dung kết quả", "Output content preview"))
            browser.setOpenLinks(False)
            if kind == "word":
                html, images, limited = content
                for url, image in images.items():
                    browser.document().addResource(QTextDocument.ResourceType.ImageResource, QUrl(url), image)
                browser.setHtml(html)
                hint = t("Chọn Bố cục in thực tế để đối chiếu phân trang.", "Choose Actual print layout to compare pagination.")
            else:
                text, limited = content
                browser.setPlainText(text)
            self.output_view = browser
            if limited:
                hint += " " + t("Bản xem trước hiển thị một phần nội dung.", "The preview shows part of the content.")
        self.preview_status.setText(hint.strip())
        self.preview_status.setVisible(bool(hint))
        self.output_body.addWidget(self.output_view, 1)

    def stop_previews(self, *_):
        self.generation += 1
        for widget in (self.source_view, self.output_view):
            if isinstance(widget, DocumentPreview):
                widget.shutdown()
