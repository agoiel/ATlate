"""Главное окно ПК-версии — в стиле Android-приложения.

Шапка со статусом и режимом «Скриншот | Live», быстрые действия и карточки настроек.
При узком окне карточки встают в одну колонку, кнопки в шапке переносятся.
"""

from __future__ import annotations

import sys
import traceback

import numpy as np
from PIL import Image
from PySide6.QtCore import QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QScrollArea, QSizePolicy,
                               QVBoxLayout, QWidget)

from .. import __version__, single
from ..capture import Region, grab_region, grab_region_raw
from ..config import DATA_ROOT, GLOSSARY_DIR, Config
from ..glossary import universal_for
from ..i18n import tr
from ..models import PageResult
from ..ocr import easyocr_available, onnx_available
from ..pipeline import Pipeline
from . import theme
from .capture_mixin import CaptureMixin
from .list_window import ListWindow
from .main_jobs import (DEV_LOG, TRANSLATOR_INFO, _CompareJob, _CompareSignals, _HotkeyBridge,
                        _InstallBridge, _Job, _Signals, _TileGrid, dev_log)
from .mini import MiniPanel
from .overlay import OverlayWindow
from .selector import SelectionWindow
from .settings_mixin import SettingsMixin
from .title_mixin import TitleMixin
from .voice_chat import ModelDownload, VoiceController
from .voice_mixin import VoiceMixin
from .widgets import (Columns, FlowLayout, Hero, ScrollContent, Segmented, StatusChip, Tile, caption,
                      label, pill, round_pixmap, set_pill)
from .words import WordHover


class MainWindow(TitleMixin, VoiceMixin, SettingsMixin, CaptureMixin, QWidget):
    # настройки не сохранились (диск полон, файл занят…) — сообщение из любого потока в окно
    save_failed = Signal(str)
    # проверка обновлений закончилась (из фонового потока): (версия, ссылка) или None
    update_checked = Signal(object)

    def __init__(self, cfg: Config):
        super().__init__(None, Qt.WindowType.Window)
        self.cfg = cfg
        self.save_failed.connect(self._on_save_failed)
        cfg.on_save_error = self.save_failed.emit
        self.update_checked.connect(self._on_update_checked)
        self.shown_result: PageResult | None = None     # последний перевод с экрана (его копирует «Копировать перевод»)
        # вышедшая новая версия (номер, ссылка) — запомнена с прошлой проверки, плашка видна и после перезапуска
        from .. import updates
        found = cfg.get("update_found")
        self._update = updates.offer(cfg, tuple(found)) if cfg.get("update_check", True) and found else None
        if cfg.get("ocr_engine") == "easyocr" and not easyocr_available():
            cfg["ocr_engine"] = "windows"       # EasyOCR выбран раньше, но его нет — переводить было бы нечем
            cfg.save()
        if cfg.get("ocr_engine") == "onnx" and not onnx_available():
            cfg["ocr_engine"] = "windows"
            cfg.save()
        self.pipeline = Pipeline(cfg)
        self.region: Region | None = Region.from_dict(cfg.get("last_region"))
        self.overlay = OverlayWindow(cfg)
        self.shown_k = 1.0
        # «Слова на экране»: мышь на слове оригинала → «Копировать» и «В словарик»
        self.words = WordHover(self)
        self.words.added.connect(self._on_word_added)
        self.words.failed.connect(lambda msg: self._set_status(tr("Слово сохранено без перевода: {0}", msg), True))
        self.list_window = ListWindow()
        self.selector: SelectionWindow | None = None
        self.pool = QThreadPool.globalInstance()
        self.busy = False
        self._token = 0
        self._last_thumb: np.ndarray | None = None
        self._dirty = False
        self._hotkeys = None
        # сигналы фоновых задач — одни на всё окно (см. _Job)
        self.job_signals = _Signals(self)
        self.job_signals.done.connect(self._handle_done)
        self.job_signals.failed.connect(self._handle_failed)
        self.compare_signals = _CompareSignals(self)
        self.compare_signals.done.connect(self._on_compared)
        self.live_on = False
        self._file_image: Image.Image | None = None
        self.mini: MiniPanel | None = None      # панель компактного режима (создаётся при первом входе)
        # «Голос в чат»: фраза в микрофон → перевод в буфер обмена
        self.voice = VoiceController(cfg, self)
        self.voice.changed.connect(self._refresh_voice)
        self.voice.finished.connect(self._on_voice_done)
        self.voice.failed.connect(self._on_voice_failed)
        self._voice_dl: ModelDownload | None = None
        self._voice_pct = 0
        self.voice_tor_note = self.voice_model_note = self.voice_dl_btn = self.voice_gloss_combo = None
        self.voice_gloss_note = self.voice_recent = None

        self.setWindowTitle(f"ATlate {__version__}")
        self.setObjectName("root")
        self.setMinimumSize(360, 420)
        geo = cfg.get("window_size")
        self.resize(*(geo if isinstance(geo, list) and len(geo) == 2 else (1000, 820)))
        self._apply_on_top()

        # первый запуск: универсальный глоссарий для языка оригинала
        if not cfg.get("glossary") and not cfg.get("active_title"):
            cfg["glossary"] = universal_for(GLOSSARY_DIR, cfg["source_lang"])
            cfg.save()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)
        self._build()

        self.auto_timer = QTimer(self)
        self.auto_timer.timeout.connect(self._auto_tick)
        self.zone_timer = QTimer(self)
        self.zone_timer.setSingleShot(True)
        self.zone_timer.timeout.connect(self._hide_zone)

        self.bridge = _HotkeyBridge()
        self.bridge.fired.connect(self._on_hotkey)
        self._start_hotkeys()

        self._installing = False
        self._install_declined: set[str] = set()
        self.install_bridge = _InstallBridge()
        self.install_bridge.finished.connect(self._on_install_finished)

        if self.region:
            self.overlay.place(self.region)
        self._refresh_status()
        # привязаны к окну: если окно удалят раньше, отложенное действие просто не выполнится
        QTimer.singleShot(500, self, self.check_ocr_language)
        QTimer.singleShot(4000, self, self.check_updates)
        QTimer.singleShot(6000, self, self.voice.preload)

    # ================================================================ интерфейс
    def _build(self) -> None:
        """Собрать содержимое окна (заново — при смене темы)."""
        content = ScrollContent()
        content.setObjectName("content")
        # окно прокрутки отдаёт содержимому его полную высоту, а не минимальную — иначе тексты наезжают
        content.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        v = QVBoxLayout(content)
        v.setContentsMargins(0, 0, 0, 20)
        v.setSpacing(0)
        v.addWidget(self._build_hero())

        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(16, 14, 16, 0)
        bl.setSpacing(14)
        if self._update is not None:
            bl.addWidget(self._build_update_banner())
        # две страницы: экранный переводчик и «Голос в чат» — переключаются вкладками в шапке
        self.screen_page = QWidget()
        self.screen_page.setObjectName("transparent")
        sp = QVBoxLayout(self.screen_page)
        sp.setContentsMargins(0, 0, 0, 0)
        sp.setSpacing(14)
        sp.addWidget(self._build_tiles())
        sp.addWidget(self._build_studio_banner())
        self.columns = Columns([self._build_languages(), self._build_translator(), self._build_title(),
                                self._build_tuning(), self._build_hotkeys(), self._build_developer(),
                                self._build_feedback()])
        sp.addWidget(self.columns)
        bl.addWidget(self.screen_page)
        self.voice_page = self._build_voice_page()
        bl.addWidget(self.voice_page)
        foot = caption(tr("ATlate {0} · распознавание: {1}",
                          __version__, 'Windows OCR' if self.cfg['ocr_engine'] == 'windows' else 'EasyOCR'))
        foot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bl.addWidget(foot)
        v.addWidget(body)
        v.addStretch(1)
        old = self.scroll.takeWidget()
        self.scroll.setWidget(content)
        if old is not None:
            old.deleteLater()
        self._show_page()

    # ---------------------------------------------------------------- шапка
    def _build_hero(self) -> QWidget:
        hero = Hero()
        lay = QVBoxLayout(hero)
        lay.setContentsMargins(22, 20, 22, 22)
        lay.setSpacing(12)

        brand = QHBoxLayout()
        brand.setSpacing(14)
        logo = QLabel()
        logo.setFixedSize(52, 52)
        logo.setPixmap(round_pixmap(str(theme.resource("icon.png")), 52))
        logo.setStyleSheet("background: transparent;")
        brand.addWidget(logo)
        names = QVBoxLayout()
        names.setSpacing(0)
        t = QLabel("ATlate")
        t.setStyleSheet("color: white; font-size: 20pt; font-weight: 700; background: transparent;")
        sub = QLabel(tr("Перевод манхвы прямо с экрана"))
        sub.setStyleSheet(f"color: {theme.CREAM}; background: transparent;")
        sub.setWordWrap(True)
        names.addWidget(t)
        names.addWidget(sub)
        brand.addLayout(names, 1)
        self.pin = pill("", "heroOutline", "pin", tr("Окно поверх всех окон"))
        self.pin.setCheckable(True)
        self.pin.setChecked(bool(self.cfg.get("always_on_top", False)))
        self.pin.setFixedSize(QSize(44, 40))
        self.pin.toggled.connect(self._toggle_on_top)
        self.btn_mini = pill("", "heroOutline", "compact",
                             tr("Компактный режим: вместо окна — маленькая панель поверх экрана"))
        self.btn_mini.setFixedSize(QSize(44, 40))
        self.btn_mini.clicked.connect(self.enter_mini)
        brand.addWidget(self.btn_mini, 0, Qt.AlignmentFlag.AlignTop)
        brand.addWidget(self.pin, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(brand)

        self.chip = StatusChip()
        lay.addWidget(self.chip, 0, Qt.AlignmentFlag.AlignLeft)

        self.mode_switch = Segmented([("shot", tr("Скриншот")), ("live", "Live"), ("voice", tr("Голос"))],
                                     self._switch_key())
        self.mode_switch.setMaximumWidth(480)
        self.mode_switch.changed.connect(self._on_mode_switch)
        lay.addWidget(self.mode_switch)

        flow_host = QWidget()
        flow_host.setObjectName("transparent")
        flow = FlowLayout(10)
        flow_host.setLayout(flow)
        hk = self.cfg["hotkeys"]
        self.btn_main = pill("", "hero", "play")
        self.btn_main.clicked.connect(self._main_action)
        self.btn_retranslate = pill(tr("Повторить"), "heroOutline", "refresh",
                                    tr("Распознать и перевести область заново (без кэша)"))
        self.btn_retranslate.clicked.connect(self.retranslate_now)
        self.btn_select = pill(tr("Выделить область"), "heroOutline", "select", tr("Горячая клавиша: {0}",
                                                                                   hk.get('select', '')))
        self.btn_select.clicked.connect(self.start_selection)
        self.btn_zone = pill(tr("Показать зону"), "heroOutline", "eye", tr("Показать рамку текущей зоны перевода"))
        self.btn_zone.clicked.connect(self.show_zone)
        self.btn_hide = pill(tr("Скрыть перевод"), "heroOutline", "hide", tr("Горячая клавиша: {0}",
                                                                             hk.get('toggle', '')))
        self.btn_hide.clicked.connect(self.toggle_overlay)
        self._sync_hide_button()
        for b in (self.btn_main, self.btn_retranslate, self.btn_select, self.btn_zone, self.btn_hide):
            flow.addWidget(b)
        lay.addWidget(flow_host)
        self.screen_actions = flow_host

        # вкладка «Голос»: сказать фразу, включить клавишу, скопировать прошлый перевод ещё раз
        voice_host = QWidget()
        voice_host.setObjectName("transparent")
        vflow = FlowLayout(10)
        voice_host.setLayout(vflow)
        self.btn_say = pill(tr("Сказать фразу"), "hero", "mic", tr("Скажите фразу — перевод окажется в буфере обмена"))
        self.btn_say.clicked.connect(lambda: self.voice.press(""))
        self.btn_voice_on = pill("", "heroOutline", "power")
        self.btn_voice_on.clicked.connect(self._toggle_voice)
        self.btn_voice_again = pill(tr("Скопировать снова"), "heroOutline", "copy",
                                    tr("Положить последний перевод в буфер обмена ещё раз"))
        self.btn_voice_again.clicked.connect(self._copy_voice_again)
        for b in (self.btn_say, self.btn_voice_on, self.btn_voice_again):
            vflow.addWidget(b)
        lay.addWidget(voice_host)
        self.voice_actions = voice_host

        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet(f"color: {theme.CREAM}; background: transparent; font-size: 9pt;")
        lay.addWidget(self.hint)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("background: transparent;")
        lay.addWidget(self.status)
        return hero

    # ---------------------------------------------------------------- плитки
    def _build_tiles(self) -> QWidget:
        tiles = [
            Tile(tr("Перевести\nкартинку"), "image", tr("Перевести сохранённый скриншот или страницу")),
            Tile(tr("Словарик"), "bookmark", tr("Слова, отмеченные на экране: перевод и ваши заметки")),
            Tile(tr("Окно\nсо списком"), "list", tr("Оригинал и перевод каждой реплики списком")),
            Tile(tr("Как\nпользоваться"), "help", tr("Короткая инструкция")),
        ]
        tiles[0].clicked.connect(self.translate_file)
        tiles[1].clicked.connect(self.show_vocab)
        tiles[2].clicked.connect(self._show_list)
        tiles[3].clicked.connect(self.show_help)
        return _TileGrid(tiles)

    def _build_studio_banner(self) -> QWidget:
        """Вход в Студию: перевод главы целиком, с клином и тайпом."""
        box = QFrame()
        box.setObjectName("studioPromo")
        box.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QHBoxLayout(box)
        lay.setContentsMargins(16, 12, 14, 12)
        lay.setSpacing(12)
        ic = QLabel()
        ic.setObjectName("badge")
        ic.setFixedSize(40, 40)
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ic.setPixmap(theme.pixmap("brush", theme.palette().primary, 22))
        lay.addWidget(ic)
        col = QVBoxLayout()
        col.setSpacing(1)
        col.addWidget(label(tr("Студия перевода"), "cardTitle"))
        col.addWidget(caption(tr("Перевести главу целиком: найти текст, стереть оригинал, вписать перевод и выгрузить "
                                 "готовые страницы")))
        lay.addLayout(col, 1)
        btn = pill(tr("Открыть"), "primary", "brush")
        btn.clicked.connect(self.open_studio)
        lay.addWidget(btn)
        return box

    # ================================================================ состояние
    def _refresh_status(self) -> None:
        if self.cfg.get("ui_page") == "voice":
            self._refresh_voice_hero()
            self.mode_switch.select("voice")
            self._sync_mini()
            return
        live = self.cfg.get("translate_mode", "shot") == "live"
        hk = self.cfg["hotkeys"]
        if self.region:
            area = tr("Область {0}×{1}", self.region.w, self.region.h)
        else:
            area = tr("Область не выделена")
        if live:
            self.chip.set(self.live_on, f"{area} · Live {tr('работает') if self.live_on else tr('на паузе')}")
            set_pill(self.btn_main, tr("Пауза Live") if self.live_on else tr("Включить Live"), "hero",
                     "stop" if self.live_on else "play")
            self.hint.setText(tr("Live: листайте главу — перевод появится сам, когда страница остановится. {0} — пауза, "
                                 "{1} — новая область.", hk.get('auto', ''), hk.get('select', '')))
        else:
            self.chip.set(bool(self.region), area)
            set_pill(self.btn_main, tr("Перевести"), "hero", "play")
            self.btn_main.setToolTip(tr("Горячая клавиша: {0}", hk.get('translate', '')))
            self.hint.setText(tr("{0} — выделить область · {1} — перевести · {2} — показать или скрыть перевод · {3} — "
                                 "Live", hk.get('select', ''), hk.get('translate', ''), hk.get('toggle', ''), hk.get('auto', ''))
                              + (tr(" · {0} — копировать перевод", hk["copy"]) if hk.get("copy") else ""))
        self.mode_switch.select("live" if live else "shot")
        self.btn_retranslate.setEnabled(self.region is not None and not self.busy)
        self.btn_zone.setEnabled(self.region is not None)
        self._sync_mini()

    def _on_save_failed(self, err: str) -> None:
        if hasattr(self, "status"):
            self._set_status(tr("Настройки не сохранились: {0}", err), True, notify=True)

    def _set_status(self, text: str, error: bool = False, notify: bool = False) -> None:
        color = "#FFB4A8" if error else theme.CREAM
        self.status.setStyleSheet(f"color: {color}; background: transparent; font-weight: 600;")
        self.status.setText(text)
        if (error or notify) and self.in_mini:
            # в компактном режиме окна со статусом не видно — показываем сообщение у панели
            self.mini.toast(text, error)

    def _set_busy(self, on: bool) -> None:
        self.busy = on
        if hasattr(self, "btn_retranslate"):
            self.btn_retranslate.setEnabled(self.region is not None and not on)
        self._sync_mini()

    # ================================================================ закрытие
    def closeEvent(self, e):
        self.cfg["window_size"] = [self.width(), self.height()]
        self.cfg.save()
        self.auto_timer.stop()
        self._stop_hotkeys()
        self.words.shutdown()
        if self._voice_dl is not None:
            self._voice_dl.cancel()
        if getattr(self, "ocr_panel", None) is not None:
            self.ocr_panel.shutdown()
        self.voice.shutdown()
        if self.mini is not None:
            self.mini.shutdown()
        if getattr(self, "studio", None) is not None:
            self.studio.close()
        self.pipeline.close()
        self.overlay.close()
        self.list_window.close()
        super().closeEvent(e)
        QApplication.quit()


# ================================================================ запуск
def _excepthook(exc_type, exc, tb):
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    try:
        (DATA_ROOT / "error.log").write_text(text, encoding="utf-8")
    except OSError:
        pass
    sys.__excepthook__(exc_type, exc, tb)


def create_app() -> tuple[QApplication, Config]:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("ATlate")
    icon = theme.resource("icon.png")
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))
    cfg = Config()
    theme.apply(app, cfg.get("theme", "system"))
    return app, cfg


def run_gui() -> int:
    sys.excepthook = _excepthook
    app, cfg = create_app()
    app.setQuitOnLastWindowClosed(False)
    # одна копия: если программа уже открыта, она показывается, а эта закрывается (app/single.py)
    holder: list[MainWindow] = []
    if not single.claim(lambda: holder and holder[0].bring_to_front()):
        return 0
    win = MainWindow(cfg)
    holder.append(win)
    if cfg.get("mini_mode"):
        win.enter_mini()        # в прошлый раз программу закрыли в компактном режиме
    else:
        win.show()
    return app.exec()


__all__ = [
    "DEV_LOG",
    "MainWindow",
    "TRANSLATOR_INFO",
    "_CompareJob",
    "_CompareSignals",
    "_HotkeyBridge",
    "_InstallBridge",
    "_Job",
    "_Signals",
    "_TileGrid",
    "create_app",
    "dev_log",
    "grab_region",
    "grab_region_raw",
    "run_gui",
]
