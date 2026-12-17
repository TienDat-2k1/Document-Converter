"""Interactive OCR review and correction for page text and recognized tables."""
from copy import deepcopy
from dataclasses import replace
from html import escape
from itertools import zip_longest
import hashlib
import json
from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile, Qt
from PySide6.QtGui import QColor, QKeySequence, QShortcut, QTextCursor, QUndoCommand, QUndoStack
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox,
                               QPlainTextEdit, QPushButton, QSplitter, QTabWidget,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from app.core.models import CellOrigin, Table, center_in
from app.core.quality import accent_key, cell_issues, cell_status, poor_table, safe_merges, suggestions
from app.core.table_edit import change_boundary, split_merged, update_bounds
from app.engines.ocr import LOW_CONFIDENCE
from app.ui.document_preview import REGION_LABELS
from app.ui.preview import Preview
from app.ui.widgets import FORMATS, RecognitionLanguage, label, menu_button


class TableChange(QUndoCommand):
    def __init__(self, editor, index, before, after):
        super().__init__()
        self.editor, self.index, self.before, self.after = editor, index, before, after

    def undo(self):
        self.editor.set_table(self.index, self.before)

    def redo(self):
        self.editor.set_table(self.index, self.after)


class RegionRecognitionChange(QUndoCommand):
    def __init__(self, editor, index, before, after):
        super().__init__()
        self.editor, self.index, self.before, self.after = editor, index, before, after

    def undo(self):
        self.editor.set_region_result(self.index, self.before)

    def redo(self):
        self.editor.set_region_result(self.index, self.after)


class Review(QDialog):
    def __init__(self, pages, language, callback, parent=None, *, retry=None, recognition=None, dictionary=(),
                 retry_region=None, show_source=None):
        super().__init__(parent)
        self.tr_ = lambda vi, en: vi if language == "vi" else en
        t = self.tr_
        self.setWindowTitle(t("Kiểm tra kết quả nhận dạng", "Review recognition results"))
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        available = self.screen().availableGeometry()
        self.resize(min(1180, available.width() - 34), min(760, available.height() - 54))
        self.pages, self.index = pages, 0
        self.exporter = callback
        self.retry = retry
        self.retry_region = retry_region
        self.recognition = recognition
        self.dictionary = dictionary
        self.spellings = {}
        for entry in dictionary:
            entry = entry.strip()
            if entry:
                self.spellings.setdefault(accent_key(entry), set()).add(entry)
        self.suggestion_cache = {}
        self.history = []
        self.record_history = False
        self.restoring = False
        self.forensic = recognition is not None and recognition.preset == "forensic"
        self.source_stamp = hashlib.sha256(repr([
            (page.number, page.coordinate_size, page.text, [table.rows for table in page.tables],
             page.review_identity or hashlib.sha256(page.preview).digest(),
             *((page.region, page.region_index) if page.region else ())) for page in pages
        ]).encode()).hexdigest()
        self.drawn_region = None
        self.undo_stack = QUndoStack(self)
        self.preview = Preview()
        self.preview.clicked.connect(self.select_box)
        self.preview.region_selected.connect(self.set_drawn_region)
        self.preview.boundary_changed.connect(self.change_boundary)
        self.texts = [QPlainTextEdit(page.text) for page in pages]
        self.previous_text = [page.text for page in pages]
        for index, editor in enumerate(self.texts):
            editor.cursorPositionChanged.connect(self.mark_line)
            editor.textChanged.connect(lambda index=index: self.record_text_change(index))
        self.tabs = QTabWidget()
        self.text_panel = QWidget()
        self.text_layout = QVBoxLayout(self.text_panel)
        self.tabs.addTab(self.text_panel, t("Văn bản", "Text"))
        table_panel = QWidget()
        table_layout = QVBoxLayout(table_panel)
        self.tables = QComboBox()
        self.tables.setAccessibleName(t("Bảng trên trang", "Table on page"))
        self.dividers = QComboBox()
        self.dividers.setAccessibleName(t("Cách thao tác đường biên", "Table boundary tool"))
        self.dividers.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.dividers.setMinimumContentsLength(11)
        for key, text in [
            ("", t("Đối chiếu ô", "Compare cell")),
            ("move", t("Kéo đường biên", "Drag a boundary")),
            ("insert-column", t("Thêm đường dọc", "Insert vertical line")),
            ("insert-row", t("Thêm đường ngang", "Insert horizontal line")),
            ("delete", t("Xóa đường phân chia", "Remove divider")),
        ]:
            self.dividers.addItem(text, key)
        self.dividers.currentIndexChanged.connect(self.update_edges)
        self.grid = QTableWidget()
        self.grid.itemChanged.connect(self.update_cell)
        self.grid.currentCellChanged.connect(self.mark_cell)
        self.tables.currentIndexChanged.connect(self.load_table)
        header = QHBoxLayout()
        header.addWidget(self.tables)
        header.addWidget(self.dividers)
        self.button(header, t("Phóng to ô", "Zoom to cell"), self.zoom_cell)
        table_layout.addLayout(header)
        table_layout.addWidget(self.grid)
        self.filter_reviews = QCheckBox(t("Chỉ hiện hàng cần đối chiếu", "Show rows that need review"))
        self.filter_reviews.toggled.connect(lambda _: self.load_table(self.tables.currentIndex()))
        tools = QHBoxLayout()
        tools.addWidget(menu_button(t("Sửa bảng", "Edit table"), [
            (t("Thêm hàng", "Add row"), lambda: self.structure("row", True)),
            (t("Xóa hàng", "Remove row"), lambda: self.structure("row", False)),
            (t("Thêm cột", "Add column"), lambda: self.structure("column", True)),
            (t("Xóa cột", "Remove column"), lambda: self.structure("column", False)),
            (t("Gộp ô", "Merge cells"), self.merge),
            (t("Tách ô", "Split cells"), self.split),
        ]))
        self.button(tools, t("Xác nhận ô đã chọn", "Verify selected cells"), self.verify_cells)
        tools.addStretch()
        table_layout.addLayout(tools)
        table_layout.addWidget(self.filter_reviews)
        self.tabs.addTab(table_panel, t("Bảng", "Tables"))
        from app.ui.word_preview import WordPreview
        self.word_preview = WordPreview(t)
        self.tabs.addTab(self.word_preview, t("Bố cục Word", "Word layout"))
        self.tabs.setTabEnabled(2, all(p.region is None for p in pages))
        self.tabs.currentChanged.connect(lambda _: self.refresh_marker())
        self.comparison = QSplitter()
        self.comparison.setChildrenCollapsible(False)
        source_panel = QWidget()
        source_layout = QVBoxLayout(source_panel)
        source_layout.setContentsMargins(0, 0, 5, 0)
        source_layout.addWidget(label(t("Ảnh đối chiếu", "Source comparison"), "section"))
        self.comparison.addWidget(source_panel)
        result_panel = QWidget()
        result_layout = QVBoxLayout(result_panel)
        result_layout.setContentsMargins(5, 0, 0, 0)
        result_layout.addWidget(label(t("Kết quả nhận dạng", "Recognition results"), "section"))
        result_layout.addWidget(self.tabs, 1)
        self.comparison.addWidget(result_panel)
        self.comparison.setSizes([550, 530])
        self.page_choice = QComboBox()
        self.page_choice.setAccessibleName(t("Trang hoặc vùng đang kiểm tra", "Page or region under review"))
        self.page_choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.page_choice.setMinimumContentsLength(14)
        for page in pages:
            text = t("Trang", "Page") + f" {page.number}"
            if page.region:
                text += t(" · Vùng ", " · Region ") + f"{page.region_index} · {t(*REGION_LABELS[page.region.kind])}"
            self.page_choice.addItem(text)
        self.page_choice.currentIndexChanged.connect(self.load_page)
        tools = QHBoxLayout()
        tools.addWidget(self.page_choice, 1)
        self.original = QCheckBox(t("Vùng trước xử lý", "Region before preprocessing") if retry_region
                                  else t("Ảnh trước xử lý", "Before preprocessing"))
        self.original.toggled.connect(self.load_preview)
        for text, func in [
            (t("Hoàn tác", "Undo"), lambda: self.history_step(False)),
            (t("Làm lại", "Redo"), lambda: self.history_step(True)),
        ]:
            self.button(tools, text, func)
        tools.addWidget(menu_button(t("Thao tác kiểm tra", "Review actions"), [
            (t("Tìm và thay thế · Ctrl+H", "Find and replace · Ctrl+H"), self.replace_text),
            (t("Lưu phiên kiểm tra…", "Save review session…"), self.save_session),
            (t("Nạp phiên kiểm tra…", "Load review session…"), self.load_session),
        ]))
        QShortcut(QKeySequence("Ctrl+H"), self, activated=self.replace_text)
        self.history_check = QCheckBox(t("Ghi lại chỉnh sửa", "Keep edit history"))
        self.history_check.toggled.connect(self.set_history)
        self.formats = QComboBox()
        self.formats.setAccessibleName(t("Định dạng lưu kết quả", "Save format"))
        for kind in ("docx", "xlsx", "csv", "txt"):
            self.formats.addItem(t(*FORMATS[kind]), kind)
        footer = QHBoxLayout()
        footer.addWidget(self.history_check)
        footer.addStretch()
        footer.addWidget(self.formats)
        self.export_button = self.button(footer, t("Lưu kết quả", "Save results"), self.export)
        self.export_button.setObjectName("primary")
        self.export_button.setToolTip("Ctrl+Enter")
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self.export_button.click)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(13, 11, 13, 11)
        layout.addLayout(tools)
        view_tools = self.preview.controls(t)
        view_tools.addStretch()
        source_layout.addLayout(view_tools)
        source_layout.addWidget(self.preview, 1)
        image_options = QHBoxLayout()
        image_options.addWidget(self.original)
        image_options.addStretch()
        if show_source:
            self.button(image_options, t("Mở trang gốc", "Open source page"), lambda: show_source(self.page, self))
        source_layout.addLayout(image_options)
        actions = QHBoxLayout()
        if retry:
            self.draw = QCheckBox(t("Kéo chọn vùng ảnh", "Draw an image region"))
            self.draw.toggled.connect(self.draw_selection)
            actions.addWidget(self.draw)
            self.retry_button = self.button(actions, t("Nhận dạng lại", "Re-OCR"), self.request_retry)
        if retry_region:
            self.retry_region_button = self.button(actions, t("Nhận dạng lại vùng", "Re-OCR this region"), self.request_region_retry)
        actions.addStretch()
        source_layout.addLayout(actions)
        source_layout.addWidget(label(t("Khung vàng đánh dấu vùng cần đối chiếu.",
                                        "Amber outlines flag areas for review."), wrap=True))
        layout.addWidget(self.comparison, 1)
        layout.addWidget(self.status)
        layout.addLayout(footer)
        self.load_page(0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "comparison"):
            orientation = Qt.Orientation.Horizontal if event.size().width() >= 750 else Qt.Orientation.Vertical
            if self.comparison.orientation() != orientation:
                self.comparison.setOrientation(orientation)
                self.comparison.setSizes([1, 1])

    @staticmethod
    def button(bar, label, command):
        button = QPushButton(label)
        button.setAutoDefault(False)
        button.clicked.connect(command)
        bar.addWidget(button)
        return button

    @property
    def page(self):
        return self.pages[self.index]

    def load_page(self, index):
        if self.text_layout.count():
            self.text_layout.takeAt(0).widget().hide()
        self.index = index
        self.drawn_region = None
        self.original.setEnabled(bool(self.page.original_preview))
        self.text_layout.addWidget(self.texts[index])
        self.texts[index].show()
        kind = self.page.region.kind if self.page.region else None
        self.texts[index].setReadOnly(kind == "image")
        if kind:
            self.tabs.setTabEnabled(1, kind == "table")
            self.tabs.setCurrentIndex(1 if kind == "table" and self.page.tables else 0)
            if self.retry_region:
                self.retry_region_button.setEnabled(kind != "image")
            if self.retry:
                self.draw.setEnabled(kind != "image")
                self.retry_button.setEnabled(kind != "image")
                if kind == "image":
                    self.draw.setChecked(False)
        self.tables.blockSignals(True)
        self.tables.clear()
        for i in range(len(self.page.tables)):
            self.tables.addItem(self.tr_("Bảng", "Table") + f" {i + 1}")
        self.tables.blockSignals(False)
        self.load_table(self.tables.currentIndex())
        self.load_preview()
        self.status.setText(self.tr_("Phần lớn ô cần đối chiếu. Kiểm tra hướng, đường biên và OCR lại vùng bảng.",
                                     "Most cells need review. Check orientation and dividers, then retry OCR.")
                            if any(poor_table(table) for table in self.page.tables) else "")
        if "stamp_overlap_review" in self.page.warnings:
            self.status.setText(self.tr_("Đã tách mực dấu. Đối chiếu chữ tại vùng giao với dấu trên ảnh gốc.",
                                         "Seal ink separated. Check overlapping text against the original image."))

    def history_step(self, redo):
        editor = self.texts[self.index]
        available = editor.document().isRedoAvailable() if redo else editor.document().isUndoAvailable()
        target = editor if self.tabs.currentIndex() == 0 and (available or self.page.region is None) else self.undo_stack
        (target.redo if redo else target.undo)()

    def request_region_retry(self):
        t = self.tr_
        dialog = QDialog(self)
        dialog.setWindowTitle(t("OCR lại vùng này", "Re-OCR this region"))
        form = QFormLayout(dialog)
        language = RecognitionLanguage(t, self.recognition.language)
        dpi = QComboBox()
        for value in (200, 300, 400, 600):
            dpi.addItem(str(value), value)
        dpi.setToolTip(t("Tăng DPI khi chữ trong vùng nhỏ hoặc mờ. DPI cao xử lý lâu hơn.",
                         "Use a higher DPI for small or faint text. Higher DPI takes longer."))
        dpi.setCurrentIndex(2)
        form.addRow(t("Ngôn ngữ", "Language"), language)
        form.addRow("DPI", dpi)
        form.addRow(QLabel(t("Kết quả mới sẽ thay nội dung của vùng hiện tại. Có thể hoàn tác.",
                             "The new result replaces the current region. You can undo the change.")))
        buttons = QHBoxLayout()
        self.button(buttons, t("Nhận dạng", "Recognize"), dialog.accept)
        self.button(buttons, t("Hủy", "Cancel"), dialog.reject)
        form.addRow(buttons)
        if not dialog.exec():
            return
        index = self.index
        before = replace(self.page, text=self.texts[index].toPlainText())
        self.retry_region(self.page, (language.text().strip() or self.recognition.language, dpi.currentData()),
                          lambda page: self.undo_stack.push(RegionRecognitionChange(self, index, before, page)), self)

    def set_region_result(self, index, page):
        self.pages[index] = page
        self.texts[index].setPlainText(page.text)
        self.page_choice.setCurrentIndex(index)
        self.load_page(index)

    def norm(self, box):
        if box is None:
            return None
        return tuple(value / self.page.coordinate_size[i % 2] for i, value in enumerate(box))

    def showing_original(self):
        return self.original.isChecked() and bool(self.page.original_preview)

    def load_preview(self, *_):
        self.preview.load(self.page.original_preview if self.showing_original() else self.page.preview)
        if not self.showing_original():
            self.preview.warnings([self.norm(word.box) for word in self.page.spans
                                   if word.confidence is not None and word.confidence < LOW_CONFIDENCE])
            self.refresh_marker()
        else:
            self.update_edges()

    def load_table(self, index):
        self.grid.blockSignals(True)
        self.grid.clearSpans()
        self.grid.clear()
        table = self.page.tables[index] if index >= 0 else None
        self.grid.setRowCount(len(table.rows) if table else 0)
        self.grid.setColumnCount(max(map(len, table.rows), default=0) if table else 0)
        if table:
            for r, row in enumerate(table.rows):
                self.grid.setRowHidden(r, self.filter_reviews.isChecked() and not any(
                    cell_status(table, r, c, forensic=self.forensic) in {"Needs Review", "Recognition Failed"}
                    for c in range(len(row))))
                for c, text in enumerate(row):
                    cell = QTableWidgetItem(text)
                    status = cell_status(table, r, c, forensic=self.forensic)
                    colors = {"Needs Review": "#FDE68A", "Recognition Failed": "#FECACA", "User Verified": "#BBF7D0"}
                    if status in colors:
                        cell.setBackground(QColor(colors[status]))
                        cell.setForeground(QColor("#1E293B"))
                    flags = sorted(cell_issues(table, r, c))
                    header = table.rows[0][c] if r and c < len(table.rows[0]) else ""
                    suggestion_key = header, text
                    if suggestion_key not in self.suggestion_cache:
                        if len(self.suggestion_cache) >= 1000:
                            self.suggestion_cache.clear()
                        self.suggestion_cache[suggestion_key] = suggestions(header, text, self.dictionary)
                    possible = self.suggestion_cache[suggestion_key]
                    origin = table.origins.get((r, c))
                    details = [status, *flags]
                    if origin and origin.text != text:
                        details.append(self.tr_("OCR gốc · ", "Original OCR · ") + origin.text)
                    if possible:
                        details.append(self.tr_("Gợi ý · ", "Suggestions · ") + ", ".join(possible))
                    cell.setToolTip("<pre>" + escape("\n".join(details)) + "</pre>")
                    self.grid.setItem(r, c, cell)
            for r, c, rr, cc in safe_merges(table):
                self.grid.setSpan(r, c, rr - r + 1, cc - c + 1)
        self.grid.blockSignals(False)
        self.update_edges()

    def refresh_marker(self):
        self.update_edges()
        if self.tabs.currentIndex() == 2:
            self.page.text = self.texts[self.index].toPlainText()
            self.word_preview.load(self.page)
            return
        if self.tabs.currentIndex() == 0:
            self.mark_line()
        else:
            self.mark_cell(self.grid.currentRow(), self.grid.currentColumn())

    def mark_line(self):
        if self.tabs.currentIndex() != 0 or self.showing_original():
            return
        editor = self.texts[self.index]
        block = editor.textCursor().blockNumber()
        lines = self.page.text_boxes
        box = lines[block] if block < len(lines) else None
        self.preview.mark(self.norm(box))
        alternative = self.page.alternatives.get(box)
        hints = []
        if alternative:
            hints.append(self.tr_("Cách đọc khác · ", "Alternative OCR · ") + alternative)
        if box and self.spellings:
            for word in self.page.spans:
                if word.confidence is None or word.confidence >= LOW_CONFIDENCE or not center_in(word.box, box):
                    continue
                choices = sorted(s for s in self.spellings.get(accent_key(word.text), ())
                                 if s.casefold() != word.text.casefold())
                if choices:
                    hints.append(word.text + " → " + ", ".join(choices[:3]))
        if hasattr(self, "status"):
            self.status.setText("  ·  ".join(hints))

    def mark_cell(self, row, col, *_):
        index = self.tables.currentIndex()
        if 0 <= index < len(self.page.tables) and self.tabs.currentIndex() == 1 and not self.showing_original():
            self.preview.mark(self.norm(self.page.tables[index].cells.get((row, col))))

    def zoom_cell(self):
        index = self.tables.currentIndex()
        if index >= 0:
            self.original.setChecked(False)
            box = self.page.tables[index].cells.get((self.grid.currentRow(), self.grid.currentColumn()))
            self.preview.zoom_box(self.norm(box))

    def update_edges(self, *_):
        index = self.tables.currentIndex()
        mode = self.dividers.currentData()
        if (not mode or not 0 <= index < len(self.page.tables)
                or self.tabs.currentIndex() != 1 or self.showing_original()):
            self.preview.table_edges([], "")
            return
        if self.retry and self.draw.isChecked():
            self.draw.setChecked(False)
        boxes = self.page.tables[index].cells.values()
        self.preview.table_edges([self.norm(box) for box in boxes], mode)

    def change_boundary(self, action, axis, first, second):
        scale = self.page.coordinate_size[axis]
        if action == "insert" and axis == 1:
            first = second
        def edit(table, _):
            if not change_boundary(table, action, axis, first * scale, max(0., min(1., second)) * scale):
                self.status.setText(self.tr_("Chọn đường phân chia trong lưới đều. Tách ô gộp trước khi thêm hoặc xóa.",
                                             "Choose an internal grid line. Split merged cells before inserting or deleting."))
            else:
                self.status.setText(self.tr_("Đã cập nhật biên. Đối chiếu hoặc OCR lại các ô bị ảnh hưởng.",
                                             "Boundary updated. Review or re-OCR the affected cells."))
        self.change_table(edit)

    def select_box(self, x, y):
        if self.showing_original():
            return
        width, height = self.page.coordinate_size
        point = (x * width, y * height, x * width, y * height)
        for index, table in enumerate(self.page.tables):
            for (r, c), box in table.cells.items():
                if center_in(point, box):
                    self.tabs.setCurrentIndex(1)
                    self.tables.setCurrentIndex(index)
                    self.grid.setCurrentCell(r, c)
                    return
        for index, box in enumerate(self.page.text_boxes):
            if box and center_in(point, box):
                self.tabs.setCurrentIndex(0)
                editor = self.texts[self.index]
                block = editor.document().findBlockByNumber(index)
                if block.isValid():
                    editor.setTextCursor(QTextCursor(block))
                    editor.centerCursor()
                return

    def set_table(self, index, data):
        page, table = index
        if self.record_history and not self.restoring:
            previous = self.pages[page].tables[table]
            changes = []
            for row, (old, new) in enumerate(zip_longest(previous.rows, data.rows, fillvalue=[])):
                for col, (a, b) in enumerate(zip_longest(old, new)):
                    if a != b:
                        changes.append({"row": row + 1, "column": col + 1, "before": (a or "")[:2000], "after": (b or "")[:2000]})
                        if len(changes) >= 50:
                            break
                if len(changes) >= 50:
                    break
            self.append_history({"page": self.pages[page].number, "table": table + 1, "changes": changes,
                                 "verified_count": len(data.verified), "rows": len(data.rows)})
        self.pages[page].tables[table] = deepcopy(data)
        if (self.index, self.tables.currentIndex()) == index:
            selected = self.grid.currentRow(), self.grid.currentColumn()
            self.load_table(table)
            if all(value >= 0 for value in selected):
                self.grid.setCurrentCell(*selected)

    def set_history(self, enabled):
        self.record_history = enabled
        if enabled:
            self.previous_text = [editor.toPlainText() for editor in self.texts]

    def append_history(self, item):
        self.history.append(item)
        self.history = self.history[-100:]

    def record_text_change(self, index):
        if not self.record_history or self.restoring:
            return
        before = self.previous_text[index]
        after = self.texts[index].toPlainText()
        self.previous_text[index] = after
        if before != after:
            start = next((i for i, (a, b) in enumerate(zip_longest(before, after)) if a != b), 0)
            self.append_history({"page": self.pages[index].number, "offset": start,
                                 "before": before[start:start + 400], "after": after[start:start + 400]})

    def change_table(self, mutate):
        index = self.tables.currentIndex()
        if index >= 0:
            before = self.page.tables[index]
            after = deepcopy(before)
            columns = max(map(len, after.rows), default=1)
            for row in after.rows:
                row.extend([""] * (columns - len(row)))
            mutate(after, columns)
            if before != after:
                self.undo_stack.push(TableChange(self, (self.index, index), before, after))

    def update_cell(self, item):
        def update(table, _):
            self.set_value(table, (item.row(), item.column()), item.text())
        self.change_table(update)

    @staticmethod
    def set_value(table, key, text):
        r, c = key
        if table.rows[r][c] != text:
            table.rows[r][c] = text
            table.verified.discard(key)
            table.warnings.setdefault(key, set()).add("edited_pending_verification")
            if text.strip():
                table.warnings[key].discard("unreadable_cell")

    def verify_cells(self):
        selected = {(index.row(), index.column()) for index in self.grid.selectedIndexes()}
        if selected:
            def verify(table, _):
                table.verified.update((r, c) for r, c in selected if r < len(table.rows) and c < len(table.rows[r]))
            self.change_table(verify)

    def draw_selection(self, enabled):
        if enabled:
            self.dividers.setCurrentIndex(0)
            self.original.setChecked(False)
        self.drawn_region = None
        self.preview.selection_mode(enabled)

    def set_drawn_region(self, box):
        if not self.showing_original():
            self.drawn_region = tuple(value * self.page.coordinate_size[i % 2] for i, value in enumerate(box))

    def request_retry(self):
        t = self.tr_
        if self.tabs.currentIndex() == 2:
            index = self.word_preview.choices.currentIndex()
            if index < 0:
                return
            kind, number, _, _ = self.word_preview.entries[index]
            if kind == "table":
                self.tabs.setCurrentIndex(1)
                self.tables.setCurrentIndex(number)
                self.grid.setCurrentCell(0, 0)
            elif kind == "line":
                self.tabs.setCurrentIndex(0)
                editor = self.texts[self.index]
                editor.setTextCursor(QTextCursor(editor.document().findBlockByNumber(number)))
            else:
                return
        table_index = self.tables.currentIndex() if self.tabs.currentIndex() == 1 else -1
        form = QFormLayout()
        dialog = QDialog(self)
        dialog.setWindowTitle(t("Nhận dạng lại nội dung đã chọn", "Recognize selected content again"))
        dialog.setLayout(form)
        scope = QComboBox()
        choices = ([("cells", t("Các ô đã chọn", "Selected cells")), ("row", t("Hàng", "Row")),
                    ("column", t("Cột", "Column")), ("table", t("Cả bảng", "Whole table"))] if table_index >= 0
                   else [("line", t("Dòng đang chọn", "Current line")), ("page", t("Văn bản cả trang", "Page text"))])
        if self.drawn_region:
            choices.insert(0, ("region", t("Vùng ảnh vừa kéo", "Drawn image region")))
        for key, label in choices:
            scope.addItem(label, key)
        form.addRow(t("Phạm vi", "Scope"), scope)
        language = RecognitionLanguage(t, self.recognition.language)
        form.addRow(t("Ngôn ngữ", "Language"), language)
        dpi = QComboBox()
        for value in (200, 300, 400, 600):
            dpi.addItem(str(value), value)
        dpi.setToolTip(t("Tăng DPI khi chữ trong vùng nhỏ hoặc mờ. DPI cao xử lý lâu hơn.",
                         "Use a higher DPI for small or faint text. Higher DPI takes longer."))
        dpi.setCurrentIndex(2)
        form.addRow("DPI", dpi)
        method = QComboBox()
        for key, label in (("contrast", t("Chuẩn hóa nền và tăng tương phản", "Normalize background and enhance contrast")),
                           ("threshold", t("Nhị phân thích ứng", "Adaptive threshold")),
                           ("original", t("Giữ ảnh hiện tại", "Keep current image"))):
            method.addItem(label, key)
        form.addRow(t("Tiền xử lý", "Preprocessing"), method)
        numeric = QCheckBox(t("Số và dấu phân cách", "Digits and separators"))
        form.addRow(numeric)
        buttons = QHBoxLayout()
        self.button(buttons, t("Nhận dạng", "Recognize"), dialog.accept)
        self.button(buttons, t("Hủy", "Cancel"), dialog.reject)
        form.addRow(buttons)
        if not dialog.exec():
            return
        mode = scope.currentData()
        row, col = self.grid.currentRow(), self.grid.currentColumn()
        boxes = {}
        if table_index >= 0:
            table = self.page.tables[table_index]
            selection = {(item.row(), item.column()) for item in self.grid.selectedIndexes()}
            keys = (selection if mode == "cells" else {key for key in table.cells
                    if mode == "table" or mode == "row" and key[0] == row or mode == "column" and key[1] == col})
            if mode == "region" and (row, col) in table.cells:
                boxes[row, col] = self.drawn_region
            else:
                boxes = {key: table.cells[key] for key in sorted(keys) if key in table.cells}
        else:
            editor = self.texts[self.index]
            line = editor.textCursor().blockNumber()
            if mode == "page":
                if not self.page.tables:
                    boxes[-1] = (0, 0, *self.page.coordinate_size)
            elif editor.document().blockCount() == len(self.page.text_boxes):
                box = self.drawn_region if mode == "region" else self.page.text_boxes[line]
                if box:
                    boxes[line] = box
        if not boxes or len(boxes) > 32:
            self.status.setText(t("Chọn một vùng có tọa độ nguồn hoặc tối đa 32 ô. Với trang có bảng, chọn từng ô hoặc dòng.",
                                  "Choose a mapped region or up to 32 cells. For pages with tables, select cells or a line."))
            return
        page_index = self.index
        psm = 3 if mode == "page" else 7 if numeric.isChecked() or mode == "line" else 6
        settings = (language.text().strip(), dpi.currentData(), method.currentData(), psm, numeric.isChecked())
        self.retry(self.page, boxes, settings,
                   lambda values: self.confirm_retry(page_index, table_index, values), self)

    def confirm_retry(self, page_index, table_index, values):
        t = self.tr_
        if not values:
            self.status.setText(t("Lượt nhận dạng lại chưa tìm thấy chữ.", "No text was found in the selected regions."))
            return
        editor = self.texts[page_index]
        if table_index >= 0:
            rows = self.pages[page_index].tables[table_index].rows
            before = {key: rows[key[0]][key[1]] for key in values}
        else:
            document = editor.document()
            before = {key: editor.toPlainText() if key < 0 else document.findBlockByNumber(key).text() for key in values}
        compare = QMessageBox(self)
        compare.setTextFormat(Qt.TextFormat.PlainText)
        compare.setText(t("Áp dụng kết quả nhận dạng lại vào vùng đã chọn?", "Apply the new OCR to the selected regions?"))
        compare.setDetailedText("\n\n".join(f"{key}\n{before[key]}\n→ {value}" for key, value in values.items()))
        apply = compare.addButton(t("Áp dụng", "Apply"), QMessageBox.ButtonRole.AcceptRole)
        cancel = compare.addButton(t("Hủy", "Cancel"), QMessageBox.ButtonRole.RejectRole)
        compare.setDefaultButton(cancel)
        compare.exec()
        if compare.clickedButton() is not apply:
            return
        if table_index >= 0:
            old = self.pages[page_index].tables[table_index]
            changed = deepcopy(old)
            for key, value in values.items():
                self.set_value(changed, key, value)
            self.undo_stack.push(TableChange(self, (page_index, table_index), old, changed))
        else:
            for key, value in values.items():
                cursor = QTextCursor(editor.document()) if key < 0 else QTextCursor(editor.document().findBlockByNumber(key))
                cursor.select(QTextCursor.SelectionType.Document if key < 0 else QTextCursor.SelectionType.BlockUnderCursor)
                if key >= 0:
                    # Replace only the text, preserving the enclosing paragraph separator.
                    cursor.setPosition(editor.document().findBlockByNumber(key).position())
                    cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
                    value = " ".join(value.splitlines())
                cursor.insertText(value)

    def save_session(self):
        target, _ = QFileDialog.getSaveFileName(self, self.tr_("Lưu phiên OCR cục bộ", "Save local review session"),
                                               "review.json", "JSON (*.json)")
        if not target:
            return
        if Path(target).suffix.casefold() != ".json":
            self.status.setText(self.tr_("Phiên kiểm tra phải dùng tệp .json.", "A review session must use a .json file."))
            return
        def serialize(table):
            return {"rows": table.rows, "cells": [[*key, box] for key, box in table.cells.items()],
                    "origins": [[*key, origin.text, origin.box] for key, origin in table.origins.items()],
                    "merges": table.merges, "uncertain": list(table.uncertain), "verified": list(table.verified),
                    "warnings": [[*key, sorted(value)] for key, value in table.warnings.items()]}
        state = {"version": 1, "source_stamp": self.source_stamp,
                 "pages": [{"text": editor.toPlainText(), "word_edits": page.word_edits,
                            "tables": [serialize(t) for t in page.tables]}
                           for page, editor in zip(self.pages, self.texts)],
                 "history_enabled": self.record_history,
                 "history": self.history if self.record_history else []}
        file = QSaveFile(target)
        if not file.open(QIODevice.OpenModeFlag.WriteOnly) or file.write(json.dumps(state, ensure_ascii=False).encode()) < 0 or not file.commit():
            self.status.setText(self.tr_("Không thể lưu phiên kiểm tra.", "Could not save the review session."))
        else:
            self.status.setText(self.tr_("Đã lưu phiên kiểm tra trên máy.", "Review session saved locally."))

    def load_session(self):
        source, _ = QFileDialog.getOpenFileName(self, self.tr_("Nạp phiên OCR cục bộ", "Load local review session"),
                                                "", "JSON (*.json)")
        if not source:
            return
        try:
            path = Path(source)
            if path.stat().st_size > 32_000_000:
                raise ValueError
            state = json.loads(path.read_text(encoding="utf-8"))
            if state["version"] != 1 or state["source_stamp"] != self.source_stamp or len(state["pages"]) != len(self.pages):
                raise ValueError
            restored = []
            for page, before in zip(self.pages, state["pages"]):
                if not isinstance(before["text"], str) or len(before["tables"]) != len(page.tables):
                    raise ValueError
                tables = []
                for original, current in zip(page.tables, before["tables"]):
                    rows = current["rows"]
                    if not rows or not all(isinstance(row, list) and all(isinstance(cell, str) for cell in row) for row in rows):
                        raise ValueError
                    table = Table(rows, original.box,
                                  {(r, c): tuple(box) for r, c, box in current["cells"]},
                                  {tuple(cell) for cell in current["uncertain"]},
                                  [tuple(merge) for merge in current["merges"]],
                                  {(r, c): CellOrigin(text, tuple(box) if box else None) for r, c, text, box in current["origins"]},
                                  {tuple(cell) for cell in current["verified"]},
                                  {(r, c): set(codes) for r, c, codes in current["warnings"]}, original.sparse)
                    coordinates = [*table.cells, *table.verified, *table.origins, *table.warnings, *table.uncertain]
                    if any(not (type(r) is type(c) is int and 0 <= r < len(rows) and 0 <= c < len(rows[r]))
                           for r, c in coordinates):
                        raise ValueError
                    if any(len(box) != 4 or not all(isinstance(value, (float, int)) for value in box)
                           for box in table.cells.values()):
                        raise ValueError
                    if table.cells and any("boundary_changed" in codes for codes in table.warnings.values()):
                        update_bounds(table)
                    table.word_styles = original.word_styles.copy()
                    table.word_fills = original.word_fills.copy()
                    tables.append(table)
                edits = before.get("word_edits", {})
                if not isinstance(edits, dict) or any(not isinstance(v, dict) or
                        any(not isinstance(n,(int,float)) or not 0 <= n <= 3000 for n in v.values())
                        or v.get("align",0) not in range(4) for v in edits.values()):
                    raise ValueError
                restored.append((before["text"], tables, edits))
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            self.status.setText(self.tr_("Phiên không hợp lệ hoặc thuộc lần nhận dạng khác.",
                                         "Invalid session or a different recognition result."))
            return
        self.restoring = True
        try:
            self.undo_stack.clear()
            for page, editor, (text, tables, edits) in zip(self.pages, self.texts, restored):
                page.word_edits = edits
                page.tables = tables
                editor.setPlainText(text)
            self.history_check.setChecked(state.get("history_enabled") is True)
            history = state.get("history", [])
            self.history = history[-100:] if isinstance(history, list) else []
            self.previous_text = [editor.toPlainText() for editor in self.texts]
        finally:
            self.restoring = False
        self.load_page(self.index)

    def structure(self, axis, add):
        axis_index = 0 if axis == "row" else 1
        def update(table, width):
            length = len(table.rows) if axis_index == 0 else width
            if not add and length < 2:
                return
            selected = self.grid.currentRow() if axis_index == 0 else self.grid.currentColumn()
            position = selected + 1 if add else max(0, selected)
            def shift(cell):
                value = cell[axis_index]
                updated = value + int(value >= position) if add else value - int(value > position)
                return (updated, cell[1]) if axis_index == 0 else (cell[0], updated)
            table.cells = {shift(cell): box for cell, box in table.cells.items() if add or cell[axis_index] != position}
            table.uncertain = {shift(cell) for cell in table.uncertain if add or cell[axis_index] != position}
            table.origins = {shift(cell): origin for cell, origin in table.origins.items() if add or cell[axis_index] != position}
            table.verified = {shift(cell) for cell in table.verified if add or cell[axis_index] != position}
            table.warnings = {shift(cell): values for cell, values in table.warnings.items() if add or cell[axis_index] != position}
            table.merges = [(*shift(merge[:2]), *shift(merge[2:])) for merge in table.merges
                            if add or not merge[axis_index] <= position <= merge[axis_index + 2]]
            if axis_index == 0:
                if add:
                    table.rows.insert(position, [""] * width)
                else:
                    table.rows.pop(position)
            else:
                for row in table.rows:
                    if add:
                        row.insert(position, "")
                    else:
                        row.pop(position)
        self.change_table(update)

    def merge(self):
        selections = self.grid.selectedRanges()
        if len(selections) != 1:
            return
        area = selections[0]
        r0, c0, r1, c1 = area.topRow(), area.leftColumn(), area.bottomRow(), area.rightColumn()
        if r0 == r1 and c0 == c1:
            return
        def update(table, _):
            if any(r0 <= rr and r1 >= r and c0 <= cc and c1 >= c for r, c, rr, cc in table.merges):
                return
            cells = [(r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)]
            values = [table.rows[r][c] for r, c in cells if table.rows[r][c]]
            for r, c in cells:
                self.set_value(table, (r, c), "")
            self.set_value(table, (r0, c0), " ".join(values))
            table.merges.append((r0, c0, r1, c1))
        self.change_table(update)

    def split(self):
        row, column = self.grid.currentRow(), self.grid.currentColumn()
        self.change_table(lambda table, _: split_merged(table, row, column))

    def replace_text(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.tr_("Tìm và thay thế", "Find and replace"))
        form = QFormLayout(dialog)
        query, replacement = QLineEdit(), QLineEdit()
        form.addRow(self.tr_("Tìm", "Find"), query)
        form.addRow(self.tr_("Thay bằng", "Replace with"), replacement)
        buttons = QHBoxLayout()
        def perform(replace):
            value = query.text()
            if not value:
                return
            if self.tabs.currentIndex() == 1:
                if replace:
                    def replace_cells(table, _):
                        for r, row in enumerate(table.rows):
                            for c, data in enumerate(row):
                                self.set_value(table, (r, c), data.replace(value, replacement.text()))
                    self.change_table(replace_cells)
                else:
                    matches = [(r, c) for r in range(self.grid.rowCount()) for c in range(self.grid.columnCount())
                               if self.grid.item(r, c) and value in self.grid.item(r, c).text()]
                    if matches:
                        current = self.grid.currentRow(), self.grid.currentColumn()
                        target = next((cell for cell in matches if cell > current), matches[0])
                        self.grid.setCurrentCell(*target)
                return
            editor = self.texts[self.index]
            if replace:
                cursor = editor.textCursor()
                cursor.select(QTextCursor.SelectionType.Document)
                cursor.insertText(editor.toPlainText().replace(value, replacement.text()))
            elif not editor.find(value):
                editor.moveCursor(QTextCursor.MoveOperation.Start)
                editor.find(value)
        self.button(buttons, self.tr_("Tìm tiếp", "Find next"), lambda: perform(False))
        self.button(buttons, self.tr_("Thay tất cả", "Replace all"), lambda: perform(True))
        form.addRow(buttons)
        dialog.exec()

    def export(self):
        for page, editor in zip(self.pages, self.texts):
            page.text = editor.toPlainText()
        self.exporter(deepcopy(self.pages), self.formats.currentData(), self)
