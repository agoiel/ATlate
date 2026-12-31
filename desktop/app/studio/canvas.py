"""Холст страницы Студии: рамки блоков (BlockItem) и интерактивный просмотр (PageView)."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QFrame, QGraphicsItem, QGraphicsPixmapItem, QGraphicsRectItem, QGraphicsScene,
                               QGraphicsView)

from .. import angle
from ..models import Box
from ..ui import theme
from .project import Block


class BlockItem(QGraphicsRectItem):
    """Рамка блока на странице: выделяется, двигается, растягивается за правый нижний угол."""

    HANDLE = 14

    def __init__(self, view: "PageView", block: Block, number: int):
        super().__init__(0, 0, block.box.w, block.box.h)
        self.view, self.block, self.number = view, block, number
        self.setPos(block.box.x, block.box.y)
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable | QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self._resizing = False
        self.overflow = False

    def paint(self, p: QPainter, _opt, _w=None):
        c = theme.palette()
        r = self.rect()
        on = self.block.enabled
        color = QColor(c.primary if on else "#9A8A80")
        if self.overflow:
            color = QColor("#C0392B")
        sel = self.isSelected()
        if sel:
            p.fillRect(r, QColor(color.red(), color.green(), color.blue(), 28))
        pen = QPen(color, 2.5 if sel else 1.6, Qt.PenStyle.SolidLine if sel else Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(r)
        if abs(self.block.angle) >= 0.5:
            # наклонённый текст: тонкой линией — как он стоит на самом деле
            length, thick = angle.oriented_size(r.width(), r.height(), self.block.src_angle)
            tilt_pen = QPen(color, 1.2)
            tilt_pen.setCosmetic(True)
            p.save()
            p.setPen(tilt_pen)
            p.translate(r.center())
            p.rotate(-self.block.angle)
            p.drawRect(QRectF(-length / 2, -thick / 2, length, thick))
            p.restore()
        # номер блока
        k = 1 / max(0.05, self.view.transform().m11())
        d = 22 * k
        badge = QRectF(r.left() - d / 2, r.top() - d / 2, d, d)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawEllipse(badge)
        f = QFont()
        f.setPixelSize(max(1, int(12 * k)))
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(c.on_primary))
        p.drawText(badge, int(Qt.AlignmentFlag.AlignCenter.value), str(self.number))
        if sel:
            h = self.HANDLE * k
            p.setBrush(color)
            p.drawRect(QRectF(r.right() - h / 2, r.bottom() - h / 2, h, h))

    def _on_handle(self, pos: QPointF) -> bool:
        k = 1 / max(0.05, self.view.transform().m11())
        h = self.HANDLE * k
        r = self.rect()
        return abs(pos.x() - r.right()) <= h and abs(pos.y() - r.bottom()) <= h

    def hoverMoveEvent(self, e):
        self.setCursor(Qt.CursorShape.SizeFDiagCursor if self.isSelected() and self._on_handle(e.pos())
                       else Qt.CursorShape.SizeAllCursor)
        super().hoverMoveEvent(e)

    def mousePressEvent(self, e):
        if self.isSelected() and self._on_handle(e.pos()):
            self._resizing = True
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._resizing:
            r = self.rect()
            self.prepareGeometryChange()
            self.setRect(QRectF(0, 0, max(12, e.pos().x()), max(12, e.pos().y())))
            if r != self.rect():
                self.update()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        was_resizing = self._resizing
        self._resizing = False
        super().mouseReleaseEvent(e)
        pos, r = self.pos(), self.rect()
        new = Box(pos.x(), pos.y(), r.width(), r.height())
        old = self.block.box
        if was_resizing or abs(new.x - old.x) > 0.5 or abs(new.y - old.y) > 0.5:
            self.view.on_geometry(self.block, new)


class PageView(QGraphicsView):
    selected = Signal(str)            # id блока
    geometry_changed = Signal(str)
    add_requested = Signal(object)    # Box нового блока
    delete_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.setObjectName("pageView")
        self.scene_ = QGraphicsScene(self)
        self.setScene(self.scene_)
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.pix = QGraphicsPixmapItem()
        self.pix.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.scene_.addItem(self.pix)
        self.items_: dict[str, BlockItem] = {}
        self.show_boxes = True
        self.add_mode = False
        self._rubber: QGraphicsRectItem | None = None
        self._start: QPointF | None = None
        self._fit = True
        self.scene_.selectionChanged.connect(self._on_selection)

    # ------------------------------------------------------------ содержимое
    def set_image(self, img: QImage, keep_view: bool = True) -> None:
        self.pix.setPixmap(QPixmap.fromImage(img))
        self.scene_.setSceneRect(QRectF(0, 0, img.width(), img.height()))
        if not keep_view:
            self._fit = True
            self.fit_width()

    def set_blocks(self, blocks: list[Block], overflow: set[str] | None = None) -> None:
        sel = self.selected_id()
        for it in self.items_.values():
            self.scene_.removeItem(it)
        self.items_.clear()
        for n, b in enumerate(blocks, 1):
            it = BlockItem(self, b, n)
            it.overflow = bool(overflow and b.id in overflow)
            it.setVisible(self.show_boxes)
            self.scene_.addItem(it)
            self.items_[b.id] = it
        if sel and sel in self.items_:
            self.items_[sel].setSelected(True)

    def set_overflow(self, overflow: set[str]) -> None:
        for bid, it in self.items_.items():
            it.overflow = bid in overflow
            it.update()

    def set_boxes_visible(self, on: bool) -> None:
        self.show_boxes = on
        for it in self.items_.values():
            it.setVisible(on)

    def selected_id(self) -> str:
        for bid, it in self.items_.items():
            if it.isSelected():
                return bid
        return ""

    def select(self, bid: str, center: bool = True) -> None:
        for k, it in self.items_.items():
            it.setSelected(k == bid)
        if center and bid in self.items_:
            self.ensureVisible(self.items_[bid], 60, 60)

    def on_geometry(self, block: Block, new: Box) -> None:
        old = block.box
        sx = new.w / max(1.0, old.w)
        sy = new.h / max(1.0, old.h)
        block.lines = [Box(new.x + (ln.x - old.x) * sx, new.y + (ln.y - old.y) * sy, ln.w * sx, ln.h * sy)
                       for ln in block.lines]
        if block.area is not None:
            block.area = new
        block.line_h *= sy
        block.box = new
        self.geometry_changed.emit(block.id)

    def _on_selection(self) -> None:
        self.selected.emit(self.selected_id())

    # ------------------------------------------------------------ масштаб
    def fit_width(self) -> None:
        r = self.scene_.sceneRect()
        if r.width() <= 0:
            return
        k = (self.viewport().width() - 8) / r.width()
        self.setTransform(self.transform().fromScale(k, k))
        self.horizontalScrollBar().setValue(0)
        self.verticalScrollBar().setValue(0)

    def zoom(self, factor: float) -> None:
        self._fit = False
        k = self.transform().m11() * factor
        if 0.05 <= k <= 8:
            self.scale(factor, factor)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._fit:
            pos = self.verticalScrollBar().value()
            self.fit_width()
            self.verticalScrollBar().setValue(pos)

    def wheelEvent(self, e):
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom(1.15 if e.angleDelta().y() > 0 else 1 / 1.15)
            e.accept()
            return
        super().wheelEvent(e)

    # ------------------------------------------------------------ новый блок рамкой
    def start_add(self) -> None:
        self.add_mode = True
        self.viewport().setCursor(Qt.CursorShape.CrossCursor)

    def _stop_add(self) -> None:
        self.add_mode = False
        self.viewport().unsetCursor()
        if self._rubber is not None:
            self.scene_.removeItem(self._rubber)
            self._rubber = None
        self._start = None

    def mousePressEvent(self, e):
        if self.add_mode and e.button() == Qt.MouseButton.LeftButton:
            self._start = self.mapToScene(e.position().toPoint())
            self._rubber = QGraphicsRectItem()
            pen = QPen(QColor(theme.palette().primary), 2, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            self._rubber.setPen(pen)
            self._rubber.setBrush(QBrush(QColor(172, 134, 83, 40)))
            self.scene_.addItem(self._rubber)
            return
        if self.add_mode:
            self._stop_add()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self.add_mode and self._start is not None and self._rubber is not None:
            p = self.mapToScene(e.position().toPoint())
            self._rubber.setRect(QRectF(self._start, p).normalized())
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self.add_mode and self._rubber is not None:
            r = self._rubber.rect().intersected(self.scene_.sceneRect())
            self._stop_add()
            if r.width() >= 10 and r.height() >= 10:
                self.add_requested.emit(Box(r.x(), r.y(), r.width(), r.height()))
            return
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.selected_id():
            self.delete_requested.emit(self.selected_id())
            return
        if e.key() == Qt.Key.Key_Escape and self.add_mode:
            self._stop_add()
            return
        super().keyPressEvent(e)
