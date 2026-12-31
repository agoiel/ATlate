"""Адаптивные раскладки: FlowLayout, Columns и ResponsiveRow."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtWidgets import QBoxLayout, QHBoxLayout, QLayout, QSizePolicy, QVBoxLayout, QWidget

from .widgets_base import relayout


class FlowLayout(QLayout):
    """Элементы идут в ряд и переносятся на новую строку, если не помещаются (кнопки в шапке)."""

    def __init__(self, spacing: int = 8):
        super().__init__()
        self._items = []
        self._sp = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._do(QRect(0, 0, w, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        s = QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        return s

    def _do(self, rect: QRect, test: bool) -> int:
        x, y, line_h = rect.x(), rect.y(), 0
        visible = [it for it in self._items if not (it.widget() and it.widget().isHidden())]
        for it in visible:
            hint = it.sizeHint()
            nx = x + hint.width() + self._sp
            if nx - self._sp > rect.right() + 1 and line_h > 0:
                x = rect.x()
                y += line_h + self._sp
                nx = x + hint.width() + self._sp
                line_h = 0
            if not test:
                it.setGeometry(QRect(QPoint(x, y), hint))
            x = nx
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y()


class Columns(QWidget):
    """Карточки в одну или две колонки — в зависимости от ширины окна.

    В две колонки карточки раскладываются так, чтобы колонки были примерно одной высоты.
    Каждая колонка — отдельный виджет: когда карточка раскрывается, колонка и окно сразу
    пересчитывают высоту.
    """

    def __init__(self, widgets: list[QWidget], breakpoint: int = 820):
        super().__init__()
        self.widgets = widgets
        self.breakpoint = breakpoint
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.lay = QHBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(14)
        self.cols: list[QWidget] = []
        for _ in range(2):
            col = QWidget()
            col.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            cl = QVBoxLayout(col)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.setSpacing(14)
            cl.setAlignment(Qt.AlignmentFlag.AlignTop)
            self.cols.append(col)
            self.lay.addWidget(col, 1)
        self._n = 0
        self._arrange(1)

    def _arrange(self, n: int) -> None:
        if n == self._n:
            return
        self._n = n
        # removeWidget, а не takeAt: старая запись раскладки должна удалиться сразу, иначе Qt
        # продолжает обновлять размеры через неё, и перенесённые карточки перестают расти
        for col in self.cols:
            lay = col.layout()
            for w in self.widgets:
                lay.removeWidget(w)
            while lay.count():  # остались только распорки
                lay.takeAt(0)
        heights = [0] * n
        for w in self.widgets:
            i = heights.index(min(heights))
            self.cols[i].layout().addWidget(w)
            heights[i] += w.sizeHint().height() + 14
        # распорка внизу: карточки не растягиваются, если соседняя колонка длиннее
        for col in self.cols:
            col.layout().addStretch(1)
        self.cols[1].setVisible(n > 1)
        relayout(self)

    def resizeEvent(self, e):
        n = 2 if e.size().width() >= self.breakpoint else 1
        super().resizeEvent(e)
        if n != self._n:
            QTimer.singleShot(0, lambda: self._arrange(n))


class ResponsiveRow(QWidget):
    """Два поля в ряд со стрелкой между ними, а в узком месте — друг под другом."""

    def __init__(self, left: QWidget, middle: QWidget, right: QWidget, breakpoint: int = 420,
                 anchor: QWidget | None = None):
        """anchor — к середине какого виджета выравнивать стрелку (например, к полю списка)."""
        super().__init__()
        self.middle = middle
        self.anchor = anchor
        self.breakpoint = breakpoint
        self.box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(8)
        # всё прижато кверху: когда список под полем раскрывается, соседнее поле и стрелка не съезжают
        self.box.addWidget(left, 1, Qt.AlignmentFlag.AlignTop)
        self.box.addWidget(middle, 0, Qt.AlignmentFlag.AlignTop)
        self.box.addWidget(right, 1, Qt.AlignmentFlag.AlignTop)

    def _place_middle(self) -> None:
        if self.anchor is None or not self.anchor.isVisible():
            return
        y = self.anchor.mapTo(self, QPoint(0, 0)).y() + self.anchor.height() // 2 \
            - max(1, self.middle.sizeHint().height() - self.middle.contentsMargins().top()) // 2
        if y >= 0 and self.middle.contentsMargins().top() != y:
            self.middle.setContentsMargins(0, y, 0, 0)

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self._place_middle)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        QTimer.singleShot(0, self._place_middle)
        narrow = e.size().width() < self.breakpoint
        direction = QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight
        if self.box.direction() != direction:
            # после смены ряд ↔ столбик высота меняется — сообщить карточке и окну
            QTimer.singleShot(0, lambda: self._apply(direction, narrow))

    def _apply(self, direction, narrow: bool) -> None:
        if self.box.direction() == direction:
            return
        self.box.setDirection(direction)
        self.middle.setVisible(not narrow)
        relayout(self)
