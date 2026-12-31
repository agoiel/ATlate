"""Базовые примитивы, анимации и карточки интерфейса (основа для остальных виджетов)."""

from __future__ import annotations

from PySide6.QtCore import (QEasingCurve, QEvent, QPoint, QPropertyAnimation, QSize, Qt, QTimer,
                            QVariantAnimation, Signal)
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLayout, QPushButton, QScrollArea, QSizePolicy,
                               QToolButton, QVBoxLayout, QWidget)

from . import theme


class Clickable(QFrame):
    """Рамка, которая ведёт себя как кнопка, но правильно считает высоту содержимого."""

    clicked = Signal()

    def __init__(self, name: str):
        super().__init__()
        self.setObjectName(name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, e):
        # нажатие нужно «забрать», иначе отпускание кнопки мыши сюда не придёт
        if e.button() == Qt.MouseButton.LeftButton:
            e.accept()
        else:
            super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()


def relayout(w: QWidget) -> None:
    """Пересчитать высоту всех родителей — после того как что-то раскрылось или свернулось."""
    p = w
    while p is not None:
        lay = p.layout()
        if lay is not None:
            lay.invalidate()
            lay.activate()
        if isinstance(p, Clip):
            p.sync()
        p.updateGeometry()
        if isinstance(p, ScrollContent):
            p.schedule()
        p = p.parentWidget()


MAX_H = 16777215


def outer_scroll(w: QWidget) -> QScrollArea | None:
    """Ближайшее окно прокрутки снаружи (не считая собственного списка виджета)."""
    p = w.parentWidget()
    while p is not None:
        if isinstance(p, QScrollArea) and p.objectName() != "dropListArea":
            return p
        p = p.parentWidget()
    return None


def scroll_into_view(w: QWidget, margin: int = 16) -> None:
    """Плавно прокрутить окно так, чтобы виджет был виден целиком (или хотя бы его верх)."""
    sa = outer_scroll(w)
    if sa is None or sa.widget() is None:
        return
    bar = sa.verticalScrollBar()
    top = w.mapTo(sa.widget(), QPoint(0, 0)).y() - margin
    bottom = top + w.height() + 2 * margin
    view = sa.viewport().height()
    cur = bar.value()
    if top < cur:
        target = top
    elif bottom > cur + view:
        target = min(top, bottom - view)
    else:
        return
    target = max(bar.minimum(), min(bar.maximum(), target))
    anim = QPropertyAnimation(bar, b"value", bar)
    anim.setDuration(260)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    anim.setStartValue(cur)
    anim.setEndValue(target)
    anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)


class HeightAnimator:
    """Плавно раскрывает и сворачивает виджет по высоте; соседи сдвигаются вместе с ним."""

    def __init__(self, target: QWidget, owner: QWidget, duration: int = 240):
        self.w = target
        self.owner = owner
        self.anim = QVariantAnimation(owner)
        self.anim.setDuration(duration)
        self.anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.anim.valueChanged.connect(self._step)
        self.anim.finished.connect(self._done)
        self._opening = False
        self._keep_fixed = False
        self.on_opened = None

    def _step(self, v) -> None:
        self.w.setFixedHeight(int(v))
        relayout(self.w)

    def open(self, height: int, keep_fixed: bool = False) -> None:
        """height — до какой высоты раскрыть; keep_fixed — оставить её постоянной (для списка)."""
        self.anim.stop()
        start = self.w.height() if self.w.isVisible() else 0
        self._opening = True
        self._keep_fixed = keep_fixed
        self.w.setFixedHeight(start)
        self.w.setVisible(True)
        self.anim.setStartValue(start)
        self.anim.setEndValue(max(1, height))
        self.anim.start()

    def close(self) -> None:
        self.anim.stop()
        if not self.w.isVisible():
            return
        self._opening = False
        self.anim.setStartValue(self.w.height())
        self.anim.setEndValue(0)
        self.anim.start()

    def _done(self) -> None:
        if self._opening:
            if not self._keep_fixed:
                self.w.setMinimumHeight(0)
                self.w.setMaximumHeight(MAX_H)
            relayout(self.w)
            if self.on_opened is not None:
                self.on_opened()
            scroll_into_view(self.owner)
        else:
            self.w.setVisible(False)
            self.w.setMinimumHeight(0)
            self.w.setMaximumHeight(MAX_H)
            relayout(self.w)


def natural_height(w: QWidget, width: int) -> int:
    lay = w.layout()
    if lay is None:
        return w.sizeHint().height()
    lay.activate()
    if lay.hasHeightForWidth():
        h = lay.totalHeightForWidth(width)
        if h > 0:
            return h
    return lay.totalSizeHint().height()


class Clip(QWidget):
    """Шторка: содержимое всегда своей полной высоты, а видна только верхняя часть.

    Во время анимации карточка «приоткрывается», а не сплющивает содержимое.
    """

    def __init__(self, inner: QWidget):
        super().__init__()
        self.inner = inner
        inner.setParent(self)
        sp = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, w: int) -> int:  # noqa: N802
        return natural_height(self.inner, w)

    def sizeHint(self):  # noqa: N802
        return QSize(self.inner.sizeHint().width(), self.heightForWidth(max(self.width(), 200)))

    def minimumSizeHint(self):  # noqa: N802
        return QSize(self.inner.minimumSizeHint().width(), self.heightForWidth(max(self.width(), 200)))

    def sync(self) -> None:
        self.inner.setGeometry(0, 0, self.width(), self.heightForWidth(self.width()))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.sync()

    def event(self, e):
        if e.type() == QEvent.Type.LayoutRequest:
            self.updateGeometry()
            self.sync()
        return super().event(e)


class ScrollContent(QWidget):
    """Содержимое окна прокрутки. Всегда получает полную высоту для своей ширины.

    Сам QScrollArea иногда отдаёт содержимому только минимальную высоту, и тогда при
    раскрытии карточек тексты наезжают друг на друга. Здесь высота пересчитывается
    после каждого изменения раскладки.
    """

    def __init__(self):
        super().__init__()
        self._pending = False
        self._forced = False
        self._fitted: tuple[int, int] | None = None     # (ширина, высота), под которые уже разложено
        # свой таймер, а не QTimer.singleShot: он удаляется вместе с окном, и отложенный пересчёт
        # не сработает на уже удалённом содержимом (при пересборке окна или при выходе)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self.refit)

    def refit(self) -> None:
        self._pending = False
        forced, self._forced = self._forced, False
        lay = self.layout()
        if lay is None:
            return
        lay.activate()
        h = lay.totalHeightForWidth(self.width()) if lay.hasHeightForWidth() else -1
        h = max(h, lay.totalSizeHint().height(), lay.totalMinimumSize().height())
        if not forced and self._fitted == (self.width(), h):
            # Ничего не изменилось. Без этой проверки окно гоняло раскладку по кругу без остановки:
            # перераскладка ниже сама порождает новый запрос раскладки, тот — новую перераскладку,
            # и так тысячи раз в секунду — целое ядро процессора впустую, даже в простое.
            return
        self._fitted = (self.width(), h)
        if h != self.minimumHeight():
            self.setMinimumHeight(h)
        # заново разложить всё содержимое под текущий размер окна
        lay.invalidate()
        lay.activate()

    def schedule(self, force: bool = True) -> None:
        """Пересчитать высоту чуть позже. force — раскладывать заново, даже если размеры те же
        (явная просьба: что-то раскрылось, свернулось или изменилась ширина)."""
        self._forced = self._forced or force
        if not self._pending:
            self._pending = True
            self._timer.start()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if e.size().width() != e.oldSize().width():
            self.schedule()

    def event(self, e):
        if e.type() == QEvent.Type.LayoutRequest:
            # запрос от самой раскладки: пересчитываем, только если размеры и правда изменились
            self.schedule(force=False)
        return super().event(e)


def _repolish(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)


def label(text: str, name: str = "", wrap: bool = True) -> QLabel:
    lb = QLabel(text)
    if name:
        lb.setObjectName(name)
    lb.setWordWrap(wrap)
    return lb


class ElideLabel(QLabel):
    """Метка в одну строку: если не помещается, обрезается многоточием (полный текст — в подсказке)."""

    def __init__(self, text: str = "", name: str = ""):
        super().__init__()
        if name:
            self.setObjectName(name)
        self._full = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802
        self._full = text
        self._elide()

    def text(self) -> str:
        return self._full

    def _elide(self) -> None:
        shown = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, max(self.width(), 40))
        super().setText(shown)
        self.setToolTip(self._full if shown != self._full else "")

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self._full) + 4, super().sizeHint().height())

    def minimumSizeHint(self):
        return QSize(40, super().minimumSizeHint().height())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._elide()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._elide()
            self.updateGeometry()


def caption(text: str) -> QLabel:
    return label(text, "caption")


def pill(text: str, kind: str = "primary", icon_name: str | None = None, tooltip: str = "") -> QPushButton:
    """Кнопка-таблетка. kind: primary | hero | heroOutline | outline | tonal | link."""
    b = QPushButton(text)
    b.setProperty("kind", kind)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if icon_name:
        c = theme.palette()
        color = {"primary": c.on_primary, "hero": theme.INK, "heroOutline": theme.CREAM}.get(kind, c.primary)
        b.setIcon(theme.icon(icon_name, color, 18))
        b.setIconSize(QSize(18, 18))
    if tooltip:
        b.setToolTip(tooltip)
    return b


def set_pill(b: QPushButton, text: str, kind: str, icon_name: str | None = None) -> None:
    b.setText(text)
    b.setProperty("kind", kind)
    if icon_name:
        c = theme.palette()
        color = {"primary": c.on_primary, "hero": theme.INK, "heroOutline": theme.CREAM}.get(kind, c.primary)
        b.setIcon(theme.icon(icon_name, color, 18))
    _repolish(b)


# ---------------------------------------------------------------- карточка

class Card(QFrame):
    """Карточка со скруглёнными углами: заголовок с иконкой, подпись и содержимое."""

    def __init__(self, title: str, subtitle: str = "", icon_name: str = "", collapsible: bool = False,
                 collapsed: bool = False):
        super().__init__()
        self.setObjectName("card")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 16)
        outer.setSpacing(10)

        head = QWidget()
        hl = QHBoxLayout(head)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(12)
        if icon_name:
            badge = QLabel()
            badge.setObjectName("badge")
            badge.setFixedSize(36, 36)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setPixmap(theme.pixmap(icon_name, theme.palette().primary, 20))
            hl.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(0)
        col.addWidget(ElideLabel(title, "cardTitle"))
        if subtitle:
            col.addWidget(ElideLabel(subtitle, "cardSubtitle"))
        hl.addLayout(col, 1)

        self.body = QWidget()
        self.lay = QVBoxLayout(self.body)
        self.lay.setContentsMargins(0, 4, 0, 0)
        self.lay.setSpacing(10)

        if collapsible:
            self.chevron = QLabel()
            self.chevron.setFixedSize(22, 22)
            hl.addWidget(self.chevron, 0, Qt.AlignmentFlag.AlignVCenter)
            btn = Clickable("collapseHeader")
            bl = QVBoxLayout(btn)
            bl.setContentsMargins(0, 0, 0, 0)
            bl.addWidget(head)
            btn.clicked.connect(self.toggle)
            outer.addWidget(btn)
            self._open = not collapsed
            self.clip = Clip(self.body)
            self.clip.setVisible(self._open)
            outer.addWidget(self.clip)
            self._anim = HeightAnimator(self.clip, self)
            self._render_chev()
        else:
            outer.addWidget(head)
            outer.addWidget(self.body)

    def add(self, w: QWidget | QLayout, stretch: int = 0) -> None:
        if isinstance(w, QLayout):
            self.lay.addLayout(w, stretch)
        else:
            self.lay.addWidget(w, stretch)

    def toggle(self) -> None:
        self._open = not self._open
        if self._open:
            m = self.layout().contentsMargins()
            self._anim.open(self.clip.heightForWidth(self.width() - m.left() - m.right()))
        else:
            self._anim.close()
        self._render_chev()

    def _render_chev(self) -> None:
        pm = theme.pixmap("chevron", theme.palette().primary, 22)
        if self._open:
            pm = pm.transformed(__import__("PySide6.QtGui", fromlist=["QTransform"]).QTransform().rotate(180))
        self.chevron.setPixmap(pm)


# ---------------------------------------------------------------- плитка

class Tile(QToolButton):
    """Плитка быстрого действия: иконка в кружке и подпись."""

    def __init__(self, text: str, icon_name: str, tooltip: str = ""):
        super().__init__()
        self.setObjectName("tile")
        self.setText(text)
        c = theme.palette()
        pm = QPixmap(44, 44)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(c.selected))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(0, 0, 44, 44)
        p.drawPixmap(11, 11, theme.pixmap(icon_name, c.primary, 22))
        p.end()
        self.setIcon(pm)
        self.setIconSize(QSize(44, 44))
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(96)
        if tooltip:
            self.setToolTip(tooltip)
