"""Раскрывающиеся списки (Dropdown и компактный Select)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from . import theme
from .widgets_base import (Clickable, ElideLabel, HeightAnimator, _repolish, caption, label, natural_height)


class _Choice(QFrame):
    clicked = Signal()

    def __init__(self, title: str, subtitle: str):
        super().__init__()
        self.setObjectName("choice")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 10, 8)
        col = QVBoxLayout()
        col.setSpacing(1)
        t = label(title)
        t.setStyleSheet("font-weight: 600;")
        col.addWidget(t)
        if subtitle:
            col.addWidget(caption(subtitle))
        lay.addLayout(col, 1)
        self.check = QLabel()
        self.check.setFixedSize(22, 22)
        lay.addWidget(self.check)

    def set_checked(self, on: bool) -> None:
        self.setProperty("checked", "true" if on else "false")
        c = theme.palette()
        self.check.setPixmap(theme.pixmap("check", c.primary, 20) if on else QPixmap())
        _repolish(self)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            e.accept()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()


class Dropdown(QFrame):
    """Поле выбора. По нажатию список плавно раскрывается прямо в карточке, соседние карточки
    сдвигаются, а если вариантов много — список прокручивается внутри. Сворачивается так же плавно."""

    changed = Signal(str)

    def __init__(self, caption_text: str, items: list[tuple[str, str, str, str]], current: str):
        """items: (ключ, название, описание, группа)."""
        super().__init__()
        self.setObjectName("dropdown")
        self.items = items
        self.current = current
        self._open = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(0)

        self.header = Clickable("dropHeader")
        hl = QHBoxLayout(self.header)
        hl.setContentsMargins(12, 8, 10, 8)
        col = QVBoxLayout()
        col.setSpacing(1)
        col.addWidget(ElideLabel(caption_text.upper(), "fieldLabel"))
        self.title = ElideLabel("")
        self.title.setStyleSheet("font-size: 11pt; font-weight: 600;")
        self.subtitle = ElideLabel("", "caption")
        col.addWidget(self.title)
        col.addWidget(self.subtitle)
        hl.addLayout(col, 1)
        self.chev = QLabel()
        self.chev.setFixedSize(22, 22)
        hl.addWidget(self.chev)
        self.header.clicked.connect(self.toggle)
        lay.addWidget(self.header)

        self.list = QWidget()
        self.list.setObjectName("dropListContent")
        ll = QVBoxLayout(self.list)
        ll.setContentsMargins(8, 2, 8, 10)
        ll.setSpacing(6)
        self.choices: dict[str, _Choice] = {}
        group = None
        for key, title, sub, grp in items:
            if grp and grp != group:
                group = grp
                ll.addWidget(label(grp, "sectionLabel"))
            ch = _Choice(title, sub)
            ch.clicked.connect(lambda k=key: self._choose(k))
            self.choices[key] = ch
            ll.addWidget(ch)
        ll.addStretch(1)
        self.list.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)

        self.area = QScrollArea()
        self.area.setObjectName("dropListArea")
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setWidget(self.list)
        self.area.setVisible(False)
        lay.addWidget(self.area)
        self._anim = HeightAnimator(self.area, self)
        self._anim.on_opened = self._show_current
        self._render()

    def is_open(self) -> bool:
        return self._open

    def toggle(self) -> None:
        if self._open:
            self.close_list()
        else:
            self.open_list()

    def open_list(self) -> None:
        self._open = True
        need = natural_height(self.list, max(self.width() - 16, 200))
        # список вытягивает свою карточку примерно вдвое; что не поместилось — прокручивается
        card = self.parentWidget()
        while card is not None and card.objectName() != "card":
            card = card.parentWidget()
        base = card.height() if card is not None else self.height() * 3
        limit = max(300, min(base, 520))
        self.area.verticalScrollBar().setValue(0)
        self._anim.open(min(need, limit), keep_fixed=True)
        self._render_state()

    def _show_current(self) -> None:
        ch = self.choices.get(self.current)
        if ch is not None and self.area.verticalScrollBar().value() == 0:
            self.area.ensureWidgetVisible(ch, 0, 12)

    def close_list(self) -> None:
        self._open = False
        self._anim.close()
        self._render_state()

    def select(self, key: str) -> None:
        self.current = key
        self._render()

    def _choose(self, key: str) -> None:
        self.current = key
        self.close_list()
        self._render()
        self.changed.emit(key)

    def _render_state(self) -> None:
        self.setProperty("open", "true" if self._open else "false")
        _repolish(self)
        self._render_chevron()

    def _render(self) -> None:
        item = next((i for i in self.items if i[0] == self.current), self.items[0])
        self.title.setText(item[1])
        self.subtitle.setText(item[2])
        self.subtitle.setVisible(bool(item[2]))
        for k, ch in self.choices.items():
            ch.set_checked(k == item[0])
        self._render_chevron()

    def _render_chevron(self) -> None:
        from PySide6.QtGui import QTransform
        pm = theme.pixmap("chevron", theme.palette().primary, 22)
        if self._open:
            pm = pm.transformed(QTransform().rotate(180))
        self.chev.setPixmap(pm)


class _SelectItem(QFrame):
    clicked = Signal()

    def __init__(self, text: str):
        super().__init__()
        self.setObjectName("selectItem")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 7, 8, 7)
        self.label = ElideLabel(text)
        lay.addWidget(self.label, 1)
        self.check = QLabel()
        self.check.setFixedSize(18, 18)
        lay.addWidget(self.check)

    def set_checked(self, on: bool) -> None:
        self.setProperty("checked", "true" if on else "false")
        self.check.setPixmap(theme.pixmap("check", theme.palette().primary, 16) if on else QPixmap())
        _repolish(self)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            e.accept()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()


class Select(QFrame):
    """Компактный выпадающий список (замена QComboBox).

    По нажатию список плавно раскрывается вниз прямо в карточке — на несколько строк,
    дальше он прокручивается. Умеет то же, что нужно от QComboBox: addItem, clear,
    findData, currentData, setCurrentIndex, setItemText и сигнал currentIndexChanged.
    """

    currentIndexChanged = Signal(int)  # noqa: N815
    VISIBLE_ROWS = 6

    def __init__(self):
        super().__init__()
        self.setObjectName("select")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._items: list[tuple[str, object]] = []
        self._rows: list[_SelectItem] = []
        self._index = -1
        self._open = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(1, 1, 1, 1)
        lay.setSpacing(0)

        self.header = Clickable("selectHeader")
        hl = QHBoxLayout(self.header)
        hl.setContentsMargins(12, 8, 8, 8)
        hl.setSpacing(6)
        self.text = ElideLabel("")
        hl.addWidget(self.text, 1)
        self.chev = QLabel()
        self.chev.setFixedSize(18, 18)
        hl.addWidget(self.chev)
        self.header.clicked.connect(self.toggle)
        lay.addWidget(self.header)

        self.list = QWidget()
        self.list.setObjectName("dropListContent")
        self.list_lay = QVBoxLayout(self.list)
        self.list_lay.setContentsMargins(4, 2, 4, 4)
        self.list_lay.setSpacing(2)
        self.list_lay.addStretch(1)
        self.list.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.area = QScrollArea()
        self.area.setObjectName("dropListArea")
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setWidget(self.list)
        self.area.setVisible(False)
        lay.addWidget(self.area)
        self._anim = HeightAnimator(self.area, self, 200)
        self._anim.on_opened = self._show_current
        self._render_chevron()

    # ------------------------------------------------------------ как у QComboBox
    def addItem(self, text: str, data=None) -> None:  # noqa: N802
        self._items.append((text, data))
        row = _SelectItem(text)
        i = len(self._rows)
        row.clicked.connect(lambda i=i: self._choose(i))
        self._rows.append(row)
        self.list_lay.insertWidget(self.list_lay.count() - 1, row)
        if self._index < 0:
            self._index = 0
            self._render()
        else:
            row.set_checked(False)

    def clear(self) -> None:
        for row in self._rows:
            self.list_lay.removeWidget(row)
            row.hide()
            row.setParent(None)
            row.deleteLater()
        self._rows.clear()
        self._items.clear()
        self._index = -1
        self._render()

    def count(self) -> int:
        return len(self._items)

    def itemText(self, i: int) -> str:  # noqa: N802
        return self._items[i][0] if 0 <= i < len(self._items) else ""

    def itemData(self, i: int):  # noqa: N802
        return self._items[i][1] if 0 <= i < len(self._items) else None

    def setItemText(self, i: int, text: str) -> None:  # noqa: N802
        if 0 <= i < len(self._items):
            self._items[i] = (text, self._items[i][1])
            self._rows[i].label.setText(text)
            if i == self._index:
                self.text.setText(text)

    def findData(self, data) -> int:  # noqa: N802
        for i, (_t, d) in enumerate(self._items):
            if d == data:
                return i
        return -1

    def currentIndex(self) -> int:  # noqa: N802
        return self._index

    def currentData(self):  # noqa: N802
        return self.itemData(self._index)

    def currentText(self) -> str:  # noqa: N802
        return self.itemText(self._index)

    def setCurrentIndex(self, i: int) -> None:  # noqa: N802
        if not 0 <= i < len(self._items) or i == self._index:
            return
        self._index = i
        self._render()
        self.currentIndexChanged.emit(i)

    # ------------------------------------------------------------ раскрытие
    def toggle(self) -> None:
        if self._open:
            self.close_list()
        elif self._items:
            self.open_list()

    def open_list(self) -> None:
        self._open = True
        rows = self._rows[: self.VISIBLE_ROWS]
        need = natural_height(self.list, max(self.width() - 10, 120))
        if len(self._rows) > self.VISIBLE_ROWS:
            # видно несколько строк, остальное прокручивается
            row_h = max((r.sizeHint().height() for r in rows), default=34)
            need = min(need, self.VISIBLE_ROWS * (row_h + 2) + 6 + row_h // 2)
        self.area.verticalScrollBar().setValue(0)
        self._anim.open(need, keep_fixed=True)
        self._render_state()

    def close_list(self) -> None:
        self._open = False
        self._anim.close()
        self._render_state()

    def _show_current(self) -> None:
        if 0 <= self._index < len(self._rows):
            self.area.ensureWidgetVisible(self._rows[self._index], 0, 8)

    def _choose(self, i: int) -> None:
        self.close_list()
        self.setCurrentIndex(i)

    def _render_state(self) -> None:
        self.setProperty("open", "true" if self._open else "false")
        _repolish(self)
        self._render_chevron()

    def _render(self) -> None:
        self.text.setText(self.itemText(self._index))
        for k, row in enumerate(self._rows):
            row.set_checked(k == self._index)

    def _render_chevron(self) -> None:
        from PySide6.QtGui import QTransform
        pm = theme.pixmap("chevron", theme.palette().primary, 18)
        if self._open:
            pm = pm.transformed(QTransform().rotate(180))
        self.chev.setPixmap(pm)
