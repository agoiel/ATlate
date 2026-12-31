"""Фоновые задачи Студии: обработка главы, отрисовка, выгрузка, миниатюры и одиночные блоки."""

from __future__ import annotations

import traceback
from pathlib import Path

import numpy as np
from PIL import Image
from PySide6.QtCore import QObject, QRunnable, Signal
from PySide6.QtGui import QImage

from .. import sysload
from ..i18n import tr
from ..pipeline import Pipeline
from . import engine
from .project import Project


def to_qimage(arr: np.ndarray) -> QImage:
    arr = np.ascontiguousarray(arr[..., :3])
    h, w = arr.shape[:2]
    return QImage(arr.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()


class _Signals(QObject):
    progress = Signal(int, int, str)      # сделано, всего, что сейчас
    page_done = Signal(int)
    finished = Signal(str)
    rendered = Signal(int, int, object)   # страница, номер запроса, (Rendered, картинки для показа)
    failed = Signal(str)
    thumb = Signal(int, object)           # страница, QImage миниатюры


class _ChapterJob(QRunnable):
    """Обработать страницы по очереди: найти текст, перевести.

    Картинки здесь не рисуются (это делается только для открытой страницы и при выгрузке),
    программа работает с пониженным приоритетом, а пауза и остановка срабатывают
    в любой момент — между проходами распознавания, а не только между страницами.
    """

    def __init__(self, pipeline: Pipeline, project: Project, indices: list[int], retranslate: bool):
        super().__init__()
        self.pipeline, self.project, self.indices, self.retranslate = pipeline, project, indices, retranslate
        self.signals = _Signals()
        self.control = sysload.Control()
        self.priority = sysload.LowPriority()

    @property
    def cancelled(self) -> bool:
        return self.control.cancelled

    def _level(self) -> str:
        return self.pipeline.cfg.get("studio_load", sysload.DEFAULT_LOAD)

    def _checkpoint(self) -> None:
        # нагрузку можно поменять прямо во время перевода — приоритет подстраивается сразу
        self.priority.set(sysload.wants_low_priority(self._level()))
        self.control.checkpoint()

    def run(self):
        done = 0
        errors = 0
        try:
            for i in self.indices:
                page = self.project.pages[i]
                self.signals.progress.emit(done, len(self.indices), page.file)
                try:
                    self._checkpoint()
                    engine.prepare_page(self.pipeline, self.project, page, reset=self.retranslate,
                                        checkpoint=self._checkpoint)
                except sysload.Cancelled:
                    break
                except Exception as e:  # noqa: BLE001
                    page.status = "error"
                    page.error = str(e) or traceback.format_exc(limit=1)
                if page.status == "error":
                    errors += 1
                try:
                    self.project.save()
                except OSError:
                    pass
                done += 1
                self.signals.page_done.emit(i)
        finally:
            self.priority.release()
        self.signals.progress.emit(done, len(self.indices), "")
        msg = tr("Остановлено. Готово страниц: {0} из {1}.", done, len(self.indices)) if self.cancelled \
            else tr("Готово: страниц {0}.", done)
        if errors:
            msg += tr(" С ошибками: {0} — подробности на странице.", errors)
        self.signals.finished.emit(msg)


class _RenderJob(QRunnable):
    """Нарисовать открытую страницу. Клин берётся готовый, если блоки не двигали."""

    def __init__(self, signals: _Signals, project: Project, page_index: int, token: int,
                 original: np.ndarray | None, clean: np.ndarray | None, clean_key: tuple, lang: str = ""):
        super().__init__()
        self.project, self.index, self.token, self.original = project, page_index, token, original
        self.clean, self.clean_key, self.lang = clean, clean_key, lang
        # Сигналы общие (живут в окне), а задача удаляется, как только отработала. Со своими сигналами
        # её приходилось хранить, и Qt держал в памяти все задачи вместе со страницами, на которые они
        # ссылались: память росла с каждой правкой и каждой открытой страницей.
        self.signals = signals

    def run(self):
        try:
            r = engine.render(self.project, self.project.pages[self.index], self.original, self.clean, self.lang)
            # перевод в QImage тоже здесь, а не в окне: на длинной ленте это заметная работа
            images = {"clean": to_qimage(r.clean), "result": to_qimage(np.asarray(r.result))}
        except Exception:  # noqa: BLE001
            self.signals.failed.emit(traceback.format_exc())
            return
        self.signals.rendered.emit(self.index, self.token, (r, images, self.clean_key))


class _ExportJob(QRunnable):
    def __init__(self, project: Project, level: str, lang: str = ""):
        super().__init__()
        self.project, self.level, self.lang = project, level, lang
        self.signals = _Signals()

    def run(self):
        pages = self.project.pages
        failed = 0
        prio = sysload.LowPriority()
        prio.set(sysload.wants_low_priority(self.level))
        try:
            for i, page in enumerate(pages):
                self.signals.progress.emit(i, len(pages), page.file)
                try:
                    engine.export_page(self.project, page, lang=self.lang)
                except Exception:  # noqa: BLE001
                    failed += 1
        finally:
            prio.release()
        self.signals.progress.emit(len(pages), len(pages), "")
        msg = tr("Выгружено страниц: {0}.", len(pages) - failed)
        if failed:
            msg += tr(" Не удалось: {0}.", failed)
        self.signals.finished.emit(msg)


class _TaskSignals(QObject):
    done = Signal(int, object)            # номер задачи, результат
    failed = Signal(int, str)


class _TaskJob(QRunnable):
    """Короткая работа в фоне: распознать или перевести один блок.

    Раньше это делалось прямо в окне, и на время запроса к переводчику (у ИИ — секунды,
    при плохой связи — до 30 с) Студия переставала отвечать.
    """

    def __init__(self, signals: _TaskSignals, token: int, fn):
        super().__init__()
        self.signals, self.token, self.fn = signals, token, fn

    def run(self):
        try:
            result = self.fn()
        except Exception:  # noqa: BLE001
            self.signals.failed.emit(self.token, traceback.format_exc())
            return
        self.signals.done.emit(self.token, result)


THUMB_W, THUMB_H = 168, 232


def make_thumb(path: Path) -> QImage:
    """Миниатюра страницы; у длинной ленты — её верх."""
    with Image.open(path) as im:
        k = min(THUMB_W / im.width, THUMB_H / im.height)
        size = (max(1, int(im.width * k)), max(1, int(im.height * k)))
        # JPEG сразу читается уменьшенным — не нужно разжимать страницу целиком
        im.draft("RGB", size)
        small = im.convert("RGB").resize(size)
    return to_qimage(np.asarray(small)[:THUMB_H])


class _ThumbJob(QRunnable):
    """Миниатюры страниц в фоне: раньше они читались в окне и подвешивали его."""

    def __init__(self, project: Project):
        super().__init__()
        self.project = project
        self.signals = _Signals()
        self.stopped = False

    def run(self):
        for i, page in enumerate(list(self.project.pages)):
            if self.stopped:
                return
            try:
                img = make_thumb(self.project.image_path(page))
            except (OSError, ValueError):
                continue
            self.signals.thumb.emit(i, img)
