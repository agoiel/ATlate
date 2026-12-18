"""Диалоги главного окна: результат перевода картинки и справка."""

from __future__ import annotations

import html

from PIL import Image
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel, QScrollArea,
                               QTextBrowser, QVBoxLayout, QWidget)

from .. import feedback
from ..i18n import tr
from ..models import PageResult
from . import theme
from .overlay import paint_plates
from .widgets import caption, label, pill


class ResultDialog(QDialog):
    """«Перевести картинку»: сама картинка с плашками перевода и список реплик."""

    def __init__(self, parent, result: PageResult, image: Image.Image | None, cfg):
        super().__init__(parent)
        self.setWindowTitle(tr("Результат"))
        self.resize(760, 820)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        lay.addWidget(label(tr("Результат"), "cardTitle"))
        n = sum(1 for b in result.bubbles if b.translation)
        lay.addWidget(caption(tr("Строк: {0} · облаков: {1}", result.line_count, n)
                              + (tr(" · из кэша {0}", result.cache_hits) if result.cache_hits else "")))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        inner = QWidget()
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 0, 0)
        il.setSpacing(10)
        if image is not None and n:
            pic = QLabel()
            pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pm = _render_translated(image, result, cfg)
            pic.setPixmap(pm.scaledToWidth(min(700, pm.width()), Qt.TransformationMode.SmoothTransformation))
            il.addWidget(pic)
        text = QTextBrowser()
        text.setOpenLinks(False)
        parts = []
        if result.error:
            parts.append(f"<p style='color:{theme.BOW}'>{html.escape(result.error)}</p>")
        for i, b in enumerate(result.bubbles, 1):
            shown = html.escape(b.translation) if b.translation else \
                f"<i>— {html.escape(tr(b.skip_reason or 'нет перевода'))} —</i>"
            tag = f"{b.lang.upper()} · " if b.lang else ""
            parts.append(f"<p><b style='color:{theme.palette().primary}'>{i}.</b> "
                         f"<span style='font-size:11pt'>{shown}</span><br>"
                         f"<span style='color:{theme.palette().text2}'>{tag}{html.escape(b.text)}</span></p>")
        text.setHtml("".join(parts) or tr("<i>Текст не найден.</i>"))
        text.setMinimumHeight(260)
        il.addWidget(text)
        scroll.setWidget(inner)
        lay.addWidget(scroll, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        if result.translations():
            copy = pill(tr("Копировать перевод"), "outline", "copy")

            def do_copy() -> None:
                QApplication.clipboard().setText(result.copy_text())
                copy.setText(tr("Скопировано"))
            copy.clicked.connect(do_copy)
            row.addWidget(copy)
        ok = pill(tr("Готово"), "primary")
        ok.clicked.connect(self.accept)
        row.addWidget(ok)
        lay.addLayout(row)


def _render_translated(image: Image.Image, result: PageResult, cfg) -> QPixmap:
    rgb = image.convert("RGB")
    data = rgb.tobytes()
    qimg = QImage(data, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888).copy()
    p = QPainter(qimg)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    paint_plates(p, result.bubbles, 1.0, QRect(0, 0, rgb.width, rgb.height), cfg)
    p.end()
    return QPixmap.fromImage(qimg)


class HelpDialog(QDialog):
    def __init__(self, parent, hk: dict):
        super().__init__(parent)
        self.setWindowTitle(tr("Как пользоваться"))
        self.resize(560, 560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)
        lay.addWidget(label(tr("Как пользоваться"), "cardTitle"))
        steps = [
            tr("Откройте главу в браузере или читалке. Нажмите «Выделить область» ({0}) и обведите "
               "мышкой место, где идёт текст. Область запомнится.", hk.get('select', '')),
            tr("Режим «Скриншот»: нажмите «Перевести» ({0}) — перевод появится прямо поверх облаков. "
               "{1} — показать или скрыть перевод.", hk.get('translate', ''), hk.get('toggle', '')),
            tr("Режим Live: листайте главу, перевод появится сам, когда страница остановится. {0} — "
               "пауза.", hk.get('auto', '')),
            tr("Создайте тайтл для каждой манхвы: переводчик будет помнить имена и прошлые реплики даже после перезапуска."),
            tr("Скопировать перевод страницы — {0} или значок в компактной панели. В окне со списком отдельная "
               "реплика копируется щелчком.", hk.get('copy') or "—"),
            tr("Если текст не находится на тёмном или пёстром фоне — в «Тонкой настройке» выберите режим "
               "распознавания «Тщательный» или «Максимальный»."),
            tr("Незнакомое слово? Задержите на нём мышь: плашка спрячется, над словом оригинала появятся "
               "«Копировать» и «В словарик». Слова с переводом и вашими заметками — в «Словарике»."),
            tr("Для чата в онлайн-игре — вкладка «Голос»: скажите фразу ({0}), и перевод окажется в буфере "
               "обмена — вставьте его в чат (Ctrl+V). Игровые слова и ники добавьте в «Словарь для чата».",
               hk.get("voice") or "—"),
            tr("Нашли ошибку или есть идея — напишите: {0} (карточка «Обратная связь» внизу).", feedback.EMAIL),
        ]
        for i, s in enumerate(steps, 1):
            row = QHBoxLayout()
            num = QLabel(str(i))
            num.setFixedSize(26, 26)
            num.setAlignment(Qt.AlignmentFlag.AlignCenter)
            c = theme.palette()
            num.setStyleSheet(f"background: {c.primary}; color: {c.on_primary}; border-radius: 13px; font-weight: 700;")
            row.addWidget(num, 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(label(s), 1)
            lay.addLayout(row)
        lay.addStretch(1)
        ok = pill(tr("Понятно"), "primary")
        ok.clicked.connect(self.accept)
        lay.addWidget(ok, 0, Qt.AlignmentFlag.AlignRight)
