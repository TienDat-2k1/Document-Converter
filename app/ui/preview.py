"""Zoomable page preview with coordinate-linked recognition overlays."""
from math import hypot

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QPen, QPixmap
from PySide6.QtWidgets import QGraphicsScene, QGraphicsView, QHBoxLayout, QPushButton, QStyle

from app.ui.widgets import label, menu_button


class Preview(QGraphicsView):
    clicked = Signal(float, float)
    region_selected = Signal(object)
    boundary_changed = Signal(str, int, float, float)
    zoom_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setMinimumWidth(250)
        self.setDragMode(self.DragMode.ScrollHandDrag)
        self.setBackgroundBrush(QBrush(QColor("#CBD5E1")))
        self.setTransformationAnchor(self.ViewportAnchor.AnchorUnderMouse)
        self.pixmap = QPixmap()
        self.overlays = []
        self.highlight = None
        self.origin = None
        self.selecting = False
        self.view_rotation = 0
        self.boundaries = []
        self.boundary_mode = ""
        self.active_edge = None

    def load(self, data):
        self.boundaries.clear()
        self.active_edge = None
        self.scene().clear()
        self.overlays = []
        self.highlight = None
        self.origin = None
        self.pixmap = QPixmap()
        self.pixmap.loadFromData(data)
        item = self.scene().addPixmap(self.pixmap)
        item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.setSceneRect(QRectF(self.pixmap.rect()))
        self.view_rotation = 0
        self.resetTransform()
        self.fit()
        QTimer.singleShot(0, self, self.fit)

    def fit(self):
        if not self.pixmap.isNull():
            self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
            self.report_zoom()

    def report_zoom(self):
        transform = self.transform()
        scale = hypot(transform.m11(), transform.m12()) * self.viewport().devicePixelRatioF()
        self.zoom_changed.emit(f"{round(scale * 100)}%")

    def zoom(self, multiplier):
        transform = self.transform()
        current = hypot(transform.m11(), transform.m12())
        if .03 <= current * multiplier <= 10:
            self.scale(multiplier, multiplier)
            self.report_zoom()

    def _reset_scale(self):
        self.resetTransform()
        self.rotate(self.view_rotation)

    def fit_width(self):
        if self.pixmap.isNull():
            return
        self._reset_scale()
        width = self.transform().mapRect(self.sceneRect()).width()
        scrollbar = self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)
        available = self.maximumViewportSize().width() - scrollbar - 4
        if available > 0:
            self.scale(available / width, available / width)
            self.centerOn(self.sceneRect().center())
            self.verticalScrollBar().setValue(self.verticalScrollBar().minimum())
            self.report_zoom()

    def actual_size(self):
        if self.pixmap.isNull():
            return
        center = self.mapToScene(self.viewport().rect().center())
        self._reset_scale()
        ratio = 1 / self.viewport().devicePixelRatioF()
        self.scale(ratio, ratio)
        self.centerOn(center)
        self.report_zoom()

    def rotate_view(self, degrees):
        if self.pixmap.isNull():
            return
        # The view changes; annotations and selection remain in source coordinates.
        self.view_rotation = (self.view_rotation + degrees) % 360
        self._reset_scale()
        self.fit()

    def controls(self, translate):
        row = QHBoxLayout()
        level = label("—")
        self.zoom_changed.connect(level.setText)
        for symbol, description, action in [
            ("−", translate("Thu nhỏ", "Zoom out"), lambda: self.zoom(1 / 1.25)),
            ("+", translate("Phóng to", "Zoom in"), lambda: self.zoom(1.25)),
        ]:
            button = QPushButton(symbol)
            button.setFixedWidth(30)
            button.setAutoDefault(False)
            button.setToolTip(description)
            button.setAccessibleName(description)
            button.clicked.connect(action)
            row.addWidget(button)
        row.insertWidget(1, level)
        row.addWidget(menu_button(translate("Góc nhìn", "View"), [
            (translate("Vừa trang", "Fit page"), self.fit),
            (translate("Vừa chiều rộng", "Fit width"), self.fit_width),
            (translate("Kích thước pixel gốc", "Actual pixel size"), self.actual_size),
            (translate("Xoay góc nhìn trái", "Rotate view left"), lambda: self.rotate_view(-90)),
            (translate("Xoay góc nhìn phải", "Rotate view right"), lambda: self.rotate_view(90)),
        ]))
        if not self.pixmap.isNull():
            self.report_zoom()
        return row

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            steps = event.angleDelta().y() / 120 or event.pixelDelta().y() / 60
            self.zoom(1.2 ** steps)
            event.accept()
        else:
            super().wheelEvent(event)

    def selection_mode(self, enabled):
        self.selecting = enabled
        self.setDragMode(self.DragMode.NoDrag if enabled else self.DragMode.ScrollHandDrag)
        self.setCursor(Qt.CursorShape.CrossCursor if enabled else Qt.CursorShape.ArrowCursor)

    def zoom_box(self, box):
        if box and not self.pixmap.isNull():
            self.mark(box)
            rect = self.highlight.rect()
            pad = max(6, min(rect.width(), rect.height()) * .4)
            self.fitInView(rect.adjusted(-pad, -pad, pad, pad), Qt.AspectRatioMode.KeepAspectRatio)
            self.report_zoom()

    def table_edges(self, boxes, mode):
        if self.active_edge:
            self.scene().removeItem(self.active_edge[-1])
        for item in self.boundaries:
            self.scene().removeItem(item)
        self.boundaries.clear()
        self.active_edge = None
        self.boundary_mode = mode
        if not mode or self.pixmap.isNull():
            return
        self.boundaries = [self._rectangle(box, "#008C76") for box in boxes]

    def _start_edge(self, point):
        if not self.boundary_mode:
            return False
        x, y = point.x(), point.y()
        if self.boundary_mode.startswith("insert"):
            if any(item.rect().contains(point) for item in self.boundaries):
                axis = 0 if self.boundary_mode == "insert-column" else 1
                self.boundary_changed.emit("insert", axis, x / self.pixmap.width(), y / self.pixmap.height())
                return True
            return False
        tolerance = 7 / hypot(self.transform().m11(), self.transform().m12())
        edges = []
        for item in self.boundaries:
            rect = item.rect()
            if rect.top() <= y <= rect.bottom():
                edges.extend((abs(x - pos), 0, pos) for pos in (rect.left(), rect.right()))
            if rect.left() <= x <= rect.right():
                edges.extend((abs(y - pos), 1, pos) for pos in (rect.top(), rect.bottom()))
        if not edges or min(edges)[0] > tolerance:
            return False
        _, axis, pos = min(edges)
        extent = self.pixmap.height() if axis else self.pixmap.width()
        if self.boundary_mode == "delete":
            self.boundary_changed.emit("delete", axis, pos / extent, pos / extent)
            return True
        pen = QPen(QColor("#E65228"))
        pen.setCosmetic(True)
        pen.setWidth(2)
        line = self.scene().addLine(0, 0, 0, 0, pen)
        self.active_edge = axis, pos, (x, y)[axis], line
        self._move_edge(point)
        return True

    def _move_edge(self, point):
        axis, pos, origin, line = self.active_edge
        value = pos + (point.x(), point.y())[axis] - origin
        if axis:
            line.setLine(0, value, self.pixmap.width(), value)
        else:
            line.setLine(value, 0, value, self.pixmap.height())
        return value

    def _point(self, position, clamp=False):
        point = self.mapToScene(position.toPoint())
        if clamp:
            return QPointF(max(0, min(self.pixmap.width(), point.x())),
                           max(0, min(self.pixmap.height(), point.y())))
        return point

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self.pixmap.isNull():
            if self._start_edge(self._point(event.position())):
                event.accept()
                return
            self.origin = self._point(event.position(), clamp=self.selecting)
            if self.selecting:
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.active_edge:
            self._move_edge(self._point(event.position(), clamp=True))
            return
        if self.selecting and self.origin is not None:
            rect = QRectF(self.origin, self._point(event.position(), clamp=True)).normalized()
            self.mark(self._normalized(rect))
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.active_edge and event.button() == Qt.MouseButton.LeftButton:
            axis, pos, _, line = self.active_edge
            value = self._move_edge(self._point(event.position(), clamp=True))
            self.scene().removeItem(line)
            self.active_edge = None
            extent = self.pixmap.height() if axis else self.pixmap.width()
            self.boundary_changed.emit("move", axis, pos / extent, value / extent)
            return
        if event.button() == Qt.MouseButton.LeftButton and self.origin is not None:
            point = self._point(event.position(), clamp=self.selecting)
            rect = QRectF(self.origin, point).normalized()
            self.origin = None
            if self.selecting:
                if rect.width() >= 2 and rect.height() >= 2:
                    self.region_selected.emit(self._normalized(rect))
                return
            if rect.width() + rect.height() < 5 and self.sceneRect().contains(point):
                self.clicked.emit(point.x() / self.pixmap.width(), point.y() / self.pixmap.height())
        super().mouseReleaseEvent(event)

    def _normalized(self, rect):
        return (rect.left() / self.pixmap.width(), rect.top() / self.pixmap.height(),
                rect.right() / self.pixmap.width(), rect.bottom() / self.pixmap.height())

    def _rectangle(self, box, color):
        x0, y0, x1, y1 = box
        pen = QPen(QColor(color))
        pen.setCosmetic(True)
        pen.setWidth(2)
        return self.scene().addRect(x0 * self.pixmap.width(), y0 * self.pixmap.height(),
                                    (x1 - x0) * self.pixmap.width(), (y1 - y0) * self.pixmap.height(), pen)

    def mark(self, box):
        if self.highlight is not None:
            self.scene().removeItem(self.highlight)
        self.highlight = self._rectangle(box, "#2563EB") if box else None

    def warnings(self, boxes):
        for item in self.overlays:
            self.scene().removeItem(item)
        self.overlays = [self._rectangle(box, "#D97706") for box in boxes]
