"""Карточки настроек, обновлений, разработчика и обработчики параметров (миксин для MainWindow)."""

from __future__ import annotations

import sys
import threading
import time

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QMessageBox,
                               QPlainTextEdit, QVBoxLayout, QWidget)

from .. import __version__, feedback, i18n, languages, titles
from ..config import DATA_ROOT, GEMINI_MODEL, GLOSSARY_DIR
from ..glossary import universal_for
from ..i18n import tr
from ..ocr import easyocr_available, onnx_available
from . import theme
from .main_jobs import DEV_LOG, TRANSLATOR_INFO, _CompareJob, dev_log
from .widgets import (Card, Dropdown, Field, FlowLayout, ResponsiveRow, Select, Stepper, SwitchRow,
                      caption, label, pill, relayout)


class SettingsMixin:
    """Карточки настроек и обработчики изменений конфигурации для MainWindow."""

    # ---------------------------------------------------------------- обновления
    def _build_update_banner(self) -> QWidget:
        """Плашка «вышла новая версия» — только когда она действительно вышла."""
        version, url = self._update
        box = QFrame()
        box.setObjectName("updateBanner")
        lay = QHBoxLayout(box)
        lay.setContentsMargins(16, 10, 12, 10)
        lay.setSpacing(12)
        ic = QLabel()
        ic.setObjectName("badge")
        ic.setFixedSize(36, 36)
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ic.setPixmap(theme.pixmap("download", theme.palette().primary, 20))
        lay.addWidget(ic)
        col = QVBoxLayout()
        col.setSpacing(1)
        col.addWidget(label(tr("Вышла версия {0}", version), "cardTitle"))
        col.addWidget(caption(tr("Сейчас у вас {0}. Что нового — на странице релиза.", __version__)))
        lay.addLayout(col, 1)
        later = pill(tr("Позже"), "link")
        later.setToolTip(tr("Не напоминать об этой версии"))
        later.clicked.connect(self._skip_update)
        lay.addWidget(later)
        get = pill(tr("Скачать"), "primary", "download")
        get.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(url)))
        lay.addWidget(get)
        return box

    def check_updates(self, force: bool = False) -> None:
        """Раз в день спросить у GitHub, не вышла ли новая версия (в фоне, окно не ждёт)."""
        from .. import updates
        if not force and not updates.due(self.cfg):
            return
        threading.Thread(target=lambda: self.update_checked.emit(updates.fetch()), daemon=True,
                         name="update-check").start()

    def _on_update_checked(self, found) -> None:
        from .. import updates
        if found is None:                     # не удалось — попробуем при следующем запуске
            return
        self.cfg["update_checked_at"] = time.time()
        self.cfg["update_found"] = list(found)
        self.cfg.save()
        offer = updates.offer(self.cfg, found)
        if offer != self._update:
            self._update = offer
            self._rebuild()

    def _skip_update(self) -> None:
        if self._update is not None:
            self.cfg["update_skip"] = self._update[0]
            self.cfg.save()
        self._update = None
        self._rebuild()

    def _set_update_check(self, on: bool) -> None:
        self.cfg["update_check"] = on
        self.cfg.save()
        if on:
            self.check_updates(force=True)
        elif self._update is not None:
            self._update = None
            self._rebuild()

    def open_studio(self) -> None:
        from ..studio.window import StudioWindow
        if getattr(self, "studio", None) is None:
            self.studio = StudioWindow(self.cfg)
            self.studio.settings_changed.connect(self._on_studio_settings)
        self.studio.show()
        self.studio.raise_()
        self.studio.activateWindow()

    def _on_studio_settings(self) -> None:
        self.pipeline.reload()
        self._rebuild()

    # ---------------------------------------------------------------- языки
    def _combo(self, items: list[tuple[str, str]], current: str, on_change) -> Select:
        cb = Select()
        for key, title in items:
            cb.addItem(title, key)
        cb.setCurrentIndex(max(0, cb.findData(current)))
        cb.currentIndexChanged.connect(lambda _i: on_change(cb.currentData()))
        return cb

    def _labeled(self, caption_text: str, w: QWidget) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lay.addWidget(label(caption_text.upper(), "fieldLabel"))
        lay.addWidget(w)
        lay.addStretch(1)
        return box

    def _build_languages(self) -> Card:
        card = Card(tr("Языки"), tr("Откуда и куда переводить"), "lang")
        auto = bool(self.cfg.get("auto_lang"))
        self.src_combo = self._combo([("auto", self._auto_title())]
                                     + [(k, v["name"]) for k, v in languages.SOURCE_LANGUAGES.items()],
                                     "auto" if auto else self.cfg["source_lang"], self._set_source)
        self.src_combo.setToolTip(tr("«Авто» — программа сама поймёт, на каком языке текст в выделенной области"))
        self.tgt_combo = self._combo([(k, v["name"]) for k, v in languages.TARGET_LANGUAGES.items()],
                                     self.cfg["target_lang"], self._set_target)
        arrow = QLabel()
        arrow.setPixmap(theme.pixmap("arrow", theme.palette().primary, 20))
        card.add(ResponsiveRow(self._labeled(tr("С языка"), self.src_combo), arrow,
                               self._labeled(tr("На язык"), self.tgt_combo), anchor=self.src_combo.header))
        content = Dropdown(tr("Что переводим"), [
            ("manhwa", tr("Манхва, манга, маньхуа"), tr("Облака с репликами, звуки, плашки"), ""),
            ("screen", tr("Текст на экране"), tr("Статьи, чаты, игры, приложения — перевод прямо поверх текста"), ""),
        ], self.cfg.get("content_mode", "manhwa"))
        content.changed.connect(lambda v: self._set("content_mode", v))
        card.add(content)
        self.auto_hint = caption("")
        card.add(self.auto_hint)
        self._refresh_auto_hint()
        return card

    def _auto_title(self) -> str:
        """Подпись пункта «Авто»: вместе с языком, который сейчас найден."""
        name = languages.src(self.cfg["source_lang"])["name"].split(" (")[0]
        return tr("Авто · сейчас {0}",
                  i18n.lower(name)) if self.cfg.get("auto_lang") else tr("Авто — определить по экрану")

    def _refresh_auto_hint(self) -> None:
        """Под списком языков: из чего «Авто» выбирает (в Windows — только из установленных языков)."""
        text = ""
        if self.cfg.get("auto_lang"):
            text = tr("Язык оригинала определяется сам при переводе.")
            if sys.platform == "win32" and self.cfg["ocr_engine"] == "windows":
                try:
                    from ..win_setup import missing_ocr_languages
                    missing = missing_ocr_languages(list(languages.SOURCE_LANGUAGES))
                except Exception:  # noqa: BLE001
                    missing = []
                have = [i18n.lower(v["name"].split(" (")[0]) for k, v in languages.SOURCE_LANGUAGES.items()
                        if k not in missing]
                if missing:
                    text += tr(" Выбор — из языков, для которых в Windows установлено распознавание: {0}. Чтобы "
                               "добавить язык, выберите его в списке один раз — программа предложит его докачать.",
                               ", ".join(have) or tr("пока ни одного"))
        self.auto_hint.setText(text)
        self.auto_hint.setVisible(bool(text))

    # ---------------------------------------------------------------- переводчик
    def _build_translator(self) -> Card:
        card = Card(tr("Переводчик"), tr("Чем переводить текст"), "bolt")
        dd = Dropdown(tr("Переводчик"), TRANSLATOR_INFO, self.cfg["translator"])
        dd.changed.connect(self._set_translator)
        card.add(dd)
        self.keys_box = QWidget()
        self.keys_lay = QVBoxLayout(self.keys_box)
        self.keys_lay.setContentsMargins(0, 0, 0, 0)
        self.keys_lay.setSpacing(8)
        card.add(self.keys_box)
        self._render_keys()
        ctx = Stepper(tr("Контекст"), tr("Сколько прошлых реплик учитывать"), float(self.cfg["context_size"]),
                      1, 0, 40, lambda v: str(int(v)))
        ctx.changed.connect(lambda v: self._set("context_size", int(v)))
        card.add(ctx)
        pause = Stepper(tr("Пауза между запросами"), tr("Защищает от блокировки за частые запросы"),
                        float(self.cfg.get("request_interval", 1.0)), 0.5, 0, 10, lambda v: tr("{0:.1f} с", v))
        pause.changed.connect(lambda v: self._set("request_interval", v))
        card.add(pause)
        fb = SwitchRow(tr("Запасные бесплатные переводчики"),
                       tr("Если бесплатный переводчик не отвечает, перевести другим бесплатным"),
                       bool(self.cfg.get("free_fallback", True)))
        fb.toggled.connect(lambda v: self._set("free_fallback", v))
        card.add(fb)
        return card

    def _render_keys(self) -> None:
        while self.keys_lay.count():
            it = self.keys_lay.takeAt(0)
            w = it.widget() if it is not None else None
            if w is not None:
                # сразу убрать из окна, иначе старая подсказка на миг рисуется поверх новых полей
                w.hide()
                w.setParent(None)
                w.deleteLater()
        name = self.cfg["translator"]
        t = self.cfg["translators"].setdefault(name, {})

        def note(text: str) -> None:
            self.keys_lay.addWidget(caption(text))

        def field(cap: str, key: str, placeholder: str = "", secret: bool = False, default: str = "") -> None:
            f = Field(cap, t.get(key, default), placeholder, secret)
            f.edited.connect(lambda v, k=key, d=default: self._set_key(name, k, v or d))
            self.keys_lay.addWidget(f)

        def link(text: str, url: str) -> None:
            b = pill(text, "link", "link")
            b.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(url)))
            self.keys_lay.addWidget(b, 0, Qt.AlignmentFlag.AlignLeft)

        if name == "google_free":
            note(tr("Ключ не нужен. Это неофициальный способ: при VPN Google часто ограничивает запросы — "
                    "тогда выберите Lingva или Яндекс."))
        elif name == "yandex":
            note(tr("Работает без ключа. Если бесплатный способ перестанет отвечать, укажите ключ Yandex Cloud — "
                    "тогда перевод пойдёт через официальный API (платно, по символам)."))
            field(tr("API-ключ Yandex Cloud (необязательно)"), "api_key", "AQVN…", secret=True)
            field(tr("ID каталога (нужен вместе с ключом)"), "folder_id", "b1g…")
            link(tr("Как получить ключ"), "https://yandex.cloud/ru/docs/translate/quickstart")
        elif name == "duckduckgo":
            note(tr("Ключ не нужен. DuckDuckGo переводит через Microsoft Bing. Способ неофициальный "
                    "и может временно не отвечать."))
        elif name == "lingva":
            note(tr("Ключ не нужен. Lingva — открытый посредник к Google Переводчику: Google видит запрос "
                    "от сервера Lingva, а не от вас, поэтому ограничения VPN обычно не мешают."))
            field(tr("Адрес сервера Lingva"), "base_url", "https://lingva.ml", default="https://lingva.ml")
            link(tr("Список других серверов"), "https://github.com/thedaviddelta/lingva-translate#instances")
        elif name == "deepl":
            field(tr("API-ключ DeepL"), "api_key", "xxxxxxxx-xxxx:fx", secret=True)
            link(tr("Получить бесплатный ключ"), "https://www.deepl.com/pro-api")
        elif name == "microsoft":
            field(tr("Ключ Azure Translator"), "api_key", tr("ключ ресурса"), secret=True)
            field(tr("Регион"), "region", "global", default="global")
            link(tr("Открыть портал Azure"), "https://portal.azure.com")
        elif name == "papago":
            note(tr("Переводчик Naver — лучший для корейского. Нужна регистрация в Naver Cloud Platform. "
                    "На русский Papago переводит только с корейского и английского."))
            field("Client ID", "client_id", secret=True)
            field("Client Secret", "client_secret", secret=True)
            link(tr("Открыть Naver Cloud Platform"), "https://www.ncloud.com/product/aiService/papagoTranslation")
        elif name == "gemini":
            field(tr("API-ключ Gemini"), "api_key", "AIza…", secret=True)
            field(tr("Модель"), "model", GEMINI_MODEL, default=GEMINI_MODEL)
            link(tr("Получить ключ в Google AI Studio"), "https://aistudio.google.com/apikey")
        elif name == "claude":
            field(tr("API-ключ Claude"), "api_key", "sk-ant-…", secret=True)
            field(tr("Модель"), "model", "claude-haiku-5-5", default="claude-haiku-5-5")
            link(tr("Получить ключ"), "https://platform.claude.com")
        elif name == "openai":
            note(tr("Подходит для OpenAI, OpenRouter, DeepSeek и бесплатных локальных моделей: "
                    "Ollama (http://localhost:11434/v1) или LM Studio (http://localhost:1234/v1)."))
            field(tr("Адрес сервера"), "base_url", "https://api.openai.com/v1")
            field(tr("API-ключ"), "api_key", "sk-…", secret=True)
            field(tr("Модель"), "model", "gpt-4o-mini")
        if name in ("gemini", "claude", "openai"):
            vmode = self.cfg.get("vision_mode", "off")
            vision_items = [
                ("off", tr("Выкл (только текст)"),
                 tr("Быстрее и дешевле — в ИИ уходит только распознанный текст"), ""),
                ("context", tr("Контекст по картинке"),
                 tr("ИИ видит страницу с номерами облаков: пол, тон и правка ошибок OCR"), ""),
                ("full", tr("Полный Vision (без OCR)"),
                 tr("ИИ сам ищет текст и звуки (SFX); точные рамки лучше всего у Gemini и Qwen-VL"), ""),
            ]
            vdd = Dropdown(tr("Визуальный контекст (Vision)"), vision_items, vmode)
            vdd.changed.connect(self._set_vision_mode)
            self.keys_lay.addWidget(vdd)
            if vmode != "off":
                vlive = SwitchRow(
                    tr("Использовать Vision в режиме Live"),
                    tr("При прокрутке картинки отправляются в ИИ — заметно повышает расход токенов"),
                    bool(self.cfg.get("vision_in_live", False)),
                )
                vlive.toggled.connect(lambda v: self._set("vision_in_live", v))
                self.keys_lay.addWidget(vlive)
                if vmode == "full":
                    note(tr("Для точных рамок в полном Vision лучше всего подходят Gemini и Qwen-VL."))
        relayout(self.keys_box)

    # ---------------------------------------------------------------- тонкая настройка
    def _build_tuning(self) -> Card:
        c = self.cfg
        card = Card(tr("Тонкая настройка"), tr("Распознавание, вид перевода, оформление"), "tune",
                    collapsible=True, collapsed=True)
        rec = Dropdown(tr("Распознавание текста"), [
            ("fast", tr("Быстрый"), tr("1 проход · для обычных облаков"), ""),
            ("thorough", tr("Тщательный"), tr("3 прохода · тёмные фоны, светлый текст"), ""),
            ("max", tr("Максимальный"), tr("5 проходов · пёстрые фоны, цветной текст"), ""),
        ], c.get("ocr_mode", "thorough"))
        rec.changed.connect(lambda v: self._set("ocr_mode", v))
        card.add(rec)
        card.add(caption(tr("Если текст на тёмном или пёстром фоне не находится, выберите режим потщательнее.")))

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        self.disp_combo = self._combo([("overlay", tr("Поверх облаков")), ("list", tr("Окно со списком")),
                                       ("both", tr("И то, и другое"))], c["display_mode"],
                                      lambda v: self._set("display_mode", v))
        engines = [("windows", "Windows OCR")]
        if onnx_available():
            engines.append(("onnx", tr("Спец-OCR для манги (ONNX)")))
        if easyocr_available():
            engines.append(("easyocr", "EasyOCR"))
        engine = self._combo(engines, c["ocr_engine"], self._set_engine)
        themes = self._combo([("system", tr("Как в Windows")), ("light", tr("Светлая")), ("dark", tr("Тёмная"))],
                             c.get("theme", "system"), self._set_theme)
        grid.addWidget(self._labeled(tr("Показ перевода"), self.disp_combo), 0, 0)
        grid.addWidget(self._labeled(tr("Движок OCR"), engine), 0, 1)
        # названия языков — на самих языках, чтобы найти свой при любом интерфейсе
        ui_lang = self._combo([("system", tr("Как в системе")), ("ru", "Русский"), ("en", "English")],
                              c.get("ui_lang", "system"), self._set_ui_lang)
        grid.addWidget(self._labeled(tr("Тема"), themes), 1, 0)
        grid.addWidget(self._labeled(tr("Язык интерфейса"), ui_lang), 1, 1)
        card.add(grid)

        if onnx_available():
            from .ocr_panel import OcrModelsPanel
            self.ocr_panel: OcrModelsPanel | None = OcrModelsPanel(self, on_changed=self.pipeline.reload)
            self.ocr_panel.setVisible(c.get("ocr_engine") == "onnx")
            card.add(self.ocr_panel)
        else:
            self.ocr_panel = None

        for title, sub, key, val, step, lo, hi, fmt in (
            (tr("Склейка строк"), tr("Больше — охотнее собирает строки в одно облако"), "bubble_gap",
             float(c["bubble_gap"]), 0.1, 0.2, 4.0, lambda v: f"{v:.1f}"),
            (tr("Увеличение перед OCR"), tr("Мелкий текст читается лучше"), "ocr_upscale",
             float(c["ocr_upscale"]), 0.25, 1.0, 4.0, lambda v: f"×{v:.2f}"),
            (tr("Шрифт перевода"), tr("Максимальный размер"), "overlay_max_font_size",
             float(c["overlay_max_font_size"]), 1, 8, 48, lambda v: f"{int(v)} px"),
            (tr("Непрозрачность плашек"), "", "overlay_opacity",
             float(c["overlay_opacity"]), 0.05, 0.3, 1.0, lambda v: f"{int(v * 100)} %"),
            (tr("Live: проверка экрана"), tr("Как часто смотреть, остановилась ли страница"), "auto_interval_ms",
             float(c["auto_interval_ms"]), 100, 300, 5000, lambda v: tr("{0} мс", int(v))),
            (tr("Компактная панель"), tr("Через сколько сворачивается, когда мышь ушла"), "mini_collapse_delay",
             float(c.get("mini_collapse_delay", 5)), 1, 0, 30, lambda v: tr("{0} с", int(v))),
        ):
            st = Stepper(title, sub, val, step, lo, hi, fmt)
            st.changed.connect(lambda v, k=key: self._set(k, int(v) if k in ("overlay_max_font_size",
                                                                                "auto_interval_ms",
                                                                                "mini_collapse_delay") else v))
            card.add(st)

        for title, sub, key in (
            (tr("Не переводить звуки"), tr("Текст поверх рисунка, а не в облаке"), "skip_free_text"),
            (tr("Пропускать обрезанное"), tr("Текст, который режет край области"), "skip_cut_bubbles"),
            (tr("Повторять наклон текста"), tr("Перевод под тем же углом, что и оригинал"), "keep_tilt"),
            (tr("Исправлять ошибки КАПС-шрифта"),
             tr("Для английских сканов: правит случайные g/l/0/1 внутри заглавных слов (THIg lg → THIS IS)"),
             "fix_caps_ocr"),
            (tr("Разделять облака по контуру"), tr("Не склеивать облака, стоящие вплотную"), "bubble_border_check"),
            (tr("Выделять по всей ширине"), tr("Проводите мышкой только сверху вниз — ширина берётся вся"),
             "full_width_select"),
        ):
            sw = SwitchRow(title, sub, bool(c.get(key, False)))
            sw.toggled.connect(lambda v, k=key: self._set(k, v))
            card.add(sw)
        words = SwitchRow(tr("Слова на экране"), tr("Задержите мышь на слове — появятся «Копировать» и «В словарик»; "
                                                    "плашка перевода на время прячется, чтобы было видно оригинал"),
                          bool(c.get("word_hover", True)))
        words.toggled.connect(lambda v: (self._set("word_hover", v), self.words.sync()))
        card.add(words)
        upd = SwitchRow(tr("Проверять обновления"), tr("Раз в день узнавать на GitHub, не вышла ли новая версия"),
                        bool(c.get("update_check", True)))
        upd.toggled.connect(self._set_update_check)
        card.add(upd)
        return card

    # ---------------------------------------------------------------- горячие клавиши
    def _build_hotkeys(self) -> Card:
        card = Card(tr("Горячие клавиши"), tr("Работают, даже когда окно свёрнуто"), "keyboard",
                    collapsible=True, collapsed=True)
        hk = self.cfg["hotkeys"]
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        for i, (key, title) in enumerate((("select", tr("Выделить область")), ("translate", tr("Перевести")),
                                          ("toggle", tr("Показать или скрыть перевод")), ("auto", tr("Live вкл/выкл")),
                                          ("mini", tr("Компактный режим")), ("copy", tr("Копировать перевод")))):
            f = Field(title, hk.get(key, ""), "<alt>+q")
            f.edited.connect(lambda v, k=key: self._set_hotkey(k, v))
            grid.addWidget(f, i // 2, i % 2)
        card.add(grid)
        card.add(caption(tr("Формат: <alt>+q, <ctrl>+<shift>+t, <f8>. Пустое поле — клавиша отключена. "
                            "Работают при любой раскладке: Alt+Q сработает и на русской.")))
        return card

    # ---------------------------------------------------------------- обратная связь
    def _build_feedback(self) -> Card:
        # адрес — прямо в подписи: его видно, даже когда карточка свёрнута
        card = Card(tr("Обратная связь"), feedback.EMAIL, "mail", collapsible=True, collapsed=True)
        card.add(caption(tr("Нашли ошибку, есть идея или вопрос — напишите. Расскажите, что делали, когда случилась "
                            "ошибка; если в папке программы есть файл error.log — приложите его к письму.")))
        addr = label(feedback.EMAIL, "cardTitle")
        addr.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        card.add(addr)
        row = QWidget()
        row.setObjectName("transparent")
        flow = FlowLayout(8)
        row.setLayout(flow)
        write = pill(tr("Написать письмо"), "primary", "mail", tr("Откроется почта; версия программы уже вписана"))
        write.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(feedback.mailto())))
        copy = pill(tr("Скопировать адрес"), "tonal", "copy")
        copy.clicked.connect(self._copy_feedback_address)
        folder = pill(tr("Папка с журналом ошибок"), "tonal", "folder", tr("Там лежит error.log, если программа падала"))
        folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(DATA_ROOT))))
        for b in (write, copy, folder):
            flow.addWidget(b)
        card.add(row)
        return card

    def _copy_feedback_address(self) -> None:
        QApplication.clipboard().setText(feedback.EMAIL)
        self._set_status(tr("Адрес скопирован: {0}", feedback.EMAIL))

    # ---------------------------------------------------------------- для разработчиков
    def _build_developer(self) -> Card:
        c = self.cfg
        card = Card(tr("Для разработчиков"), tr("Отладочная информация и проверка скорости"), "code",
                    collapsible=True, collapsed=True)
        dev = SwitchRow(tr("Режим разработчика"), tr("Время каждого этапа, проходы распознавания, рамки строк и журнал"),
                        bool(c.get("dev_mode")))
        card.add(dev)
        par = SwitchRow(tr("Параллельное распознавание"),
                        tr("Проходы распознавания идут одновременно — быстрее на многоядерных процессорах"),
                        bool(c.get("parallel_ocr", True)))
        par.toggled.connect(lambda v: self._set("parallel_ocr", v))
        card.add(par)

        extra = QWidget()
        el = QVBoxLayout(extra)
        el.setContentsMargins(0, 0, 0, 0)
        el.setSpacing(10)
        boxes = SwitchRow(tr("Рамки распознанных строк"), tr("Поверх страницы, своим цветом для каждого прохода"),
                          bool(c.get("debug_boxes", True)))
        boxes.toggled.connect(lambda v: self._set("debug_boxes", v))
        el.addWidget(boxes)
        el.addWidget(label(tr("ПОСЛЕДНИЙ ЗАПУСК"), "fieldLabel"))
        self.dev_report = QPlainTextEdit()
        self.dev_report.setReadOnly(True)
        self.dev_report.setPlaceholderText(tr("Здесь появятся подробности после перевода."))
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPointSize(9)
        self.dev_report.setFont(mono)
        self.dev_report.setMinimumHeight(150)
        self.dev_report.setMaximumHeight(220)
        el.addWidget(self.dev_report)
        buttons = QWidget()
        buttons.setObjectName("transparent")
        fl = FlowLayout(8)
        buttons.setLayout(fl)
        cmp_btn = pill(tr("Сравнить на текущей зоне"), "outline", "bolt",
                       tr("Распознать зону по очереди и параллельно: что быстрее и совпал ли результат"))
        cmp_btn.clicked.connect(self.compare_now)
        fl.addWidget(cmp_btn)
        copy_btn = pill(tr("Копировать журнал"), "tonal", "link")
        copy_btn.clicked.connect(self._copy_dev_log)
        fl.addWidget(copy_btn)
        open_btn = pill(tr("Открыть журнал"), "tonal", "folder")
        open_btn.clicked.connect(lambda: DEV_LOG.exists() and QDesktopServices.openUrl(QUrl.fromLocalFile(str(DEV_LOG))))
        fl.addWidget(open_btn)
        clear_btn = pill(tr("Очистить"), "tonal", "refresh")
        clear_btn.clicked.connect(self._clear_dev_log)
        fl.addWidget(clear_btn)
        hist_btn = pill(tr("История переводов"), "tonal", "list",
                        tr("Оригинал и перевод каждой реплики, пока включён режим разработчика"))
        hist_btn.clicked.connect(self.show_history)
        fl.addWidget(hist_btn)
        el.addWidget(buttons)
        extra.setVisible(bool(c.get("dev_mode")))
        card.add(extra)

        def toggle_dev(v: bool) -> None:
            self._set("dev_mode", v)
            extra.setVisible(v)
            relayout(extra)
            self.overlay.update()

        dev.toggled.connect(toggle_dev)
        return card

    def _copy_dev_log(self) -> None:
        text = DEV_LOG.read_text(encoding="utf-8") if DEV_LOG.exists() else ""
        if not text.strip():
            self._set_status(tr("Журнал пуст: включите режим разработчика и выполните перевод."))
            return
        QApplication.clipboard().setText(text)
        self._set_status(tr("Журнал скопирован."))

    def _clear_dev_log(self) -> None:
        try:
            DEV_LOG.unlink()
        except OSError:
            pass
        self._set_status(tr("Журнал очищен."))

    def _show_dev(self, text: str) -> None:
        if getattr(self, "dev_report", None) is not None:
            self.dev_report.setPlainText(text)
        dev_log(text)

    def compare_now(self) -> None:
        if self.region is None:
            self._set_status(tr("Область ещё не выделена."), True)
            return
        if self.busy:
            return
        self.busy = True
        self._set_status(tr("Сравниваю… это займёт несколько секунд"))
        hidden = self.overlay.isVisible() and not self.overlay.excluded
        if hidden:
            self.overlay.hide()

        def go():
            from . import main_window as _mw
            image, _k = _mw.grab_region(self.region)
            if hidden and not self.overlay.user_hidden:
                self.overlay.show()
            job = _CompareJob(self.compare_signals, self.pipeline, image)
            self.pool.start(job)

        QTimer.singleShot(120 if hidden else 0, self, go)

    def _on_compared(self, text: str) -> None:
        self.busy = False
        self._show_dev(text)
        self._set_status(text.split("\n")[-1])

    # ================================================================ изменение настроек
    def _save_and_reload(self) -> None:
        self.cfg.save()
        self.pipeline.reload()

    def _set(self, key: str, value) -> None:
        self.cfg[key] = value
        self._save_and_reload()
        if key == "auto_interval_ms" and self.auto_timer.isActive():
            self.auto_timer.start(int(value))
        if key in ("overlay_max_font_size", "overlay_opacity"):
            self.overlay.update()
        if key == "mini_collapse_delay" and self.mini is not None:
            self.mini.collapse_delay = float(value)
        self._refresh_status()

    def _set_key(self, translator: str, key: str, value: str) -> None:
        self.cfg["translators"].setdefault(translator, {})[key] = value
        self._save_and_reload()

    def _set_translator(self, name: str) -> None:
        self._set("translator", name)
        self._render_keys()
        self._refresh_auto_glossary()       # пополнение работает только с ИИ-переводчиками

    def _set_vision_mode(self, mode: str) -> None:
        self._set("vision_mode", mode)
        self._render_keys()

    def _set_source(self, lang: str) -> None:
        if lang == "auto":
            # язык найдётся при следующем переводе; до тех пор остаётся прежний
            self.cfg["auto_lang"] = True
            self.pipeline.reset_auto()
            self._save_and_reload()
            self.src_combo.setItemText(0, self._auto_title())
            self._refresh_auto_hint()
            return
        self.cfg["auto_lang"] = False
        self._apply_source(lang)
        self.src_combo.setItemText(0, self._auto_title())
        self._refresh_auto_hint()
        QTimer.singleShot(200, self, self.check_ocr_language)

    def _apply_source(self, lang: str) -> None:
        """Сменить язык оригинала (вручную или автоопределением) и всё, что от него зависит."""
        self.cfg["source_lang"] = lang
        # универсальный глоссарий меняем на подходящий (свои глоссарии не трогаем)
        cur = self.cfg.get("glossary") or ""
        if not cur or cur.startswith("universal_"):
            self.cfg["glossary"] = universal_for(GLOSSARY_DIR, lang)
            t = titles.load(self.cfg.get("active_title", ""))
            if t:
                t.glossary = self.cfg["glossary"]
                titles.save(t)
        self._save_and_reload()
        self._fill_titles()

    def _on_language_detected(self, lang: str) -> None:
        """Автоопределение нашло другой язык: запомнить его и показать в списке."""
        self._apply_source(lang)
        self.src_combo.setItemText(0, self._auto_title())

    def _set_target(self, lang: str) -> None:
        self._set("target_lang", lang)
        self._refresh_auto_glossary()       # глоссарий мог стать неподходящим (или снова подходящим)

    def _set_engine(self, engine: str) -> None:
        self._set("ocr_engine", engine)
        if getattr(self, "ocr_panel", None) is not None:
            self.ocr_panel.setVisible(engine == "onnx")
            self.ocr_panel.refresh()
        QTimer.singleShot(200, self, self.check_ocr_language)

    def _set_theme(self, mode: str) -> None:
        self.cfg["theme"] = mode
        self.cfg.save()
        theme.apply(QApplication.instance(), mode)
        QTimer.singleShot(0, self._rebuild)

    def _set_ui_lang(self, lang: str) -> None:
        if lang == self.cfg.get("ui_lang", "system"):
            return
        self.cfg["ui_lang"] = lang
        self.cfg.save()
        if i18n.resolve(lang) == i18n.english:
            return          # «как в системе» и так совпадает с текущим языком
        if QMessageBox.question(self, tr("Язык интерфейса"),
                                tr("Язык сменится после перезапуска программы. Перезапустить сейчас?"),
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                                ) == QMessageBox.StandardButton.Yes:
            self.restart_app()

    def _rebuild(self) -> None:
        pos = self.scroll.verticalScrollBar().value()
        self._build()
        self._refresh_status()
        QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(pos))

    def _set_hotkey(self, key: str, value: str) -> None:
        self.cfg["hotkeys"][key] = value
        self.cfg.save()
        self._start_hotkeys()
        self._refresh_status()

    def _set_mode(self, mode: str) -> None:
        self.cfg["translate_mode"] = mode
        self.cfg.save()
        if mode == "shot" and self.live_on:
            self.set_live(False)
        self._refresh_status()

    def _toggle_on_top(self, on: bool) -> None:
        self.cfg["always_on_top"] = on
        self.cfg.save()
        self._apply_on_top()
        self.show()

    def _apply_on_top(self) -> None:
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, bool(self.cfg.get("always_on_top", False)))
