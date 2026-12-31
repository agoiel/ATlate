"""Поля ввода, числовые степперы, переключатели, метки статуса и декоративная шапка."""

from __future__ import annotations

from PySide6.QtCore import Property, QEasingCurve, QPoint, QPropertyAnimation, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QSizePolicy, QVBoxLayout, QWidget)

from . import theme
from .widgets_base import caption, label, pill


# ---------------------------------------------------------------- поле ввода с подписью

class Field(QWidget):
    edited = Signal(str)

    def __init__(self, caption_text: str, value: str = "", placeholder: str = "", secret: bool = False):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        if caption_text:
            lay.addWidget(label(caption_text.upper(), "fieldLabel"))
        self.edit = QLineEdit(value)
        self.edit.setPlaceholderText(placeholder)
        if secret:
            self.edit.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self.edit.editingFinished.connect(lambda: self.edited.emit(self.edit.text().strip()))
        lay.addWidget(self.edit)


# ---------------------------------------------------------------- число с кнопками − и +

class Stepper(QWidget):
    changed = Signal(float)

    def __init__(self, title: str, subtitle: str, value: float, step: float, lo: float, hi: float, fmt):
        super().__init__()
        self.value, self.step, self.lo, self.hi, self.fmt = value, step, lo, hi, fmt
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        col = QVBoxLayout()
        col.setSpacing(0)
        col.addWidget(label(title))
        if subtitle:
            col.addWidget(caption(subtitle))
        lay.addLayout(col, 1)
        minus = pill("−", "round")
        plus = pill("+", "round")
        self.out = QLabel()
        self.out.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.out.setMinimumWidth(56)
        self.out.setStyleSheet("font-weight: 600;")
        for b in (minus, plus):
            b.setAutoRepeat(True)       # можно держать кнопку нажатой
            b.setAutoRepeatDelay(350)
            b.setAutoRepeatInterval(60)
        minus.clicked.connect(lambda: self._change(-step))
        plus.clicked.connect(lambda: self._change(step))
        lay.addWidget(minus)
        lay.addWidget(self.out)
        lay.addWidget(plus)
        self._render()

    def _change(self, d: float) -> None:
        self.value = round(min(self.hi, max(self.lo, self.value + d)), 2)
        self._render()
        self.changed.emit(self.value)

    def _render(self) -> None:
        self.out.setText(self.fmt(self.value))


# ---------------------------------------------------------------- переключатель

class Toggle(QAbstractButton):
    """Переключатель в стиле Android с плавным движением."""

    def __init__(self, checked: bool = False):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(46, 26)
        self._pos = 1.0 if checked else 0.0
        # свойство анимации — knob (положение ползунка); имя pos занято положением самого виджета
        self._anim = QPropertyAnimation(self, b"knob", self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate)

    def _animate(self, on: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def _get_pos(self) -> float:
        return self._pos

    def _set_pos(self, v: float) -> None:
        self._pos = v
        self.update()

    knob = Property(float, _get_pos, _set_pos)

    def paintEvent(self, _):
        c = theme.palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QColor(c.primary) if self.isChecked() else QColor(c.border)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(0, 3, 46, 20), 10, 10)
        x = 3 + self._pos * 20
        p.setBrush(QColor(c.on_primary if self.isChecked() else c.surface))
        p.setPen(QColor(0, 0, 0, 30))
        p.drawEllipse(QRectF(x, 3, 20, 20))
        p.end()


class SwitchRow(QWidget):
    toggled = Signal(bool)

    def __init__(self, title: str, subtitle: str, checked: bool):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        col = QVBoxLayout()
        col.setSpacing(0)
        col.addWidget(label(title))
        if subtitle:
            col.addWidget(caption(subtitle))
        lay.addLayout(col, 1)
        self.switch = Toggle(checked)
        self.switch.toggled.connect(self.toggled)
        lay.addWidget(self.switch)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            e.accept()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.switch.toggle()


# ---------------------------------------------------------------- переключатель режимов в шапке

class Segmented(QFrame):
    changed = Signal(str)

    def __init__(self, options: list[tuple[str, str]], current: str):
        super().__init__()
        self.setObjectName("segmented")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.buttons: dict[str, QPushButton] = {}
        for key, text in options:
            b = QPushButton(text)
            b.setProperty("kind", "segment")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setChecked(key == current)
            b.clicked.connect(lambda _=False, k=key: self.changed.emit(k))
            self.group.addButton(b)
            self.buttons[key] = b
            lay.addWidget(b, 1)

    def select(self, key: str) -> None:
        if key in self.buttons:
            self.buttons[key].setChecked(True)


# ---------------------------------------------------------------- метка состояния

class StatusChip(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("chip")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 12, 4)
        lay.setSpacing(8)
        self.dot = QLabel()
        self.dot.setFixedSize(8, 8)
        self.text = QLabel()
        self.text.setStyleSheet(f"color: {theme.CREAM}; background: transparent; font-weight: 600; font-size: 9pt;")
        lay.addWidget(self.dot)
        lay.addWidget(self.text)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    def set(self, active: bool, text: str) -> None:
        color = "#9BE7C4" if active else "rgba(243,227,204,0.55)"
        self.dot.setStyleSheet(f"background: {color}; border-radius: 4px;")
        self.text.setText(text)


# ---------------------------------------------------------------- шапка с градиентом

class Hero(QWidget):
    """Тёмная шапка с градиентом, скруглённым низом и полупрозрачным облачком."""

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        path = QPainterPath()
        rad = 26.0
        path.moveTo(r.left(), r.top())
        path.lineTo(r.right(), r.top())
        path.lineTo(r.right(), r.bottom() - rad)
        path.quadTo(r.right(), r.bottom(), r.right() - rad, r.bottom())
        path.lineTo(r.left() + rad, r.bottom())
        path.quadTo(r.left(), r.bottom(), r.left(), r.bottom() - rad)
        path.closeSubpath()
        g = QLinearGradient(r.topLeft(), r.bottomRight())
        g.setColorAt(0, QColor(theme.INK))
        g.setColorAt(1, QColor(theme.HERO_END))
        p.fillPath(path, g)
        p.setClipPath(path)
        w, h = r.width(), r.height()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 14))
        p.drawEllipse(QRectF(w * 0.80, -h * 0.25, w * 0.42, w * 0.42))
        p.setBrush(QColor(255, 255, 255, 9))
        p.drawEllipse(QRectF(w * 0.88, h * 0.55, w * 0.30, w * 0.30))
        # облачко с репликой
        bw = min(170.0, w * 0.22)
        bh = bw * 0.62
        left, top = w - bw - 30, 22.0
        pen_color = QColor(255, 255, 255, 46)
        from PySide6.QtGui import QPen
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(pen_color, 2))
        p.drawEllipse(QRectF(left, top, bw, bh))
        tail = QPainterPath()
        tail.moveTo(left + bw * 0.28, top + bh * 0.92)
        tail.lineTo(left + bw * 0.18, top + bh * 1.22)
        tail.lineTo(left + bw * 0.42, top + bh * 0.98)
        p.drawPath(tail)
        p.setPen(QPen(QColor(255, 255, 255, 40), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        cx = left + bw / 2
        for dy, k in ((0.38, 0.24), (0.54, 0.30), (0.70, 0.16)):
            p.drawLine(QPoint(int(cx - bw * k), int(top + bh * dy)), QPoint(int(cx + bw * k), int(top + bh * dy)))
        p.end()


def round_pixmap(path: str, size: int) -> QPixmap:
    """Картинка в круге (логотип в шапке)."""
    src = QPixmap(path)
    out = QPixmap(size * 2, size * 2)
    out.fill(Qt.GlobalColor.transparent)
    if src.isNull():
        return out
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    clip = QPainterPath()
    clip.addEllipse(QRectF(0, 0, size * 2, size * 2))
    p.setClipPath(clip)
    p.drawPixmap(QRect(0, 0, size * 2, size * 2), src)
    p.setClipping(False)
    from PySide6.QtGui import QPen
    p.setPen(QPen(QColor(theme.CREAM), 4))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QRectF(2, 2, size * 2 - 4, size * 2 - 4))
    p.end()
    out.setDevicePixelRatio(2.0)
    return out
