"""Thumbnail grid for a reversible page-editing session."""
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QAbstractListModel, QItemSelectionModel, QMimeData, QModelIndex, QSize, Qt, QThreadPool, QTimer, Slot
from PySide6.QtGui import QDrag, QIcon, QKeySequence, QPixmap, QShortcut, QTransform, QUndoCommand, QUndoStack
from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QInputDialog, QListView, QMessageBox,
                               QPushButton, QSlider, QVBoxLayout)

from app.services.pdf_plan import PageRef
from app.services.preview import PreviewSource
from app.ui.document_preview import CACHE_BYTES, DocumentPreview, RasterCache, Render
from app.ui.widgets import label, menu_button


class GridModel(QAbstractListModel):
    def __init__(self, editor, pages):
        super().__init__(editor)
        self.editor, self.pages = editor, tuple(pages)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.pages)

    def flags(self, index):
        return super().flags(index) | Qt.ItemFlag.ItemIsDragEnabled | Qt.ItemFlag.ItemIsDropEnabled

    def data(self, index, role):
        if not index.isValid():
            return None
        row = index.row()
        ref = self.pages[row]
        if role in {Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole}:
            origin = f"{ref.source.name} · {ref.index + 1}" if ref.source else self.editor.t("Trang trắng", "Blank")
            return f"{row + 1} ← {origin}" + (f" · {ref.rotation}°" if ref.rotation else "")
        if role == Qt.ItemDataRole.DecorationRole:
            if not ref.source:
                return self.editor.blank_icon(ref.rotation)
            key = ref.source, ref.index
            cached = self.editor.cache.get(key)
            if cached:
                pix = cached[0]
                return QIcon(pix.transformed(QTransform().rotate(ref.rotation)) if ref.rotation else pix)
            self.editor.enqueue(key, row)
        return None


class Grid(QListView):
    def startDrag(self, actions):
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData("application/x-dcpro-pages", b"pages")
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.MoveAction)

    def dragEnterEvent(self, event):
        if event.source() is self:
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if event.source() is self:
            event.acceptProposedAction()
            super().dragMoveEvent(event)
            event.acceptProposedAction()

    def dropEvent(self, event):
        if event.source() is self:
            target = self.indexAt(event.position().toPoint())
            row = target.row() if target.isValid() else self.model().rowCount()
            if target.isValid() and event.position().x() > self.visualRect(target).center().x():
                row += 1
            self.model().editor.move_selected(row)
            event.acceptProposedAction()


class Change(QUndoCommand):
    def __init__(self, model, pages):
        super().__init__()
        self.model, self.before, self.after = model, model.pages, tuple(pages)

    def apply(self, pages):
        self.model.beginResetModel()
        self.model.pages = pages
        self.model.endResetModel()

    def undo(self):
        self.apply(self.before)

    def redo(self):
        self.apply(self.after)


class PageOrganizer(QDialog):
    def __init__(self, pages, password, translate, parent=None):
        super().__init__(parent)
        self.t = t = translate
        self.password = password
        self.setWindowTitle(t("Tổ chức trang PDF", "PDF page organizer"))
        self.resize(940, 650)
        self.cache = RasterCache(CACHE_BYTES)
        self.queue, self.errors = {}, set()
        self.pending = self.insertion = None
        self.closed = False
        self.stack = QUndoStack(self)
        self.stack.setUndoLimit(50)
        root = QVBoxLayout(self)
        self.summary = label("", "summary", wrap=True)
        root.addWidget(self.summary)
        self.grid = Grid()
        self.model = GridModel(self, pages)
        self.grid.setModel(self.model)
        self.grid.setViewMode(QListView.ViewMode.IconMode)
        self.grid.setMovement(QListView.Movement.Static)
        self.grid.setResizeMode(QListView.ResizeMode.Adjust)
        self.grid.setUniformItemSizes(True)
        self.grid.setSelectionMode(QListView.SelectionMode.ExtendedSelection)
        self.grid.setDragEnabled(True)
        self.grid.setAcceptDrops(True)
        self.grid.setDragDropMode(QListView.DragDropMode.InternalMove)
        self.grid.setWordWrap(True)
        self.grid.doubleClicked.connect(self.detail)
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self.dispatch)
        self.finished.connect(self.shutdown)
        row = QHBoxLayout()
        root.addLayout(row)
        row.addWidget(menu_button(t("Chọn trang", "Select pages"), [
            (t("Tất cả", "All"), self.grid.selectAll),
            (t("Trang lẻ", "Odd"), lambda: self.select_rows(range(0, len(self.pages), 2))),
            (t("Trang chẵn", "Even"), lambda: self.select_rows(range(1, len(self.pages), 2))),
        ]))
        row.addWidget(menu_button(t("Xoay", "Rotate"), [(f"{a}°", lambda _, angle=a: self.edit("rotate", angle))
                                                      for a in (90, 180, 270)]))
        for title, action in [(t("Xóa", "Delete"), "delete"), (t("Sao chép", "Duplicate"), "copy"),
                              (t("Đảo thứ tự", "Reverse"), "reverse")]:
            self.button(row, title, lambda _, op=action: self.edit(op))
        row.addWidget(menu_button(t("Chèn sau", "Insert after"), [
            (t("Trang trắng A4", "Blank A4 page"), lambda: self.insert([PageRef(None)])),
            (t("Trang từ PDF…", "Pages from PDF…"), self.insert_pdf),
        ]))
        root.addWidget(self.grid, 1)
        footer = QHBoxLayout()
        root.addLayout(footer)
        for title, action, signal, key in [(t("Hoàn tác", "Undo"), self.stack.undo, self.stack.canUndoChanged, "Ctrl+Z"),
                                           (t("Làm lại", "Redo"), self.stack.redo, self.stack.canRedoChanged, "Ctrl+Y")]:
            button = self.button(footer, title, action)
            button.setEnabled(False)
            signal.connect(button.setEnabled)
            QShortcut(QKeySequence(key), self, activated=action)
        QShortcut(QKeySequence.StandardKey.Delete, self.grid, activated=lambda: self.edit("delete"))
        footer.addWidget(label(t("Thu phóng", "Zoom")))
        zoom = QSlider(Qt.Orientation.Horizontal)
        zoom.setRange(80, 240)
        zoom.valueChanged.connect(self.zoom)
        zoom.setValue(140)
        footer.addWidget(zoom)
        footer.addStretch()
        self.button(footer, t("Hủy", "Cancel"), self.reject)
        self.apply_button = self.button(footer, t("Xem trước kết quả", "Preview changes"), self.accept)
        self.model.modelReset.connect(self.refresh)
        self.grid.selectionModel().selectionChanged.connect(self.refresh)
        self.refresh()

    button = staticmethod(DocumentPreview.button)

    @property
    def pages(self):
        return self.model.pages

    def rows(self):
        return sorted(i.row() for i in self.grid.selectedIndexes())

    def refresh(self, *_):
        self.summary.setText(self.t("Trang kết quả ← trang gốc", "Output page ← source page")
                             + f"   ·   {len(self.pages)} " + self.t("trang", "pages")
                             + f"   ·   {len(self.rows())} " + self.t("đã chọn", "selected"))
        self.apply_button.setEnabled(bool(self.pages) and self.insertion is None)

    def zoom(self, size):
        self.grid.setGridSize(QSize(size + 22, size + 56))
        self.grid.setIconSize(QSize(size, size))

    def blank_icon(self, angle):
        key = None, angle
        cached = self.cache.get(key)
        if not cached:
            pix = QPixmap(120, 170)
            pix.fill(Qt.GlobalColor.white)
            cached = (pix.transformed(QTransform().rotate(angle)),)
            self.cache.put(key, cached)
        return QIcon(cached[0])

    def select_rows(self, rows):
        selection = self.grid.selectionModel()
        selection.clearSelection()
        from PySide6.QtCore import QItemSelection
        chosen = QItemSelection()
        for row in rows:
            idx = self.model.index(row)
            chosen.select(idx, idx)
        selection.select(chosen, QItemSelectionModel.SelectionFlag.Select)

    def commit(self, pages):
        if tuple(pages) != self.pages:
            self.stack.push(Change(self.model, pages))

    def move_selected(self, target):
        rows = self.rows()
        selected = set(rows)
        others = [p for i, p in enumerate(self.pages) if i not in selected]
        at = target - sum(i < target for i in rows)
        self.commit(others[:at] + [self.pages[i] for i in rows] + others[at:])
        self.select_rows(range(at, at + len(rows)))

    def edit(self, operation, angle=0):
        selected = set(self.rows())
        if operation == "reverse":
            self.commit(self.pages[::-1])
            return
        pages = []
        for i, page in enumerate(self.pages):
            if i not in selected:
                pages.append(page)
            elif operation == "rotate":
                pages.append(replace(page, rotation=(page.rotation + angle) % 360))
            elif operation == "copy":
                pages.extend((page, page))
        self.commit(pages)
        if operation == "rotate":
            self.select_rows(selected)

    def insert(self, pages):
        at = max(self.rows(), default=len(self.pages)-1) + 1
        self.commit((*self.pages[:at], *pages, *self.pages[at:]))
        self.select_rows(range(at, at + len(pages)))

    def insert_pdf(self):
        name, _ = QFileDialog.getOpenFileName(self, self.t("Chèn trang PDF", "Insert PDF pages"), "", "PDF (*.pdf)")
        if not name or self.insertion:
            return
        expression, ok = QInputDialog.getText(self, Path(name).name, self.t("Trang (trống = tất cả)", "Pages (blank = all)"))
        if ok:
            self.insert_source = Path(name)
            self.insert_expression = expression
            self.insertion = Render(PreviewSource(self.insert_source, self.password), ("count", 0, 1, ()))
            self.insertion.signals.ready.connect(self.insert_ready, Qt.ConnectionType.QueuedConnection)
            self.refresh()
            QThreadPool.globalInstance().start(self.insertion)

    @Slot(object, object, str)
    def insert_ready(self, request, count, error):
        from app.services.pdf_plan import selected_pages
        self.insertion = None
        if self.closed:
            return
        self.refresh()
        try:
            if error:
                raise ValueError(error)
            indices = selected_pages(self.insert_expression, count)
            self.insert([PageRef(self.insert_source, i) for i in indices])
        except (ValueError, RuntimeError) as problem:
            QMessageBox.warning(self, self.windowTitle(), str(problem))

    def detail(self, index):
        ref = self.pages[index.row()]
        if ref.source is None:
            QMessageBox.information(self, self.windowTitle(), self.t("Trang trắng A4", "Blank A4 page") + f" · {ref.rotation}°")
            return
        preview = DocumentPreview(ref.source, self.password, self.t, self, editable=False, initial_page=ref.index+1)
        preview.rotations[ref.index+1] = ref.rotation
        preview.exec()

    def enqueue(self, key, row):
        if self.closed or key in self.errors:
            return
        self.queue[key] = row
        if not self.pending and not self.timer.isActive():
            self.timer.start(0)

    def dispatch(self):
        while self.queue and not self.closed and not self.pending:
            key, row = self.queue.popitem()
            if self.cache.get(key) or row >= len(self.pages) or not self.grid.visualRect(self.model.index(row)).intersects(self.grid.viewport().rect()):
                continue
            self.active_key = key
            self.pending = Render(PreviewSource(key[0], self.password), ("thumb", key[1]+1, 1, ()))
            self.pending.signals.ready.connect(self.loaded, Qt.ConnectionType.QueuedConnection)
            QThreadPool.globalInstance().start(self.pending)

    @Slot(object, object, str)
    def loaded(self, request, data, error):
        self.pending = None
        if self.closed:
            return
        if error:
            self.errors.add(self.active_key)
            self.summary.setText(error)
        else:
            self.cache.put(self.active_key, (QPixmap.fromImage(data[1][0][0]),))
            self.grid.viewport().update()
        self.timer.start(0)

    def shutdown(self, *_):
        self.closed = True
        self.timer.stop()
        self.queue.clear()
