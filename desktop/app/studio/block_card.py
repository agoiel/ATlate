"""Карточка редактирования одного текстового блока в боковой панели Студии."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QVBoxLayout, QWidget

from ..i18n import tr
from ..ui.widgets import ElideLabel, Select, Stepper, SwitchRow, Toggle, caption, pill
from .project import Block

KIND_NAMES = {"bubble": tr("Облако"), "box": tr("Плашка"), "free": tr("Надпись")}


def _text_edit(text: str, lines: int, placeholder: str) -> QPlainTextEdit:
    ed = QPlainTextEdit(text)
    ed.setPlaceholderText(placeholder)
    fm = ed.fontMetrics()
    ed.setFixedHeight(int(fm.lineSpacing() * lines + 22))
    ed.setTabChangesFocus(True)
    return ed


class BlockCard(QFrame):
    changed = Signal(str, bool)       # id, нужно ли перерисовать страницу
    clicked = Signal(str)
    retranslate = Signal(str)
    delete = Signal(str)
    tilt_changed = Signal(str, float)  # id, новый наклон (что с ним делать, решает окно: ему видна картинка)

    def __init__(self, block: Block, number: int):
        super().__init__()
        self.block = block
        self.setObjectName("blockCard")
        self.setProperty("selected", "false")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(8)
        num = QLabel(str(number))
        num.setObjectName("blockNumber")
        num.setFixedSize(24, 24)
        num.setAlignment(Qt.AlignmentFlag.AlignCenter)
        head.addWidget(num)
        kind = ElideLabel(KIND_NAMES.get(block.kind, block.kind) + (tr(" · добавлен вручную") if block.manual else ""),
                          "fieldLabel")
        head.addWidget(kind, 1)
        self.enabled = Toggle(block.enabled)
        self.enabled.setToolTip(tr("Стирать оригинал и вписывать перевод"))
        self.enabled.toggled.connect(self._on_enabled)
        head.addWidget(self.enabled)
        lay.addLayout(head)

        self.source = _text_edit(block.source, 2, tr("Оригинал (можно поправить и перевести заново)"))
        self.source.setObjectName("sourceEdit")
        self.source.textChanged.connect(self._on_source)
        lay.addWidget(self.source)
        self.translation = _text_edit(block.translation, 3, tr("Перевод"))
        self.translation.textChanged.connect(self._on_translation)
        lay.addWidget(self.translation)

        # подробности — только у выбранного блока. Строятся при первом выборе: это четыре списка
        # и кнопки, а пересоздавать их у каждой карточки при любой правке страницы было дорого
        self.more = QWidget()
        self.more.setVisible(False)
        self._more_built = False
        lay.addWidget(self.more)
        self.overflow = caption(tr("Перевод не помещается — уменьшите текст или растяните рамку блока."))
        self.overflow.setStyleSheet("color: #C0392B;")
        self.overflow.setVisible(False)
        lay.addWidget(self.overflow)

    @staticmethod
    def _select(items, current) -> Select:
        s = Select()
        for key, title in items:
            s.addItem(title, key)
        s.setCurrentIndex(max(0, s.findData(current)))
        return s

    def _build_more(self) -> None:
        block = self.block
        ml = QVBoxLayout(self.more)
        ml.setContentsMargins(0, 4, 0, 0)
        ml.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.clean = self._select([("auto", tr("Стирать: авто")), ("fill", tr("Залить цветом фона")),
                                   ("inpaint", tr("Дорисовать фон")), ("none", tr("Не стирать"))], block.clean)
        self.clean.currentIndexChanged.connect(lambda _i: self._set("clean", self.clean.currentData()))
        row.addWidget(self.clean, 1)
        sizes = [(0, tr("Размер: авто"))] + [(s, f"{s} px") for s in range(10, 74, 2)]
        self.size = self._select(sizes, block.size)
        self.size.currentIndexChanged.connect(lambda _i: self._set("size", int(self.size.currentData())))
        row.addWidget(self.size, 1)
        ml.addLayout(row)
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.color = self._select([("", tr("Цвет: авто")), ("#141414", tr("Чёрный")), ("#FAFAFA", tr("Белый")),
                                   ("#C0392B", tr("Красный"))], block.color)
        self.color.currentIndexChanged.connect(lambda _i: self._set("color", self.color.currentData()))
        row2.addWidget(self.color, 1)
        self.outline = self._select([("auto", tr("Обводка: авто")), ("on", tr("С обводкой")), ("off", tr("Без обводки"))],
                                    block.outline)
        self.outline.currentIndexChanged.connect(lambda _i: self._set("outline", self.outline.currentData()))
        row2.addWidget(self.outline, 1)
        ml.addLayout(row2)
        self.in_box = SwitchRow(tr("Вписывать в рамку блока"), tr("Иначе — во всё облако целиком"),
                                block.area is not None)
        self.in_box.toggled.connect(self._on_in_box)
        ml.addWidget(self.in_box)
        self.tilt = Stepper(tr("Наклон текста"), tr("Плюс — правый край выше"), float(block.angle),
                            1, -90, 90, lambda v: tr("ровно") if abs(v) < 0.5 else f"{v:+.0f}°")
        self.tilt.changed.connect(lambda v: self.tilt_changed.emit(self.block.id, float(v)))
        ml.addWidget(self.tilt)
        btns = QHBoxLayout()
        btns.setSpacing(8)
        again = pill(tr("Перевести заново"), "tonal", "refresh")
        again.clicked.connect(lambda: self.retranslate.emit(self.block.id))
        btns.addWidget(again)
        btns.addStretch(1)
        rm = pill(tr("Удалить"), "outline", "trash")
        rm.clicked.connect(lambda: self.delete.emit(self.block.id))
        btns.addWidget(rm)
        ml.addLayout(btns)
        self._more_built = True

    def set_selected(self, on: bool) -> None:
        self.setProperty("selected", "true" if on else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        if on and not self._more_built:
            self._build_more()
        self.more.setVisible(on)

    def set_overflow(self, on: bool) -> None:
        self.overflow.setVisible(on)

    def set_translation(self, text: str) -> None:
        self.translation.blockSignals(True)
        self.translation.setPlainText(text)
        self.translation.blockSignals(False)

    def mousePressEvent(self, e):
        self.clicked.emit(self.block.id)
        super().mousePressEvent(e)

    def _set(self, key: str, value) -> None:
        setattr(self.block, key, value)
        self.changed.emit(self.block.id, True)

    def _on_enabled(self, on: bool) -> None:
        self._set("enabled", on)

    def _on_in_box(self, on: bool) -> None:
        self.block.area = self.block.box if on else None
        self.changed.emit(self.block.id, True)

    def _on_source(self) -> None:
        self.block.source = self.source.toPlainText().strip()
        self.changed.emit(self.block.id, False)

    def _on_translation(self) -> None:
        self.block.translation = self.translation.toPlainText().strip()
        self.changed.emit(self.block.id, True)
