"""Page navigation, asynchronous rendering and editable region layouts."""
from collections import OrderedDict
from dataclasses import replace
from math import ceil, floor, log2
from pathlib import Path
import json
import weakref

from PySide6.QtCore import (QAbstractListModel, QIODevice, QModelIndex, QObject, QRunnable, QSaveFile,
                            QSize, QThreadPool, QTimer, Qt, Signal, Slot)
from PySide6.QtGui import QIcon, QImage, QKeySequence, QPixmap, QShortcut, QTransform, QUndoCommand, QUndoStack
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QInputDialog,
                               QLabel, QListView, QListWidget, QPushButton, QSpinBox, QSplitter,
                               QVBoxLayout, QWidget)

from app.core.models import DocumentError, PageRegions, REGION_KINDS, Region, page_numbers
from app.services.preview import PreviewSource, TILE
from app.ui.document_view import DocumentView
from app.ui.widgets import label, localized_error, menu_button

REGION_LABELS = {"text": ("Văn bản", "Text"), "table": ("Bảng biểu", "Table"),
                 "image": ("Hình ảnh", "Image"), "ignore": ("Bỏ qua", "Ignore")}
THUMB_EDGE, BASE_EDGE = 144, 920
CACHE_BYTES = 64 * 1024 * 1024


class RasterCache:
    def __init__(self, limit):
        self.limit = limit
        self.entries = OrderedDict()
        self.bytes = 0

    def get(self, key):
        if key not in self.entries:
            return None
        self.entries.move_to_end(key)
        return self.entries[key][0]

    def put(self, key, value):
        pixmap = value[0]
        size = pixmap.width() * pixmap.height() * 4
        if key in self.entries:
            self.bytes -= self.entries.pop(key)[1]
        while self.entries and self.bytes + size > self.limit:
            self.bytes -= self.entries.popitem(last=False)[1][1]
        if size <= self.limit:
            self.entries[key] = (value, size)
            self.bytes += size


class RenderSignals(QObject):
    ready = Signal(object, object, str)


class Render(QRunnable):
    def __init__(self, source, request):
        super().__init__()
        self.source, self.request = source, request
        self.signals = RenderSignals()

    def run(self):
        mode, number, scale, tiles = self.request
        try:
            if mode == "count":
                result = self.source.count()
            else:
                edge = {"base": BASE_EDGE, "thumb": THUMB_EDGE}.get(mode, 0)
                size, rasters = self.source.page(number, edge=edge, scale=scale, tiles=tiles)
                images = []
                for raster in rasters:
                    image = raster.image
                    pixels = image.tobytes()
                    images.append((QImage(pixels, image.width, image.height, image.width * 3,
                                          QImage.Format.Format_RGB888).copy(), raster.rect))
                result = size, images
        except Exception as error:
            self.signals.ready.emit(self.request, None, str(error) or type(error).__name__)
        else:
            self.signals.ready.emit(self.request, result, "")


class Thumbnails(QAbstractListModel):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.count = 0

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self.count

    def set_count(self, count):
        self.beginResetModel()
        self.count = count
        self.endResetModel()

    def refresh(self, number):
        index = self.index(number - 1)
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.DecorationRole])

    def data(self, index, role):
        if not index.isValid():
            return None
        number = index.row() + 1
        if role == Qt.ItemDataRole.DisplayRole:
            return self.editor.t("Trang", "Page") + f" {number}"
        if role == Qt.ItemDataRole.DecorationRole:
            raster = self.editor.cache.get(("thumb", number))
            if raster is not None:
                angle = self.editor.angle(number)
                return QIcon(raster[0].transformed(QTransform().rotate(angle)) if angle else raster[0])
        if role == Qt.ItemDataRole.SizeHintRole:
            return QSize(126, 125)
        return None


class LayoutChange(QUndoCommand):
    def __init__(self, editor, label, changes, focus):
        super().__init__(label)
        self.editor = weakref.ref(editor)
        self.before = {number: editor.layouts.get(number) for number in changes}
        self.after = changes
        self.before_focus = (editor.number, editor.focused)
        self.after_focus = (editor.number, focus)

    def undo(self):
        self.editor().update_layouts(self.before, self.before_focus)

    def redo(self):
        self.editor().update_layouts(self.after, self.after_focus)


class DocumentPreview(QDialog):
    def __init__(self, path, password, translate, parent=None, *, layouts=(), region_mode=False,
                 editable=True, initial_page=1, focus_region=-1, embedded=False):
        super().__init__(parent)
        self.t = t = translate
        self.embedded = embedded
        self.source = PreviewSource(Path(path), password)
        self.setWindowTitle(f"{t('Xem trước tài liệu', 'Document preview')} · {Path(path).name}")
        if embedded:
            self.setWindowFlags(Qt.WindowType.Widget)
        else:
            self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
            available = self.screen().availableGeometry()
            self.resize(min(1240, available.width() - 32), min(840, available.height() - 54))
        self.layouts = {layout.number: layout for layout in layouts}
        self.cache = RasterCache(CACHE_BYTES)
        self.count = self.number = 0
        self.initial_page, self.initial_focus = initial_page, focus_region
        self.focused = self.redraw_index = -1
        self.pending = None
        self.closed = False
        self.errors = {}
        self.stack = QUndoStack(self)
        self.stack.setUndoLimit(100)
        self.view = DocumentView()
        self.thumbnails = QListView()
        self.thumbnails.setUniformItemSizes(True)
        self.thumbnails.setIconSize(QSize(102, 98))
        self.thumbnails.setVerticalScrollMode(self.thumbnails.ScrollMode.ScrollPerPixel)
        self.thumb_model = Thumbnails(self)
        self.thumbnails.setModel(self.thumb_model)
        self.thumbnails.selectionModel().currentChanged.connect(
            lambda current, _: self.go(current.row() + 1) if current.isValid() else None)
        self.thumbnails.verticalScrollBar().valueChanged.connect(self.schedule)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.dispatch)
        self.view.view_changed.connect(self.schedule)
        self.view.region_focused.connect(self.select_region)
        self.view.region_changed.connect(self.change_region)

        root = QVBoxLayout(self)
        root.setContentsMargins(*((0, 0, 0, 0) if embedded else (12, 10, 12, 10)))
        root.setSpacing(7)
        row = QHBoxLayout()
        if not embedded:
            thumbnails = self.button(row, t("Trang thu nhỏ", "Thumbnails"),
                                     lambda checked: (self.thumbnails.setVisible(checked), self.schedule()))
            thumbnails.setCheckable(True)
            thumbnails.setChecked(True)
        self.previous = self.button(row, "‹", lambda: self.go(self.number - 1), t("Trang trước · Ctrl+PgUp", "Previous page · Ctrl+PgUp"))
        for shortcut, delta in (("Ctrl+PgUp", -1), ("Ctrl+PgDown", 1)):
            key = QShortcut(QKeySequence(shortcut), self, activated=lambda step=delta: self.go(self.number + step))
            key.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.page_input = QSpinBox()
        self.page_input.setAccessibleName(t("Số trang", "Page number"))
        self.page_input.setKeyboardTracking(False)
        self.page_input.setRange(1, 1)
        self.page_input.valueChanged.connect(self.go)
        line = self.page_input.lineEdit()
        line.returnPressed.connect(self.page_input.interpretText)
        row.addWidget(self.page_input)
        self.total = label("/ …")
        row.addWidget(self.total)
        self.next = self.button(row, "›", lambda: self.go(self.number + 1), t("Trang sau · Ctrl+PgDown", "Next page · Ctrl+PgDown"))
        self.previous.setEnabled(False)
        self.next.setEnabled(False)
        row.addStretch()
        self.rotations = {}
        self.rotation_label = label("0°")
        self.zoom_label = label("—")
        self.button(row, "−", lambda: self.view.zoom(.8), t("Thu nhỏ", "Zoom out"))
        row.addWidget(self.zoom_label)
        self.button(row, "+", lambda: self.view.zoom(1.25), t("Phóng to", "Zoom in"))
        view_actions = [
            (t("Vừa trang", "Fit page"), lambda: self.view.set_fit("page")),
            (t("Vừa chiều rộng", "Fit width"), lambda: self.view.set_fit("width")),
            (t("Kích thước thực", "Actual size"), lambda: self.view.set_fit("actual")),
            (t("Xoay trái 90°", "Rotate left 90°"), lambda: self.rotate(-90)),
            (t("Xoay phải 90°", "Rotate right 90°"), lambda: self.rotate(90)),
        ]
        if not embedded:
            view_actions.append((t("Toàn màn hình · F11", "Full screen · F11"), self.toggle_fullscreen))
            QShortcut(QKeySequence("F11"), self, activated=self.toggle_fullscreen)
        row.addWidget(menu_button(t("Góc nhìn", "View"), view_actions))
        if not embedded:
            row.addWidget(self.rotation_label)
        root.addLayout(row)
        split = QSplitter()
        split.addWidget(self.thumbnails)
        self.thumbnails.setVisible(not embedded)
        split.addWidget(self.view)
        self.thumbnails.setMinimumWidth(136)
        self.thumbnails.setMaximumWidth(225)
        split.setStretchFactor(1, 1)
        self.kind = self.region_list = self.draw = self.enabled = None
        if editable:
            split.addWidget(self.region_panel(region_mode))
            split.setSizes([145, 800, 240])
        else:
            split.setSizes([145, 930])
        root.addWidget(split, 1)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.hide()
        root.addWidget(self.status)
        self.status.setText(t("Đang mở tài liệu…", "Opening document…"))
        self.status.show()
        self.region_count = label("", "summary")
        footer = QHBoxLayout()
        if editable:
            footer.addWidget(self.region_count)
        elif not embedded:
            footer.addWidget(label(t("Ctrl + lăn chuột để thu phóng", "Ctrl + wheel to zoom")))
        footer.addStretch()
        if editable:
            self.button(footer, t("Hủy", "Cancel"), self.reject)
            apply = self.button(footer, t("Áp dụng vùng", "Apply regions"), self.apply)
            apply.setObjectName("primary")
        elif not embedded:
            self.button(footer, t("Đóng", "Close"), self.reject)
        if not embedded:
            root.addLayout(footer)
        self.finished.connect(self.shutdown)
        self.schedule()

    @staticmethod
    def button(layout, label, handler, tooltip=""):
        button = QPushButton(label)
        button.setAutoDefault(False)
        if len(label) == 1:
            button.setFixedWidth(30)
        button.setToolTip(tooltip)
        button.setAccessibleName(tooltip or label)
        button.clicked.connect(handler)
        layout.addWidget(button)
        return button

    def region_panel(self, enabled):
        t = self.t
        panel = QWidget()
        panel.setMinimumWidth(208)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(7, 0, 0, 0)
        layout.addWidget(label(t("Vùng nhận dạng", "Recognition regions"), "section"))
        modes = QHBoxLayout()
        pan = self.button(modes, t("Di chuyển", "Pan"), lambda: None, t(
            "Kéo trang để di chuyển", "Drag the page to pan"))
        self.draw = self.button(modes, t("Chọn vùng", "Select regions"), lambda: None, t(
            "Kéo để tạo hoặc chỉnh vùng trên trang", "Drag to create or edit a region on the page"))
        group = QButtonGroup(panel)
        for button in (pan, self.draw):
            button.setCheckable(True)
            button.setObjectName("mode")
            group.addButton(button)
        (self.draw if enabled else pan).setChecked(True)
        self.draw.toggled.connect(self.set_editing)
        layout.addLayout(modes)
        self.enabled = QCheckBox(t("Chỉ xử lý vùng đã chọn", "Process selected regions only"))
        self.enabled.setToolTip(t("Khi bật, chỉ xuất các vùng văn bản, bảng hoặc hình ảnh đã đánh dấu.",
                                  "When enabled, export only marked text, table or image regions."))
        self.enabled.setChecked(enabled)
        layout.addWidget(self.enabled)
        self.view.set_editing(enabled)
        self.kind = QComboBox()
        for kind in REGION_KINDS:
            self.kind.addItem(t(*REGION_LABELS[kind]), kind)
        self.kind.setAccessibleName(t("Loại vùng", "Region type"))
        self.kind.currentIndexChanged.connect(self.change_kind)
        layout.addWidget(self.kind)
        self.region_list = QListWidget()
        self.region_list.setAccessibleName(t("Vùng trên trang hiện tại", "Regions on the current page"))
        self.region_list.currentRowChanged.connect(self.select_region)
        layout.addWidget(self.region_list, 1)
        self.button(layout, t("Thêm vùng", "Add region"), self.begin_new_region)
        row = QHBoxLayout()
        self.redraw = self.button(row, t("Vẽ lại", "Redraw"), self.begin_redraw)
        self.remove = self.button(row, t("Xóa vùng", "Delete"), self.delete_region)
        self.remove.setObjectName("danger")
        layout.addLayout(row)
        row = QHBoxLayout()
        undo = self.button(row, t("Hoàn tác", "Undo"), self.stack.undo)
        redo = self.button(row, t("Làm lại", "Redo"), self.stack.redo)
        for button, signal, shortcut, command in (
            (undo, self.stack.canUndoChanged, QKeySequence.StandardKey.Undo, self.stack.undo),
            (redo, self.stack.canRedoChanged, QKeySequence.StandardKey.Redo, self.stack.redo),
        ):
            button.setEnabled(False)
            signal.connect(button.setEnabled)
            QShortcut(QKeySequence(shortcut), self, activated=command)
        layout.addLayout(row)
        for widget in (self.region_list, self.view):
            shortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), widget, activated=self.delete_region)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        layout.addWidget(menu_button(t("Thao tác với vùng", "Region actions"), [
            (t("Sao chép sang các trang…", "Copy to pages…"), self.copy_regions),
            (t("Lưu mẫu vùng…", "Save region template…"), self.save_template),
            (t("Nạp mẫu vùng…", "Load region template…"), self.load_template),
            (t("Xóa vùng trên trang", "Clear page regions"), self.clear_page_regions),
            (t("Xóa tất cả vùng", "Clear all regions"), self.clear_regions),
        ]))
        return panel

    def schedule(self, *_):
        if not self.closed:
            self.timer.start(40)

    def request(self, mode, number=0, scale=1., tiles=()):
        self.pending = worker = Render(self.source, (mode, number, scale, tuple(tiles)))
        worker.signals.ready.connect(self.rendered, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(worker)

    def dispatch(self):
        if self.closed or self.pending is not None:
            return
        if not self.count:
            if ("count", 0) not in self.errors:
                self.request("count")
            return
        base = self.cache.get(("base", self.number))
        if self.view.base is None:
            if base is None:
                if ("base", self.number) not in self.errors:
                    self.request("base", self.number)
                return
            self.view.set_page(base[2], self.angle(self.number), self.source.is_pdf, base)
        ratio = self.view.scale_factor * self.view.viewport().devicePixelRatioF()
        actual_scale = self.view.logicalDpiX() / 72 if self.source.is_pdf else 1 / self.view.viewport().devicePixelRatioF()
        self.zoom_label.setText(f"{round(self.view.scale_factor / actual_scale * 100)}%")
        keys = set()
        if ratio > self.view.base.pixmap().width() / self.view.sceneRect().width() * 1.03:
            scale = min(64., 2 ** (ceil(2 * log2(ratio)) / 2)) if self.source.is_pdf else 1.
            area = self.view.mapToScene(self.view.viewport().rect()).boundingRect().intersected(self.view.sceneRect())
            if not area.isEmpty():
                keys = {("tile", self.number, scale, x, y)
                        for y in range(floor(area.top() * scale / TILE), ceil(area.bottom() * scale / TILE))
                        for x in range(floor(area.left() * scale / TILE), ceil(area.right() * scale / TILE))}
        self.view.show_tiles(keys, self.cache.get)
        missing = sorted(key for key in keys if key not in self.view.tiles and key not in self.errors)
        if missing:
            self.request("tile", self.number, missing[0][2], [key[-2:] for key in missing[:8]])
            return
        if self.thumbnails.isHidden():
            return
        first = self.thumbnails.verticalScrollBar().value() // 125
        visible = ceil(self.thumbnails.viewport().height() / 125) + 2
        candidates = dict.fromkeys([self.number, *range(first + 1, min(self.count, first + visible) + 1)])
        for number in candidates:
            if ("thumb", number) not in self.errors and self.cache.get(("thumb", number)) is None:
                self.request("thumb", number)
                return

    @Slot(object, object, str)
    def rendered(self, request, result, error):
        self.pending = None
        if self.closed:
            return
        mode, number, scale, tiles = request
        if error:
            keys = [("tile", number, scale, *tile) for tile in tiles] if tiles else [(mode, number)]
            self.errors.update(dict.fromkeys(keys, error))
            if number in (0, self.number) and mode != "thumb":
                self.status.setText(localized_error(error, self.t))
        elif mode == "count":
            self.count = result
            self.thumb_model.set_count(result)
            self.total.setText(f" / {result}")
            self.page_input.setMaximum(result)
            self.go(max(1, min(self.initial_page, result)))
            self.select_region(self.initial_focus)
        else:
            size, images = result
            for index, (image, rect) in enumerate(images):
                key = (mode, number, scale, *tiles[index]) if tiles else (mode, number)
                self.cache.put(key, (QPixmap.fromImage(image), rect, size))
            if mode == "thumb":
                self.thumb_model.refresh(number)
            elif mode == "base" and number == self.number:
                self.status.clear()
        self.schedule()

    def shutdown(self, *_):
        self.closed = True
        self.timer.stop()
        if self.pending is not None:
            self.pending.signals.ready.disconnect(self.rendered)
            self.pending = None

    def angle(self, number):
        if number in self.rotations:
            return self.rotations[number]
        layout = self.layouts.get(number)
        if layout is not None and layout.rotation is not None:
            return (-90 * layout.rotation) % 360
        return 0

    def go(self, number):
        if not 1 <= number <= self.count or number == self.number:
            return
        self.number = number
        self.focused = self.redraw_index = -1
        self.view.redrawing = False
        self.view.clear_page()
        index = self.thumb_model.index(number - 1)
        self.thumbnails.setCurrentIndex(index)
        self.thumbnails.scrollTo(index)
        self.page_input.setValue(number)
        self.previous.setEnabled(number > 1)
        self.next.setEnabled(number < self.count)
        self.rotation_label.setText(f"{self.angle(number)}°")
        error = self.errors.get(("base", number))
        self.status.setText(localized_error(error, self.t) if error else "" if self.cache.get(("base", number))
                            else self.t("Đang hiển thị trang…", "Rendering page…"))
        self.refresh_regions()
        self.schedule()

    def rotate(self, delta):
        if not self.number:
            return
        angle = (self.angle(self.number) + delta) % 360
        if self.draw is not None:
            layout = replace(self.current_layout(), rotation=(-angle // 90) % 4)
            self.commit({self.number: layout}, self.t("Xoay trang", "Rotate page"), self.focused)
        else:
            self.rotations[self.number] = angle
            self.apply_rotation()

    def apply_rotation(self):
        angle = self.angle(self.number)
        self.rotation_label.setText(f"{angle}°")
        self.thumb_model.refresh(self.number)
        if self.view.rotation != angle:
            self.view.rotation = angle
            self.view.set_fit(self.view.fit_mode)

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.setWindowState(self.previous_window_state)
        else:
            self.previous_window_state = self.windowState()
            self.showFullScreen()

    def keyPressEvent(self, event):
        if self.embedded and event.key() == Qt.Key.Key_Escape:
            event.ignore()
            return
        if event.key() == Qt.Key.Key_Escape and self.isFullScreen():
            self.toggle_fullscreen()
            return
        if event.key() == Qt.Key.Key_Escape and self.view.redrawing:
            self.redraw_index = -1
            self.view.redrawing = False
            self.status.clear()
            return
        super().keyPressEvent(event)

    def current_layout(self):
        return self.layouts.get(self.number, PageRegions(self.number, ()))

    def refresh_regions(self):
        regions = self.current_layout().regions
        if self.region_list is not None:
            total = sum(len(page.regions) for page in self.layouts.values())
            self.region_count.setText(self.t(f"{len(regions)} vùng trên trang · {total} vùng tổng cộng",
                                             f"{len(regions)} regions on page · {total} total"))
            self.region_list.blockSignals(True)
            self.region_list.clear()
            for index, region in enumerate(regions, 1):
                self.region_list.addItem(f"{index}  {self.t(*REGION_LABELS[region.kind])}")
            self.region_list.blockSignals(False)
        self.select_region(self.focused)

    def select_region(self, index):
        regions = self.current_layout().regions
        self.focused = index if 0 <= index < len(regions) else -1
        self.view.set_regions(regions, self.focused)
        if self.region_list is None:
            return
        self.region_list.blockSignals(True)
        self.region_list.setCurrentRow(self.focused)
        self.region_list.blockSignals(False)
        self.redraw.setEnabled(self.focused >= 0)
        self.remove.setEnabled(self.focused >= 0)
        if self.focused >= 0:
            self.kind.blockSignals(True)
            self.kind.setCurrentIndex(REGION_KINDS.index(regions[self.focused].kind))
            self.kind.blockSignals(False)
        self.view.kind = self.kind.currentData()

    def set_editing(self, enabled):
        self.view.set_editing(enabled)
        if not enabled:
            self.redraw_index = -1
            self.view.redrawing = False

    def begin_redraw(self):
        self.redraw_index = self.focused
        self.draw.setChecked(True)
        self.view.redrawing = True
        self.status.setText(self.t("Kéo để vẽ lại vùng đã chọn. Nhấn Esc để hủy.",
                                   "Drag to redraw the selected region. Press Esc to cancel."))

    def begin_new_region(self):
        self.redraw_index = -1
        self.select_region(-1)
        self.draw.setChecked(True)
        self.view.redrawing = True
        self.status.setText(self.t("Chọn loại vùng rồi kéo trên trang, kể cả bên trong vùng đã có.",
                                   "Choose a region type, then drag on the page, including inside existing regions."))

    def change_region(self, index, region):
        layout = self.current_layout()
        regions = list(layout.regions)
        if self.view.redrawing:
            self.status.clear()
        if self.redraw_index >= 0:
            index = self.redraw_index
            region = replace(region, kind=regions[index].kind)
            self.redraw_index = -1
            self.view.redrawing = False
        if index < 0:
            index = len(regions)
            regions.append(region)
        else:
            regions[index] = region
        self.commit({self.number: replace(layout, regions=tuple(regions))},
                    self.t("Sửa vùng", "Edit region"), index)

    def change_kind(self, _):
        kind = self.kind.currentData()
        self.view.kind = kind
        if self.focused >= 0:
            region = self.current_layout().regions[self.focused]
            regions = list(self.current_layout().regions)
            regions[self.focused] = replace(region, kind=kind)
            self.commit({self.number: replace(self.current_layout(), regions=tuple(regions))},
                        self.t("Đổi loại vùng", "Change region type"), self.focused)

    def delete_region(self):
        if self.focused < 0:
            return
        layout = self.current_layout()
        regions = layout.regions[:self.focused] + layout.regions[self.focused + 1:]
        self.commit({self.number: replace(layout, regions=regions)}, self.t("Xóa vùng", "Delete region"))

    def clear_page_regions(self):
        self.commit({self.number: replace(self.current_layout(), regions=())},
                    self.t("Xóa vùng trên trang", "Clear page regions"))

    def clear_regions(self):
        self.commit({n: replace(page, regions=()) for n, page in self.layouts.items() if page.regions},
                    self.t("Xóa tất cả vùng", "Clear all regions"))

    def commit(self, changes, label, focus=-1):
        changes = {n: layout for n, layout in changes.items()
                   if n and layout != self.layouts.get(n, PageRegions(n, ()))}
        if changes:
            self.stack.push(LayoutChange(self, label, changes, focus))

    def update_layouts(self, changes, focus):
        for number, layout in changes.items():
            if layout is None or (not layout.regions and layout.rotation is None):
                self.layouts.pop(number, None)
            else:
                self.layouts[number] = layout
            self.thumb_model.refresh(number)
        if self.number not in changes:
            return
        self.redraw_index = -1
        self.view.redrawing = False
        self.focused = focus[1] if focus[0] == self.number else -1
        self.apply_rotation()
        self.refresh_regions()

    def copy_regions(self):
        source = self.current_layout()
        if not source.regions:
            return
        value, ok = QInputDialog.getText(self, self.t("Sao chép bố cục vùng", "Copy region layout"),
                                        self.t("Thay bố cục tại các trang (ví dụ 2,4-7):",
                                               "Replace the layout on pages (e.g. 2,4-7):"))
        if ok and value.strip():
            try:
                targets = page_numbers(value, self.count)
            except DocumentError as error:
                self.status.setText(str(error))
                return
            self.commit({index + 1: replace(source, number=index + 1) for index in targets},
                        self.t("Sao chép bố cục vùng", "Copy region layout"), self.focused)

    def save_template(self):
        page = self.current_layout()
        if not page.regions:
            self.status.setText(self.t("Hãy vẽ vùng trên trang hiện tại.", "Draw regions on the current page."))
            return
        path, _ = QFileDialog.getSaveFileName(self, self.t("Lưu mẫu vùng", "Save region template"),
                                              "regions.json", "JSON (*.json)")
        if not path:
            return
        file = QSaveFile(path)
        data = json.dumps({"version": 1, "rotation": page.rotation,
                           "regions": [{"kind": r.kind, "box": r.box} for r in page.regions]}).encode()
        if not file.open(QIODevice.OpenModeFlag.WriteOnly) or file.write(data) != len(data) or not file.commit():
            self.status.setText(file.errorString())
        else:
            self.status.setText(self.t("Đã lưu mẫu vùng.", "Region template saved."))

    def load_template(self):
        if not self.number:
            return
        path, _ = QFileDialog.getOpenFileName(self, self.t("Nạp mẫu vùng", "Load region template"), "", "JSON (*.json)")
        if not path:
            return
        try:
            with Path(path).open("rb") as file:
                contents = file.read(1_000_001)
            if len(contents) > 1_000_000:
                raise ValueError
            data = json.loads(contents)
            angle = data["rotation"]
            if data["version"] != 1 or angle is not None and (type(angle) is not int or angle not in range(4)):
                raise ValueError
            regions = tuple(Region(item["kind"], tuple(item["box"])) for item in data["regions"])
            if not regions:
                raise ValueError
        except (KeyError, TypeError, ValueError, OSError):
            self.status.setText(self.t("Mẫu vùng không hợp lệ.", "Invalid region template."))
            return
        self.commit({self.number: PageRegions(self.number, regions, angle)}, self.t("Nạp mẫu vùng", "Load template"))
        self.status.setText(self.t("Đã nạp mẫu vào trang hiện tại.", "Template loaded on the current page."))

    def apply(self):
        if self.enabled.isChecked() and not any(region.kind != "ignore" for page in self.layouts.values()
                                                for region in page.regions):
            self.status.setText(self.t("Hãy chọn ít nhất một vùng Văn bản, Bảng biểu hoặc Hình ảnh.",
                                       "Add at least one Text, Table or Image region."))
            return
        self.accept()
