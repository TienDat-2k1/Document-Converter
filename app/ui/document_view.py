"""Graphics scene and mouse interaction for an original document page."""
from dataclasses import replace
from math import hypot

from PySide6.QtCore import QEasingCurve, QPointF, QPropertyAnimation, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPen
from PySide6.QtWidgets import QGraphicsScene, QGraphicsView, QStyle

from app.core.models import Region


REGION_COLORS = {"text": "#2563EB", "table": "#007C72", "image": "#9333EA", "ignore": "#B45309"}
HANDLES = ((0, 0), (.5, 0), (1, 0), (1, .5), (1, 1), (.5, 1), (0, 1), (0, .5))


class DocumentView(QGraphicsView):
    view_changed = Signal()
    region_focused = Signal(int)
    region_changed = Signal(int, object)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setBackgroundBrush(QBrush(QColor("#CBD5E1")))
        self.setTransformationAnchor(self.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(self.ViewportAnchor.AnchorViewCenter)
        self.setDragMode(self.DragMode.ScrollHandDrag)
        self.setMouseTracking(True)
        self.setMinimumSize(280, 200)
        self.setSceneRect(QRectF())
        self.rotation = 0
        self.fit_mode = "page"
        self.is_pdf = False
        self.regions = ()
        self.focused = -1
        self.kind = "text"
        self.editing = False
        self.redrawing = False
        self.gesture = self.pan = None
        self.base = None
        self.tiles = {}
        self.scrollers = []
        for bar in (self.horizontalScrollBar(), self.verticalScrollBar()):
            animation = QPropertyAnimation(bar, b"value", self)
            animation.setDuration(115)
            animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self.scrollers.append(animation)
            bar.valueChanged.connect(self.view_changed)

    @property
    def scale_factor(self):
        transform = self.transform()
        return hypot(transform.m11(), transform.m12())

    def clear_page(self):
        self.stop_scroll()
        self.gesture = self.pan = None
        self.scene().clear()
        self.tiles.clear()
        self.base = None
        self.setSceneRect(QRectF())
        self.viewport().update()

    def set_page(self, size, rotation, is_pdf, raster):
        self.rotation, self.is_pdf = rotation, is_pdf
        self.setSceneRect(QRectF(0, 0, *size))
        self.base = self.add_raster(raster, False)
        self.set_fit(self.fit_mode, center=self.sceneRect().center())

    def add_raster(self, raster, tile):
        pixmap, (x0, y0, x1, y1), _ = raster
        item = self.scene().addPixmap(pixmap)
        item.setPos(x0, y0)
        item.setTransform(item.transform().scale((x1 - x0) / pixmap.width(), (y1 - y0) / pixmap.height()))
        # At magnifications beyond the native image, preserve its original pixels.
        if self.is_pdf or not tile:
            item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        item.setZValue(1 if tile else 0)
        return item

    def show_tiles(self, keys, cached):
        for key in self.tiles.keys() - keys:
            self.scene().removeItem(self.tiles.pop(key))
        for key in keys - self.tiles.keys():
            raster = cached(key)
            if raster is not None:
                self.tiles[key] = self.add_raster(raster, True)

    def set_fit(self, mode, *, center=None):
        self.fit_mode = mode
        if self.base is None:
            return
        self.stop_scroll()
        center = self.mapToScene(self.viewport().rect().center()) if center is None else center
        factor = self.scale_factor
        self.resetTransform()
        self.rotate(self.rotation)
        extent = self.transform().mapRect(self.sceneRect())
        width, height = self.maximumViewportSize().width() - 4, self.maximumViewportSize().height() - 4
        if mode == "page":
            factor = min(width / extent.width(), height / extent.height())
            center = self.sceneRect().center()
        elif mode == "width":
            if width * extent.height() / extent.width() > height:
                width -= self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)
            factor = width / extent.width()
        elif mode == "actual":
            factor = self.logicalDpiX() / 72 if self.is_pdf else 1 / self.viewport().devicePixelRatioF()
        self.scale(factor, factor)
        self.centerOn(center)
        self.view_changed.emit()

    def zoom(self, factor, position=None):
        if self.base is None:
            return
        self.stop_scroll()
        center = self.viewport().rect().center()
        position = center if position is None else position
        anchor = self.mapToScene(position)
        current = self.scale_factor
        minimum = min(current, min(self.viewport().width() / self.sceneRect().width(),
                                   self.viewport().height() / self.sceneRect().height()) * .25)
        factor = min(64., max(minimum, current * factor)) / current
        self.fit_mode = "zoom"
        self.scale(factor, factor)
        self.centerOn(self.mapToScene(center) + anchor - self.mapToScene(position))
        self.view_changed.emit()

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            steps = event.angleDelta().y() / 120 or event.pixelDelta().y() / 60
            self.zoom(1.25 ** steps, event.position().toPoint())
        elif not event.pixelDelta().isNull():
            self.stop_scroll()
            super().wheelEvent(event)
            return
        else:
            horizontal = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier or event.angleDelta().x())
            animation = self.scrollers[0 if horizontal else 1]
            bar = animation.targetObject()
            start = animation.endValue() if animation.state() == animation.State.Running else bar.value()
            steps = (event.angleDelta().x() or event.angleDelta().y()) / 120
            target = round(max(bar.minimum(), min(bar.maximum(), start - 100 * steps)))
            animation.stop()
            animation.setStartValue(bar.value())
            animation.setEndValue(target)
            animation.start()
        event.accept()

    def stop_scroll(self):
        for animation in self.scrollers:
            animation.stop()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.fit_mode in ("page", "width"):
            self.set_fit(self.fit_mode)
        self.view_changed.emit()

    def set_regions(self, regions, focused):
        self.regions, self.focused = regions, focused
        self.viewport().update()

    def set_editing(self, enabled):
        self.editing = enabled
        self.gesture = None
        self.setDragMode(self.DragMode.NoDrag if enabled else self.DragMode.ScrollHandDrag)
        self.setCursor(Qt.CursorShape.CrossCursor if enabled else Qt.CursorShape.ArrowCursor)
        self.viewport().update()

    def scene_box(self, box):
        x0, y0, x1, y1 = box
        width, height = self.sceneRect().width(), self.sceneRect().height()
        return QRectF(x0 * width, y0 * height, (x1 - x0) * width, (y1 - y0) * height)

    def normalized(self, position, *, clamp=False):
        point = self.viewportTransform().inverted()[0].map(position)
        x, y = point.x() / self.sceneRect().width(), point.y() / self.sceneRect().height()
        return (min(1, max(0, x)), min(1, max(0, y))) if clamp else (x, y)

    def handle_points(self, region):
        rect = self.scene_box(region.box)
        return [self.viewportTransform().map(QPointF(rect.x() + x * rect.width(), rect.y() + y * rect.height()))
                for x, y in HANDLES]

    def hit(self, position):
        if self.focused >= 0:
            for handle, point in zip(HANDLES, self.handle_points(self.regions[self.focused])):
                if abs(point.x() - position.x()) <= 7 and abs(point.y() - position.y()) <= 7:
                    return self.focused, handle
        x, y = self.normalized(position)
        if self.focused >= 0:
            a, b, c, d = self.regions[self.focused].box
            if a <= x <= c and b <= y <= d:
                return self.focused, None
        for index in reversed(range(len(self.regions))):
            a, b, c, d = self.regions[index].box
            if a <= x <= c and b <= y <= d:
                return index, None
        return -1, None

    def mousePressEvent(self, event):
        self.stop_scroll()
        if event.button() == Qt.MouseButton.MiddleButton:
            self.pan = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if not self.editing or self.base is None or event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        index, handle = (-1, None) if self.redrawing else self.hit(event.position())
        point = self.normalized(event.position())
        self.region_focused.emit(index)
        if index >= 0 or all(0 <= value <= 1 for value in point):
            original = self.regions[index] if index >= 0 else None
            self.gesture = (index, handle, point, original, original)
        event.accept()

    def drag_region(self, position):
        index, handle, anchor, original, _ = self.gesture
        x, y = self.normalized(position, clamp=True)
        a, b = anchor
        if original is None:
            box = (min(a, x), min(b, y), max(a, x), max(b, y))
            return Region(self.kind, box) if a != x and b != y else None
        x0, y0, x1, y1 = original.box
        if handle is None:
            dx = max(-x0, min(1 - x1, x - a))
            dy = max(-y0, min(1 - y1, y - b))
            return replace(original, box=(max(0, x0 + dx), max(0, y0 + dy),
                                          min(1, x1 + dx), min(1, y1 + dy)))
        # Use the drag delta so clicking slightly off-center never jumps the edge.
        width = min(x1 - x0, 6 / (self.sceneRect().width() * self.scale_factor))
        height = min(y1 - y0, 6 / (self.sceneRect().height() * self.scale_factor))
        hx, hy = handle
        return replace(original, box=(max(0, min(x1 - width, x0 + x - a)) if hx == 0 else x0,
                                      max(0, min(y1 - height, y0 + y - b)) if hy == 0 else y0,
                                      min(1, max(x0 + width, x1 + x - a)) if hx == 1 else x1,
                                      min(1, max(y0 + height, y1 + y - b)) if hy == 1 else y1))

    def mouseMoveEvent(self, event):
        if self.pan is not None:
            delta = self.pan - event.position()
            self.pan = event.position()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() + round(delta.x()))
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() + round(delta.y()))
            return
        if self.gesture is not None:
            self.gesture = (*self.gesture[:4], self.drag_region(event.position()))
            self.viewport().update()
            return
        if self.editing and self.base is not None:
            index, handle = self.hit(event.position())
            cursor = Qt.CursorShape.CrossCursor if index < 0 else Qt.CursorShape.SizeAllCursor
            if handle is not None:
                vector = self.transform().map(QPointF(handle[0] - .5, handle[1] - .5))
                if abs(vector.x()) < .01:
                    cursor = Qt.CursorShape.SizeVerCursor
                elif abs(vector.y()) < .01:
                    cursor = Qt.CursorShape.SizeHorCursor
                else:
                    cursor = Qt.CursorShape.SizeFDiagCursor if vector.x() * vector.y() < 0 else Qt.CursorShape.SizeBDiagCursor
            self.setCursor(cursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.pan is not None and event.button() == Qt.MouseButton.MiddleButton:
            self.pan = None
            self.setCursor(Qt.CursorShape.CrossCursor if self.editing else Qt.CursorShape.ArrowCursor)
            return
        if self.gesture is not None and event.button() == Qt.MouseButton.LeftButton:
            index, _, _, original, _ = self.gesture
            region = self.drag_region(event.position())
            self.gesture = None
            if region is not None and region != original:
                size = self.transform().mapRect(self.scene_box(region.box))
                if index >= 0 or min(size.width(), size.height()) >= 6:
                    self.region_changed.emit(index, region)
            self.viewport().update()
            return
        super().mouseReleaseEvent(event)

    def drawForeground(self, painter, _):
        if self.base is None:
            return
        regions = list(enumerate(self.regions))
        if self.gesture:
            index, _, _, _, draft = self.gesture
            regions = [(i, region) for i, region in regions if i != index]
            if draft:
                regions.append((len(regions) if index < 0 else index, draft))
        regions.sort(key=lambda item: item[0] == self.focused)
        painter.save()
        painter.resetTransform()
        for index, region in regions:
            selected = index == self.focused
            rect = self.viewportTransform().mapRect(self.scene_box(region.box))
            color = QColor(REGION_COLORS[region.kind])
            fill = QColor(color)
            fill.setAlpha(54 if selected else 36)
            pen = QPen(color, 2 if selected else 1.5)
            if region.kind == "ignore":
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(fill)
            painter.drawRect(rect)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            badge = QRectF(rect.topLeft(), rect.size().boundedTo(QRectF(0, 0, 26, 19).size()))
            painter.drawRect(badge)
            painter.setPen(QColor("white"))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, str(index + 1))
            if selected and self.editing:
                painter.setPen(QPen(color, 1.5))
                painter.setBrush(QColor("white"))
                for point in self.handle_points(region):
                    painter.drawRect(QRectF(point.x() - 3.5, point.y() - 3.5, 7, 7))
        painter.restore()
