"""Окно Студии: перевод главы целиком — найти текст, перевести, стереть оригинал, вписать перевод.

Слева — страницы главы, в центре — страница (оригинал, без текста или с переводом),
справа — блоки текста страницы: оригинал, перевод и настройки каждого блока.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PySide6.QtCore import QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QIcon, QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QFileDialog, QFrame, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QMenu, QMessageBox, QProgressBar, QScrollArea, QSplitter,
                               QVBoxLayout, QWidget)

from .. import angle, languages, sysload
from ..i18n import tr
from ..pipeline import Pipeline
from ..ui import theme
from ..ui.widgets import (Card, ElideLabel, ScrollContent, Segmented, Select, Stepper, SwitchRow, caption,
                          label, pill)
from . import engine
from .actions_mixin import StudioActionsMixin
from .block_card import KIND_NAMES, BlockCard
from .canvas import BlockItem, PageView
from .jobs import _ChapterJob, _RenderJob, _Signals, _TaskSignals, _ThumbJob, make_thumb, to_qimage
from .project import ARCHIVE_EXT, IMAGE_EXT, Block, Page, Project

__all__ = ["KIND_NAMES", "BlockCard", "BlockItem", "PageView", "StudioWindow", "make_thumb", "to_qimage"]


class StudioWindow(StudioActionsMixin, QWidget):
    """Отдельное окно Студии. settings_changed — языки или переводчик поменяли здесь."""

    settings_changed = Signal()

    def __init__(self, cfg, parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.cfg = cfg
        self.pipeline = Pipeline(cfg)
        self.project: Project | None = None
        self.index = -1
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.job: _ChapterJob | None = None
        # короткие задачи (блок распознать, перевести заново) — в фоне, в своём пуле
        self.task_pool = QThreadPool(self)
        self.task_pool.setMaxThreadCount(2)
        self.task_signals = _TaskSignals(self)
        self.task_signals.done.connect(self._on_task_done)
        self.task_signals.failed.connect(self._on_task_failed)
        self._tasks: dict[int, tuple] = {}
        self._task_seq = 0
        self._busy_blocks: set[str] = set()
        # сигналы задач отрисовки — одни на всё окно (см. _RenderJob)
        self.render_signals = _Signals(self)
        self.render_signals.rendered.connect(self._on_rendered)
        self.render_signals.failed.connect(self._on_render_failed)
        # миниатюры читаются отдельно, по одной, чтобы не мешать переводу и отрисовке
        self.thumb_pool = QThreadPool(self)
        self.thumb_pool.setMaxThreadCount(1)
        self._thumb_job: _ThumbJob | None = None
        self._thumbs: dict[int, QPixmap] = {}
        self._render_token = 0
        self._render_running = False       # отрисовка идёт — новая подождёт её окончания
        self._render_again = False
        self._rendered = None
        self._images: dict[str, QImage] = {}
        self._clean_cache: tuple | None = None   # (страница, ключ клина, картинка без текста)
        self._original: np.ndarray | None = None
        self._busy_pages: set[int] = set()
        self.view_mode = "result"
        self.cards: dict[str, BlockCard] = {}
        self._progress_text = ""

        self.setObjectName("root")
        self.setWindowTitle(tr("ATlate — Студия перевода"))
        self.setWindowIcon(QIcon(str(theme.resource("icon.png"))))
        self.setAcceptDrops(True)
        self.resize(1320, 860)

        self.render_timer = QTimer(self)
        self.render_timer.setSingleShot(True)
        self.render_timer.timeout.connect(self._render_now)
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.timeout.connect(self._save)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_header())
        self.stack_empty = self._build_empty()
        self.body = self._build_body()
        root.addWidget(self.stack_empty, 1)
        root.addWidget(self.body, 1)
        self.body.setVisible(False)
        root.addWidget(self._build_footer())

        QShortcut(QKeySequence("Ctrl+S"), self, activated=self._save)
        app = QApplication.instance()
        if app is not None:
            # выход из программы, пока перевод на паузе, не должен зависнуть
            app.aboutToQuit.connect(self._shutdown)
        QShortcut(QKeySequence(Qt.Key.Key_PageDown), self, activated=lambda: self.go(self.index + 1))
        QShortcut(QKeySequence(Qt.Key.Key_PageUp), self, activated=lambda: self.go(self.index - 1))
        QShortcut(QKeySequence("Ctrl+0"), self, activated=self.view.fit_width)

    # ---------------------------------------------------------------- шапка
    def _build_header(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("studioBar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(10)
        icon = QLabel()
        icon.setPixmap(theme.pixmap("brush", theme.CREAM, 26))
        lay.addWidget(icon)
        col = QVBoxLayout()
        col.setSpacing(0)
        title = QLabel(tr("Студия перевода"))
        title.setObjectName("studioTitle")
        col.addWidget(title)
        self.chapter = ElideLabel(tr("Откройте главу: папку с картинками или архив"), "studioSub")
        col.addWidget(self.chapter)
        lay.addLayout(col, 1)

        open_btn = pill(tr("Открыть"), "heroOutline", "folder")
        menu = QMenu(open_btn)
        menu.addAction(tr("Папку с главой…"), self.open_folder)
        menu.addAction(tr("Архив .zip / .cbz…"), self.open_archive)
        menu.addAction(tr("Картинки…"), self.open_images)
        open_btn.setMenu(menu)
        lay.addWidget(open_btn)
        self.run_btn = pill(tr("Перевести главу"), "hero", "play",
                            tr("Найти текст на всех страницах, перевести, стереть оригинал и вписать перевод"))
        self.run_btn.clicked.connect(self.run_chapter)
        lay.addWidget(self.run_btn)
        self.export_btn = pill(tr("Выгрузить"), "heroOutline", "download", tr("Сохранить готовые страницы в папку"))
        self.export_btn.clicked.connect(self.export)
        lay.addWidget(self.export_btn)
        return bar

    def _build_empty(self) -> QWidget:
        w = QWidget()
        w.setObjectName("studioEmpty")
        outer = QVBoxLayout(w)
        outer.addStretch(1)
        card = QFrame()
        card.setObjectName("dropZone")
        card.setMaximumWidth(620)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(36, 32, 36, 32)
        cl.setSpacing(12)
        ic = QLabel()
        ic.setPixmap(theme.pixmap("brush", theme.palette().primary, 48))
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cl.addWidget(ic)
        t = QLabel(tr("Перетащите сюда папку с главой"))
        t.setObjectName("cardTitle")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cl.addWidget(t)
        s = caption(tr("Или архив .zip / .cbz, или несколько картинок. Студия найдёт текст на каждой странице, "
                       "переведёт его, сотрёт оригинал и впишет перевод. Всё можно поправить вручную, "
                       "а готовые страницы — выгрузить в папку."))
        s.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cl.addWidget(s)
        row = QHBoxLayout()
        row.addStretch(1)
        for text, kind, icon, fn in ((tr("Папка"), "primary", "folder", self.open_folder),
                                     (tr("Архив"), "tonal", "book", self.open_archive),
                                     (tr("Картинки"), "tonal", "image", self.open_images)):
            b = pill(text, kind, icon)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        cl.addLayout(row)
        h = QHBoxLayout()
        h.addStretch(1)
        h.addWidget(card, 4)
        h.addStretch(1)
        outer.addLayout(h)
        outer.addStretch(2)
        return w

    # ---------------------------------------------------------------- основная часть
    def _build_body(self) -> QWidget:
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setObjectName("studioSplit")
        split.setChildrenCollapsible(False)

        # страницы
        self.pages = QListWidget()
        self.pages.setObjectName("pageList")
        self.pages.setIconSize(QSize(84, 116))
        self.pages.setSpacing(4)
        self.pages.setUniformItemSizes(True)
        self.pages.currentRowChanged.connect(self.go)
        self.pages.setMinimumWidth(120)
        self.pages.setMaximumWidth(170)
        split.addWidget(self.pages)

        # страница
        center = QWidget()
        cl = QVBoxLayout(center)
        cl.setContentsMargins(12, 10, 12, 0)
        cl.setSpacing(8)
        tools = QHBoxLayout()
        tools.setSpacing(8)
        self.mode = Segmented([("original", tr("Оригинал")), ("clean", tr("Без текста")), ("result", tr("Перевод"))], "result")
        self.mode.setObjectName("segmentedPlain")
        self.mode.changed.connect(self._set_view_mode)
        tools.addWidget(self.mode)
        self.boxes_toggle = pill(tr("Рамки"), "tonal", "select", tr("Показать или скрыть рамки блоков"))
        self.boxes_toggle.setCheckable(True)
        self.boxes_toggle.setChecked(True)
        self.boxes_toggle.toggled.connect(lambda on: self.view.set_boxes_visible(on))
        tools.addWidget(self.boxes_toggle)
        add = pill(tr("Блок"), "tonal", "plus", tr("Обвести рамкой текст, который не нашёлся"))
        add.clicked.connect(lambda: self.view.start_add())
        tools.addWidget(add)
        tools.addStretch(1)
        self.page_btn = pill(tr("Перевести страницу"), "outline", "refresh",
                             tr("Найти текст на этой странице заново и перевести"))
        self.page_btn.clicked.connect(self.run_page)
        tools.addWidget(self.page_btn)
        cl.addLayout(tools)
        self.view = PageView()
        self.view.selected.connect(self._on_view_selected)
        self.view.geometry_changed.connect(lambda _bid: self._changed(True))
        self.view.add_requested.connect(self._add_block)
        self.view.delete_requested.connect(self._delete_block)
        cl.addWidget(self.view, 1)
        self.page_note = caption("")
        self.page_note.setVisible(False)
        cl.addWidget(self.page_note)
        split.addWidget(center)

        # блоки и оформление
        side = QScrollArea()
        side.setObjectName("studioSide")
        side.setWidgetResizable(True)
        side.setFrameShape(QFrame.Shape.NoFrame)
        side.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = ScrollContent()
        content.setObjectName("content")
        self.side_lay = QVBoxLayout(content)
        self.side_lay.setContentsMargins(4, 10, 14, 14)
        self.side_lay.setSpacing(10)
        self.side_lay.addWidget(self._build_languages())
        self.side_lay.addWidget(self._build_style())
        self.blocks_title = label(tr("БЛОКИ СТРАНИЦЫ"), "fieldLabel")
        self.side_lay.addWidget(self.blocks_title)
        self.blocks_box = QWidget()
        self.blocks_lay = QVBoxLayout(self.blocks_box)
        self.blocks_lay.setContentsMargins(0, 0, 0, 0)
        self.blocks_lay.setSpacing(8)
        self.side_lay.addWidget(self.blocks_box)
        self.side_lay.addStretch(1)
        side.setWidget(content)
        side.setMinimumWidth(340)
        self.side = side
        split.addWidget(side)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 0)
        split.setSizes([150, 760, 400])
        return split

    def _build_languages(self) -> Card:
        card = Card(tr("Перевод"), tr("Общие с главным окном настройки"), "lang", collapsible=True, collapsed=True)
        src = Select()
        for k, v in languages.SOURCE_LANGUAGES.items():
            src.addItem(v["name"], k)
        src.setCurrentIndex(max(0, src.findData(self.cfg["source_lang"])))
        src.currentIndexChanged.connect(lambda _i: self._set_cfg("source_lang", src.currentData()))
        tgt = Select()
        for k, v in languages.TARGET_LANGUAGES.items():
            tgt.addItem(v["name"], k)
        tgt.setCurrentIndex(max(0, tgt.findData(self.cfg["target_lang"])))
        tgt.currentIndexChanged.connect(lambda _i: self._set_cfg("target_lang", tgt.currentData()))
        from ..ui.main_window import TRANSLATOR_INFO
        tor_box = Select()
        for key, title, _sub, _grp in TRANSLATOR_INFO:
            tor_box.addItem(title, key)
        tor_box.setCurrentIndex(max(0, tor_box.findData(self.cfg["translator"])))
        tor_box.currentIndexChanged.connect(lambda _i: self._set_cfg("translator", tor_box.currentData()))
        load = Select()
        for k, v in sysload.LOAD_NAMES.items():
            load.addItem(v, k)
        load.setCurrentIndex(max(0, load.findData(self.cfg.get("studio_load", sysload.DEFAULT_LOAD))))
        load.setToolTip(tr("Сколько ресурсов компьютера отдавать переводу главы. Можно менять прямо во время перевода"))
        load.currentIndexChanged.connect(lambda _i: self._set_load(load.currentData()))
        for cap_text, w in ((tr("С языка"), src), (tr("На язык"), tgt), (tr("Переводчик"), tor_box), (tr("Нагрузка на ПК"), load)):
            card.add(label(cap_text.upper(), "fieldLabel"))
            card.add(w)
        card.add(caption(tr("Ключи переводчиков, глоссарий и тайтл — в главном окне.")))
        return card

    def _build_style(self) -> Card:
        card = Card(tr("Оформление"), tr("Шрифт и размер текста перевода"), "tune", collapsible=True, collapsed=True)
        self.font_select = Select()
        self._fill_fonts()
        self.font_select.currentIndexChanged.connect(self._on_font)
        card.add(label(tr("ШРИФТ"), "fieldLabel"))
        card.add(self.font_select)
        add = pill(tr("Добавить шрифт…"), "link", "plus", tr("Скопировать файл шрифта .ttf/.otf в папку fonts программы"))
        add.clicked.connect(self._add_font)
        card.add(add)
        self.min_size = Stepper(tr("Самый мелкий"), tr("Мельче не уменьшается"), 12, 1, 6, 40, lambda v: f"{int(v)} px")
        self.max_size = Stepper(tr("Самый крупный"), tr("Крупнее не бывает"), 36, 2, 12, 96, lambda v: f"{int(v)} px")
        self.spacing = Stepper(tr("Между строками"), "", 1.1, 0.05, 0.8, 1.8, lambda v: f"×{v:.2f}")
        for st in (self.min_size, self.max_size, self.spacing):
            st.changed.connect(lambda _v: self._on_style())
            card.add(st)
        self.caps = SwitchRow(tr("ЗАГЛАВНЫМИ БУКВАМИ"), tr("Как принято во многих переводах"), False)
        self.caps.toggled.connect(lambda _v: self._on_style())
        card.add(self.caps)
        self.bold = SwitchRow(tr("Жирнее"), tr("Тонкие шрифты читаются лучше"), True)
        self.bold.toggled.connect(lambda _v: self._on_style())
        card.add(self.bold)
        self.tilt = SwitchRow(tr("Повторять наклон"), tr("Перевод под тем же углом, что и оригинал"), True)
        self.tilt.toggled.connect(lambda _v: self._on_style())
        card.add(self.tilt)
        self.fmt = Select()
        for k, t in (("png", tr("Выгружать в PNG")), ("jpg", tr("Выгружать в JPG")), ("same", tr("Формат как у оригинала"))):
            self.fmt.addItem(t, k)
        self.fmt.currentIndexChanged.connect(lambda _i: self._on_style())
        card.add(self.fmt)
        return card

    def _build_footer(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("studioFooter")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(16, 6, 16, 6)
        lay.setSpacing(10)
        self.status = ElideLabel(tr("Готов к работе."), "caption")
        lay.addWidget(self.status, 1)
        self.progress = QProgressBar()
        self.progress.setFixedWidth(220)
        self.progress.setTextVisible(False)
        self.progress.setVisible(False)
        lay.addWidget(self.progress)
        self.pause_btn = pill(tr("Пауза"), "outline", "pause",
                              tr("Приостановить перевод — компьютер сразу освобождается. Продолжить можно в любой момент"))
        self.pause_btn.setVisible(False)
        self.pause_btn.clicked.connect(self.toggle_pause)
        lay.addWidget(self.pause_btn)
        self.stop_btn = pill(tr("Остановить"), "outline", "stop", tr("Прервать перевод. Готовые страницы сохранятся"))
        self.stop_btn.setVisible(False)
        self.stop_btn.clicked.connect(self.stop)
        lay.addWidget(self.stop_btn)
        self.open_out = pill(tr("Открыть папку"), "link", "folder")
        self.open_out.setVisible(False)
        self.open_out.clicked.connect(self._open_out_dir)
        lay.addWidget(self.open_out)
        return bar

    # ---------------------------------------------------------------- открытие
    def open_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, tr("Папка с главой"))
        if path:
            self.load(Path(path))

    def open_archive(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, tr("Архив главы"), "", tr("Архивы (*.zip *.cbz)"))
        if path:
            self.load(Path(path))

    def open_images(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, tr("Страницы главы"), "",
                                                tr("Изображения (*.png *.jpg *.jpeg *.webp *.bmp)"))
        if paths:
            files = [Path(p) for p in paths]
            self.load(files[0].parent, files)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [Path(u.toLocalFile()) for u in e.mimeData().urls() if u.isLocalFile()]
        if not paths:
            return
        if len(paths) == 1 and (paths[0].is_dir() or paths[0].suffix.lower() in ARCHIVE_EXT):
            self.load(paths[0])
        else:
            imgs = [p for p in paths if p.suffix.lower() in IMAGE_EXT]
            if imgs:
                self.load(imgs[0].parent, imgs)

    def load(self, path: Path, files: list[Path] | None = None) -> None:
        if self.job is not None:
            return
        try:
            proj = Project.open(path, files)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, tr("Студия"), tr("Не удалось открыть главу:\n{0}", e))
            return
        if not proj.pages:
            QMessageBox.information(self, tr("Студия"), tr("В этой папке нет картинок (png, jpg, webp)."))
            return
        self.project = proj
        self._apply_style_to_controls()
        self.chapter.setText(tr("{0} · страниц: {1} · {2}", proj.title, len(proj.pages), proj.root))
        self.stack_empty.setVisible(False)
        self.body.setVisible(True)
        self.pages.blockSignals(True)
        self.pages.clear()
        for i, p in enumerate(proj.pages):
            it = QListWidgetItem(str(i + 1))
            it.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom)
            it.setToolTip(p.file)
            self.pages.addItem(it)
        self.pages.blockSignals(False)
        self._start_thumbs()
        self._clean_cache = None
        self.index = -1
        self.pages.setCurrentRow(0)
        done = sum(1 for p in proj.pages if p.status == "done")
        self._status(tr("Открыто страниц: {0}", len(proj.pages)) + (tr(", уже переведено: {0}.", done) if done else
                                                              tr(". Нажмите «Перевести главу».")))

    # ---------------------------------------------------------------- страница
    def go(self, i: int) -> None:
        if self.project is None or not 0 <= i < len(self.project.pages) or i == self.index:
            return
        self.index = i
        if self.pages.currentRow() != i:
            self.pages.setCurrentRow(i)
        page = self.project.pages[i]
        try:
            self._original = engine.load_image(self.project.image_path(page))
        except OSError as e:
            self._status(tr("Не удалось открыть {0}: {1}", page.file, e))
            return
        self._rendered = None
        self._images = {"original": to_qimage(self._original)}
        self.view.set_image(self._images["original"], keep_view=False)
        self._fill_cards()
        self._render_now()

    def _page(self) -> Page | None:
        if self.project is None or not 0 <= self.index < len(self.project.pages):
            return None
        return self.project.pages[self.index]

    def _fill_cards(self) -> None:
        page = self._page()
        while self.blocks_lay.count():
            it = self.blocks_lay.takeAt(0)
            if it.widget():
                it.widget().hide()
                it.widget().setParent(None)
                it.widget().deleteLater()
        self.cards.clear()
        if page is None:
            return
        busy = self.index in self._busy_pages
        self.view.set_blocks([] if busy else page.blocks)
        if busy:
            self.blocks_title.setText(tr("СТРАНИЦА ОБРАБАТЫВАЕТСЯ…"))
            return
        if page.status == "new":
            self.blocks_title.setText(tr("ТЕКСТ ЕЩЁ НЕ ИСКАЛИ — НАЖМИТЕ «ПЕРЕВЕСТИ СТРАНИЦУ»"))
        else:
            self.blocks_title.setText(tr("БЛОКИ СТРАНИЦЫ · {0}", len(page.blocks)))
        note = page.error if page.status == "error" else ""
        self.page_note.setText(tr("Ошибка: {0}", note) if note else "")
        self.page_note.setVisible(bool(note))
        for n, b in enumerate(page.blocks, 1):
            card = BlockCard(b, n)
            card.changed.connect(lambda _bid, redraw: self._changed(redraw))
            card.clicked.connect(lambda bid: self.view.select(bid))
            card.retranslate.connect(self._retranslate_block)
            card.tilt_changed.connect(lambda _bid, v, blk=b: self._on_tilt(blk, v))
            card.delete.connect(self._delete_block)
            self.blocks_lay.addWidget(card)
            self.cards[b.id] = card

    def _on_view_selected(self, bid: str) -> None:
        for k, c in self.cards.items():
            c.set_selected(k == bid)
        if bid in self.cards:
            # карточку могли пересоздать или удалить, пока ждали
            QTimer.singleShot(0, lambda: bid in self.cards and self.side.ensureWidgetVisible(self.cards[bid], 0, 40))

    def _set_view_mode(self, mode: str) -> None:
        self.view_mode = mode
        self._show_rendered()

    # ---------------------------------------------------------------- правки
    def _changed(self, redraw: bool) -> None:
        self.save_timer.start(800)
        if redraw:
            self.render_timer.start(250)

    def _on_tilt(self, b: Block, deg: float) -> None:
        """Наклон поменяли вручную. Если оригинал и правда так наклонён — запомнить и его наклон."""
        b.angle = deg
        if self._original is not None:
            found = angle.adopt(self._original, b.box, b.lines, b.kind, b.bg, deg, b.src_angle)
            if found is not None:
                b.src_angle, b.line_h = found
        if b.id in self.view.items_:
            self.view.items_[b.id].update()
        self._changed(True)

    # ---------------------------------------------------------------- отрисовка
    def _render_now(self) -> None:
        page = self._page()
        if page is None or self.index in self._busy_pages:
            self._show_rendered()
            return
        if self._render_running:
            # не копим отрисовки: пока рисуется одна, все новые правки дождутся её и попадут в следующую
            self._render_again = True
            return
        self._render_again = False
        self._render_running = True
        self._render_token += 1
        key = engine.clean_key(page.blocks)
        cc = self._clean_cache
        clean = cc[2] if cc is not None and cc[0] == self.index and cc[1] == key else None
        self.pool.start(_RenderJob(self.render_signals, self.project, self.index, self._render_token,
                                   self._original, clean, key, self.cfg["target_lang"]))

    def _render_finished(self) -> None:
        self._render_running = False
        if self._render_again:
            self._render_now()

    def _on_render_failed(self, tb: str) -> None:
        self.last_error = tb
        self._status(tr("Не удалось нарисовать страницу: ") + tb.strip().splitlines()[-1])
        self._render_finished()

    def _on_rendered(self, index: int, token: int, payload) -> None:
        r, images, clean_key = payload
        self._clean_cache = (index, clean_key, r.clean)
        if index != self.index or token != self._render_token:
            self._render_finished()
            return
        self._rendered = r
        self._images.update(images)
        over = {bid for bid, lay in r.layouts.items() if lay.overflow}
        self.view.set_overflow(over)
        for bid, card in self.cards.items():
            card.set_overflow(bid in over)
        self._show_rendered()
        self._render_finished()

    def _show_rendered(self) -> None:
        if self._original is None:
            return
        mode = self.view_mode if self._rendered is not None else "original"
        img = self._images.get(mode) or self._images.get("original")
        if img is not None:
            self.view.set_image(img)

    # ---------------------------------------------------------------- прочее
    def _save(self) -> None:
        if self.project is not None:
            try:
                self.project.save()
            except OSError as e:
                self._status(tr("Не удалось сохранить проект: {0}", e))

    def _status(self, text: str) -> None:
        self.status.setText(text)

    def _shutdown(self) -> None:
        if isinstance(self.job, _ChapterJob):
            # и с паузы тоже: работа проснётся и сразу завершится
            self.job.control.cancel()
        if self._thumb_job is not None:
            self._thumb_job.stopped = True

    def closeEvent(self, e):
        self._shutdown()
        self._save()
        super().closeEvent(e)
