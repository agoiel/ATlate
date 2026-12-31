"""Фоновые задачи, мосты сигналов, журнал разработчика и сетка плиток для главного окна."""

from __future__ import annotations

import time
import traceback

from PIL import Image
from PySide6.QtCore import QObject, QRunnable, QTimer, Signal
from PySide6.QtWidgets import QGridLayout, QWidget

from ..config import DATA_ROOT
from ..i18n import tr
from ..pipeline import Pipeline
from .widgets import Tile, relayout

# Описание переводчиков для списка (как в Android-версии)
TRANSLATOR_INFO = [
    ("google_free", "Google", tr("Без ключа · среднее качество"), tr("Бесплатно, без ключа")),
    ("yandex", tr("Яндекс"), tr("Без ключа · хорошо знает русский"), tr("Бесплатно, без ключа")),
    ("duckduckgo", "DuckDuckGo", tr("Без ключа · переводит через Bing"), tr("Бесплатно, без ключа")),
    ("lingva", "Lingva", tr("Без ключа · Google через посредника, выручает при VPN"), tr("Бесплатно, без ключа")),
    ("deepl", "DeepL", tr("Ключ · 500 тыс. символов в месяц бесплатно"), tr("С ключом")),
    ("microsoft", "Microsoft", tr("Ключ · 2 млн символов в месяц бесплатно"), tr("С ключом")),
    ("papago", "Papago", tr("Ключ Naver Cloud · лучший для корейского"), tr("С ключом")),
    ("gemini", "Gemini", tr("ИИ · есть бесплатный лимит"), tr("ИИ — понимают контекст")),
    ("claude", "Claude", tr("ИИ · естественный живой перевод"), tr("ИИ — понимают контекст")),
    ("openai", tr("OpenAI-совместимый"), tr("ИИ · OpenAI, OpenRouter, DeepSeek, Ollama, LM Studio"), tr("ИИ — понимают контекст")),
]


class _Signals(QObject):
    done = Signal(object, float, object)    # PageResult, k, токен задачи
    failed = Signal(str)


class _Job(QRunnable):
    """Распознать и перевести снимок в фоне.

    Сигналы у всех задач общие (объект живёт в главном окне), а сама задача удаляется, как только
    отработала. Раньше у каждой задачи были свои сигналы, удалять её было нельзя — и Qt держал
    в памяти все задачи вместе с их снимками: память росла с каждым переводом.
    """

    def __init__(self, signals: _Signals, pipeline: Pipeline, image: Image.Image, k: float, token,
                 live: bool = False, force: bool = False):
        super().__init__()
        self.pipeline, self.image, self.k, self.token = pipeline, image, k, token
        self.live, self.force = live, force
        self.signals = signals

    def run(self):
        try:
            res = self.pipeline.process(self.image, live=self.live, force=self.force)
            self.signals.done.emit(res, self.k, self.token)
        except Exception:  # noqa: BLE001
            self.signals.failed.emit(traceback.format_exc())


class _CompareSignals(QObject):
    done = Signal(str)


class _CompareJob(QRunnable):
    """Распознать зону по очереди и параллельно — для режима разработчика."""

    def __init__(self, signals: _CompareSignals, pipeline: Pipeline, image: Image.Image):
        super().__init__()
        self.pipeline, self.image = pipeline, image
        self.signals = signals      # общие, как у _Job

    def run(self):
        try:
            text = self.pipeline.compare(self.image)
        except Exception:  # noqa: BLE001
            text = tr("Ошибка сравнения:\n") + traceback.format_exc()
        self.signals.done.emit(text)


DEV_LOG = DATA_ROOT / "dev_log.txt"


def dev_log(text: str) -> None:
    """Дописать запись в журнал режима разработчика (хранятся последние ~60 КБ)."""
    try:
        old = DEV_LOG.read_text(encoding="utf-8") if DEV_LOG.exists() else ""
        stamp = time.strftime("%d.%m %H:%M:%S")
        all_ = f"{old}── {stamp}\n{text}\n\n"
        if len(all_) > 60_000:
            all_ = "── " + all_[-60_000:].split("── ", 1)[-1]
        DEV_LOG.write_text(all_, encoding="utf-8")
    except OSError:
        pass


class _HotkeyBridge(QObject):
    fired = Signal(str)


class _InstallBridge(QObject):
    finished = Signal(object, object)


class _TileGrid(QWidget):
    """Плитки быстрых действий: 4 в ряд, а в узком окне — по 2."""

    def __init__(self, tiles: list[Tile]):
        super().__init__()
        self.tiles = tiles
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(10)
        self._cols = 0
        self._place(4)

    def _place(self, cols: int) -> None:
        if cols == self._cols:
            return
        self._cols = cols
        for t in self.tiles:
            self.grid.removeWidget(t)
        for i, t in enumerate(self.tiles):
            self.grid.addWidget(t, i // cols, i % cols)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        cols = 2 if e.size().width() < 560 else 4
        if cols != self._cols:
            QTimer.singleShot(0, lambda: (self._place(cols), relayout(self)))
