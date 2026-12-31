"""Обработчики действий Студии: миниатюры, задачи блоков, перевод главы, выгрузка и оформление."""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

import numpy as np
from PIL import Image
from PySide6.QtCore import QUrl
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QFileDialog, QMessageBox

from .. import languages, sysload
from ..bubbles import _ring_stats
from ..i18n import tr
from ..models import Box
from ..ui import theme
from ..ui.widgets import set_pill
from . import engine, fonts
from .jobs import _ChapterJob, _ExportJob, _TaskJob, _ThumbJob
from .project import Block


class StudioActionsMixin:
    """Миксин с фоновой обработкой, экспортом и управлением стилем для StudioWindow."""

    # ---------------------------------------------------------------- миниатюры
    def _start_thumbs(self) -> None:
        if self._thumb_job is not None:
            self._thumb_job.stopped = True
        self._thumbs.clear()
        job = _ThumbJob(self.project)
        job.signals.thumb.connect(lambda i, img, j=job: self._on_thumb(j, i, img))
        job.setAutoDelete(False)
        self._thumb_job = job
        self.thumb_pool.start(job)

    def _on_thumb(self, job: _ThumbJob, i: int, img: QImage) -> None:
        if job is not self._thumb_job or job.stopped:
            return
        self._thumbs[i] = QPixmap.fromImage(img)
        self._update_thumb(i)

    def _update_thumb(self, i: int) -> None:
        """Значок состояния поверх готовой миниатюры (картинку заново не читаем)."""
        if self.project is None or i >= self.pages.count() or i not in self._thumbs:
            return
        page = self.project.pages[i]
        pm = QPixmap(self._thumbs[i])
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = {"done": "#3E9B5B", "error": "#C0392B"}.get(page.status)
        if i in self._busy_pages:
            color = theme.SAND
        if color:
            p.setPen(QPen(QColor("white"), 3))
            p.setBrush(QColor(color))
            p.drawEllipse(pm.width() - 30, 8, 22, 22)
        p.end()
        self.pages.item(i).setIcon(QIcon(pm))

    # ---------------------------------------------------------------- фоновые задачи блоков
    def _run_task(self, fn, on_done, label: str, block_id: str = "") -> None:
        self._task_seq += 1
        self._tasks[self._task_seq] = (on_done, label, block_id)
        self.task_pool.start(_TaskJob(self.task_signals, self._task_seq, fn))

    def _on_task_done(self, token: int, result) -> None:
        on_done, _label, _bid = self._tasks.pop(token, (None, "", ""))
        if on_done is not None:
            on_done(result)

    def _on_task_failed(self, token: int, tb: str) -> None:
        _on_done, label, bid = self._tasks.pop(token, (None, "", ""))
        self.last_error = tb
        self._busy_blocks.discard(bid)      # остальные блоки ещё в работе
        self._status(tr("{0}: ошибка — ", label) + tb.strip().splitlines()[-1])

    def _add_block(self, box: Box) -> None:
        """Новый блок рамкой. Блок появляется сразу, текст в нём распознаётся и переводится в фоне."""
        page = self._page()
        if page is None or self._original is None:
            return
        original = self._original
        uniform, color = _ring_stats(original, box, pad=6)
        kind = ("bubble" if sum(color) / 3 >= 170 else "box") if uniform >= 0.8 else "free"
        b = Block.new(box, lines=[box], kind=kind, bg=color, manual=True)
        page.blocks.append(b)
        if page.status == "new":
            page.status = "done"
        self._fill_cards()
        self.view.select(b.id)
        self._changed(True)
        self._status(tr("Распознаю текст в рамке…"))
        self._busy_blocks.add(b.id)
        lang = self.cfg["source_lang"]
        crop = np.ascontiguousarray(original[int(box.y):int(box.y2), int(box.x):int(box.x2)])
        pipeline = self.pipeline

        def work():
            # всё считается на копии блока: пока идёт работа, человек может править настоящий
            tmp = dataclasses.replace(b, lines=[box])
            err = ""
            lines = pipeline.recognize(Image.fromarray(crop), lang, "fast", False)[0]
            if lines:
                from ..bubbles import _join_lines
                joiner = languages.src(lang)["joiner"]
                tmp.source = _join_lines(lines, joiner)
                for ln in lines:
                    ln.box = Box(ln.box.x + box.x, ln.box.y + box.y, ln.box.w, ln.box.h)
                tmp.lines = [ln.box for ln in lines]
                tmp.lang = languages.detect(tmp.source, lang)
                engine.find_angle(original, tmp, lines, joiner, lang)
                err = engine.translate(pipeline, [tmp])
            return tmp, err

        def done(result) -> None:
            tmp, err = result
            self._busy_blocks.discard(b.id)
            if b not in page.blocks:
                self._status(tr("Блок удалён."))   # блок успели удалить, пока шло распознавание
                return
            if not b.source:                 # человек ничего не вписал сам — берём распознанное
                for f in ("source", "lines", "lang", "angle", "src_angle", "line_h", "kind", "bg"):
                    setattr(b, f, getattr(tmp, f))
            if not b.translation:
                b.translation = tmp.translation
            if page is self._page():
                self._fill_cards()
                self.view.select(b.id)
            self._changed(True)
            self._status(err or (tr("Блок добавлен.") if b.source else
                                 tr("Текст в рамке не распознался — впишите оригинал или перевод вручную.")))

        self._run_task(work, done, tr("Новый блок"), b.id)

    def _delete_block(self, bid: str) -> None:
        page = self._page()
        if page is None:
            return
        page.blocks = [b for b in page.blocks if b.id != bid]
        self._fill_cards()
        self._changed(True)

    def _retranslate_block(self, bid: str) -> None:
        page = self._page()
        if page is None:
            return
        b = next((x for x in page.blocks if x.id == bid), None)
        if b is None or not b.source or bid in self._busy_blocks:
            return
        self._busy_blocks.add(bid)
        self._status(tr("Перевожу блок…"))
        tmp = dataclasses.replace(b)
        pipeline = self.pipeline

        def done(err: str) -> None:
            self._busy_blocks.discard(bid)
            if tmp.translation:
                b.translation = tmp.translation
                if page is self._page() and bid in self.cards:
                    self.cards[bid].set_translation(b.translation)
                self._changed(True)
            self._status(err or tr("Блок переведён заново."))

        # запрос к переводчику — в фоне: окно не замирает, пока ждём ответ
        self._run_task(lambda: engine.translate(pipeline, [tmp], force=True), done, tr("Перевод блока"), bid)

    # ---------------------------------------------------------------- обработка
    def run_chapter(self) -> None:
        if self.project is None:
            self.open_folder()
            return
        todo = [i for i, p in enumerate(self.project.pages) if p.status != "done"]
        retranslate = False
        if not todo:
            ans = QMessageBox.question(self, tr("Студия"), tr("Все страницы уже переведены. Перевести главу заново?\n"
                                                              "Ручные правки текста перевода будут заменены."))
            if ans != QMessageBox.StandardButton.Yes:
                return
            todo = list(range(len(self.project.pages)))
            retranslate = True
        self._start(todo, retranslate)

    def run_page(self) -> None:
        page = self._page()
        if page is None:
            return
        if page.status != "new" and page.blocks:
            ans = QMessageBox.question(self, tr("Студия"), tr("Найти текст на странице заново?\n"
                                                              "Блоки и правки этой страницы будут заменены."))
            if ans != QMessageBox.StandardButton.Yes:
                return
        page.status = "new"
        page.blocks = []
        page.partial = False
        self._start([self.index], False)

    def _start(self, indices: list[int], retranslate: bool) -> None:
        if self.job is not None or self.project is None:
            return
        self.pipeline.reload()
        self._busy_pages = set(indices)
        for i in indices:
            self._update_thumb(i)
        job = _ChapterJob(self.pipeline, self.project, indices, retranslate)
        job.signals.progress.connect(self._on_progress)
        job.signals.page_done.connect(self._on_page_done)
        job.signals.finished.connect(self._on_finished)
        job.setAutoDelete(False)
        self.job = job
        self._set_running(True)
        if self.index in self._busy_pages:
            self._fill_cards()
        self.pool.start(job)

    def stop(self) -> None:
        if isinstance(self.job, _ChapterJob):
            self.job.control.cancel()
            self.pause_btn.setEnabled(False)
            self.stop_btn.setEnabled(False)
            self._status(tr("Останавливаю… Текущий шаг распознавания закончится через пару секунд."))

    def toggle_pause(self) -> None:
        job = self.job
        if not isinstance(job, _ChapterJob) or job.cancelled:
            return
        if job.control.paused:
            job.control.resume()
            self._show_pause(False)
            self._status(self._progress_text or tr("Продолжаю перевод…"))
        else:
            job.control.pause()
            self._show_pause(True)
            self._status(tr("Пауза. Перевод стоит и не нагружает компьютер — нажмите «Продолжить», когда будет удобно."))

    def _show_pause(self, paused: bool) -> None:
        if paused:
            set_pill(self.pause_btn, tr("Продолжить"), "tonal", "play")
        else:
            set_pill(self.pause_btn, tr("Пауза"), "outline", "pause")

    def _set_running(self, on: bool) -> None:
        self.progress.setVisible(on)
        self.stop_btn.setVisible(on)
        self.stop_btn.setEnabled(True)
        self.pause_btn.setVisible(on)
        self.pause_btn.setEnabled(True)
        self._show_pause(False)
        self.run_btn.setEnabled(not on)
        self.page_btn.setEnabled(not on)
        self.export_btn.setEnabled(not on)
        if on:
            self.open_out.setVisible(False)

    def _on_progress(self, done: int, total: int, current: str) -> None:
        self.progress.setMaximum(max(1, total))
        self.progress.setValue(done)
        if current:
            self._progress_text = tr("Страница {0} из {1}: {2}", done + 1, total, current)
            job = self.job
            if isinstance(job, _ChapterJob) and (job.control.paused or job.cancelled):
                return      # не затирать «Пауза» / «Останавливаю»
            self._status(self._progress_text)

    def _on_page_done(self, i: int) -> None:
        self._busy_pages.discard(i)
        self._update_thumb(i)
        if i == self.index:
            self._fill_cards()
            self._render_now()

    def _on_finished(self, msg: str) -> None:
        self.job = None
        for i in list(self._busy_pages):
            self._busy_pages.discard(i)
            self._update_thumb(i)
        self._set_running(False)
        self._status(msg)
        self._fill_cards()
        self._render_now()

    # ---------------------------------------------------------------- выгрузка
    def export(self) -> None:
        if self.project is None or self.job is not None:
            return
        if not any(p.status == "done" for p in self.project.pages):
            QMessageBox.information(self, tr("Студия"), tr("Сначала переведите главу или хотя бы одну страницу."))
            return
        self._save()
        job = _ExportJob(self.project, self.cfg.get("studio_load", sysload.DEFAULT_LOAD), self.cfg["target_lang"])
        job.signals.progress.connect(self._on_progress)
        job.signals.finished.connect(self._on_exported)
        job.setAutoDelete(False)
        self.job = job
        self._set_running(True)
        self.stop_btn.setVisible(False)
        self.pause_btn.setVisible(False)
        self.pool.start(job)

    def _on_exported(self, msg: str) -> None:
        self.job = None
        self._set_running(False)
        self._status(tr("{0} Папка: {1}", msg, self.project.out_dir))
        self.open_out.setVisible(True)

    def _open_out_dir(self) -> None:
        if self.project is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.project.out_dir)))

    # ---------------------------------------------------------------- оформление
    def _fill_fonts(self, current: str = "") -> None:
        self.font_select.blockSignals(True)
        self.font_select.clear()
        self.font_select.addItem(tr("По умолчанию ({0})", fonts.name_of(fonts.default_font())), "")
        for name, path in fonts.list_fonts():
            self.font_select.addItem(name, path)
        self.font_select.setCurrentIndex(max(0, self.font_select.findData(current)))
        self.font_select.blockSignals(False)

    def _add_font(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, tr("Файлы шрифтов"), "", tr("Шрифты (*.ttf *.otf *.ttc)"))
        if not paths:
            return
        fonts.FONT_DIR.mkdir(parents=True, exist_ok=True)
        last = ""
        for p in paths:
            target = fonts.FONT_DIR / Path(p).name
            try:
                shutil.copy2(p, target)
                last = str(target)
            except OSError as e:
                self._status(tr("Не удалось скопировать шрифт: {0}", e))
        fonts.refresh()
        self._fill_fonts(last)
        if last:
            self._on_font()

    def _apply_style_to_controls(self) -> None:
        st = self.project.style
        self._fill_fonts(st.font)
        for w, v in ((self.min_size, st.min_size), (self.max_size, st.max_size), (self.spacing, st.line_spacing)):
            w.value = v
            w._render()
        self.caps.switch.setChecked(st.caps)
        self.bold.switch.setChecked(st.bold)
        self.tilt.switch.setChecked(st.tilt)
        self.fmt.setCurrentIndex(max(0, self.fmt.findData(st.fmt)))

    def _on_font(self, _i: int = 0) -> None:
        if self.project is None:
            return
        self.project.style.font = self.font_select.currentData() or ""
        self._changed(True)

    def _on_style(self) -> None:
        if self.project is None:
            return
        st = self.project.style
        st.min_size = int(self.min_size.value)
        st.max_size = max(st.min_size, int(self.max_size.value))
        st.line_spacing = float(self.spacing.value)
        st.caps = self.caps.switch.isChecked()
        st.bold = self.bold.switch.isChecked()
        st.tilt = self.tilt.switch.isChecked()
        st.fmt = self.fmt.currentData() or "png"
        self._changed(True)

    def _set_load(self, level: str) -> None:
        # переводчик и распознавание не трогаем: идущий перевод сам подхватит новую нагрузку
        self.cfg["studio_load"] = level
        self.cfg.save()

    def _set_cfg(self, key: str, value) -> None:
        self.cfg[key] = value
        self.cfg.save()
        self.pipeline.reload()
        self.settings_changed.emit()
