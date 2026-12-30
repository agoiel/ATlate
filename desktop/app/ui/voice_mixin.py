"""Вкладка «Голос в чат» и словарь для чата (миксин для MainWindow)."""

from __future__ import annotations

import html

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from .. import i18n, languages, voice
from ..config import GLOSSARY_DIR
from ..glossary import Glossary, list_glossaries
from ..hotkeys import pretty
from ..i18n import tr
from . import theme
from .glossary_editor import GlossaryEditor, new_glossary_file
from .voice_chat import ModelDownload
from .widgets import (Card, Columns, Dropdown, Field, FlowLayout, ResponsiveRow, Select, SwitchRow,
                      caption, pill, relayout, set_pill)


class VoiceMixin:
    """Интерфейс и обработчики функции «Голос в чат» в главном окне."""

    def _switch_key(self) -> str:
        return "voice" if self.cfg.get("ui_page") == "voice" else self.cfg.get("translate_mode", "shot")

    def _on_mode_switch(self, key: str) -> None:
        """Вкладки в шапке: «Скриншот» и «Live» — режимы экранного переводчика, «Голос» — своя страница."""
        if key == "voice":
            self._set_page("voice")
            return
        if self.cfg.get("ui_page") == "voice":
            self._set_page("screen")
        self._set_mode(key)

    def _set_page(self, page: str) -> None:
        if self.cfg.get("ui_page") != page:
            self.cfg["ui_page"] = page
            self.cfg.save()
        self._show_page()
        self._refresh_status()

    def _show_page(self) -> None:
        """Показать страницу выбранной вкладки: настройки экранного переводчика или голоса."""
        voice_on = self.cfg.get("ui_page") == "voice"
        self.screen_page.setVisible(not voice_on)
        self.voice_page.setVisible(voice_on)
        self.screen_actions.setVisible(not voice_on)
        self.voice_actions.setVisible(voice_on)
        if voice_on:
            self._refresh_voice()
        relayout(self.voice_page if voice_on else self.screen_page)

    def _refresh_voice_hero(self) -> None:
        """Шапка на вкладке «Голос»: состояние, кнопки и подсказка."""
        c = self.cfg
        key = c["hotkeys"].get("voice", "")
        on = bool(c.get("voice_enabled"))
        name = voice.effective_model(c)
        langs = voice.model_langs(c)
        ready = voice.model_ready(name, langs) if name == "tinyasr" else voice.model_ready(name)
        if not voice.available():
            self.chip.set(False, tr("Распознавания речи нет в этой сборке"))
        elif not ready:
            self.chip.set(False, tr("Голос в чат · модель распознавания не скачана"))
        elif on and key:
            self.chip.set(True, tr("Голос в чат включён · {0}", pretty(key)))
        elif on:
            self.chip.set(True, tr("Голос в чат включён · без клавиши"))
        else:
            self.chip.set(False, tr("Голос в чат выключен"))
        state = self.voice.state
        set_pill(self.btn_say, tr("Остановить") if state == "listening" else
                 tr("Распознаю…") if state == "busy" else tr("Сказать фразу"), "hero",
                 "stop" if state == "listening" else "mic")
        self.btn_say.setEnabled(state != "busy" and voice.available())
        set_pill(self.btn_voice_on, tr("Выключить клавишу") if on else tr("Включить клавишу"), "heroOutline", "power")
        self.btn_voice_on.setToolTip(tr("Клавиша {0} работает поверх игры, даже когда окно свёрнуто", pretty(key))
                                     if key else tr("Задайте клавишу в карточке «Голос в чат»"))
        self.btn_voice_on.setEnabled(voice.available())
        self.btn_voice_again.setEnabled(self.voice.last is not None)
        if not on:
            hint = tr("Нажмите «Включить клавишу», чтобы говорить прямо из игры. «Сказать фразу» работает и без неё.")
        elif key:
            hint = tr("Удерживайте {0} и говорите — отпустите, когда закончите. Или нажмите {0} один раз: запись "
                      "остановится сама, когда вы замолчите. Перевод сразу окажется в буфере обмена — вставьте его в "
                      "чат: Ctrl+V.", pretty(key))
        else:
            hint = tr("Задайте клавишу в карточке «Голос в чат» — без неё работает только кнопка «Сказать фразу».")
        self.hint.setText(hint)

    def _toggle_voice(self) -> None:
        on = not self.cfg.get("voice_enabled")
        self.cfg["voice_enabled"] = on
        self.cfg.save()
        if on:
            self.voice.preload()
        else:
            self.voice.shutdown()       # освободить память, занятую моделью
        self._start_hotkeys()
        self._refresh_voice()

    def _copy_voice_again(self) -> None:
        if self.voice.last is not None:
            QApplication.clipboard().setText(self.voice.last.text)
            self._set_status(tr("Снова в буфере обмена: {0}", self.voice.last.text))

    def _build_voice_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("transparent")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        self.voice_tor_note = self.voice_model_note = self.voice_dl_btn = self.voice_gloss_combo = None
        self.voice_gloss_note = self.voice_recent = None
        if not voice.available():
            card = Card(tr("Голос в чат"), tr("Скажите фразу — перевод сразу окажется в буфере обмена для чата игры"),
                        "mic")
            card.add(caption(tr("В этой сборке нет распознавания речи. Если программа запущена из исходников, "
                                "установите пакеты: pip install faster-whisper sounddevice")))
            lay.addWidget(card)
            return page
        lay.addWidget(Columns([self._build_voice_main(), self._build_voice_speech(), self._build_voice_glossary(),
                               self._build_voice_recent()]))
        return page

    def _build_voice_main(self) -> Card:
        c = self.cfg
        card = Card(tr("Голос в чат"), tr("Скажите фразу — перевод сразу окажется в буфере обмена для чата игры"), "mic")
        langs = [(k, v["name"]) for k, v in languages.voice_languages().items()]
        mine = self._combo(langs, voice.my_language(c), lambda v: self._set_voice("voice_my_lang", v, refill=True))
        chat = self._combo(langs, voice.chat_language(c), lambda v: self._set_voice("voice_chat_lang", v))
        arrow = QLabel()
        arrow.setPixmap(theme.pixmap("arrow", theme.palette().primary, 20))
        card.add(ResponsiveRow(self._labeled(tr("Я говорю на"), mine), arrow,
                               self._labeled(tr("Перевод в чат на"), chat), anchor=mine.header))
        hk = Field(tr("Клавиша"), c["hotkeys"].get("voice", ""), "<alt>+v")
        hk.edited.connect(self._set_voice_hotkey)
        card.add(hk)
        self.voice_tor_note = caption("")
        card.add(self.voice_tor_note)
        return card

    def _build_voice_speech(self) -> Card:
        c = self.cfg
        card = Card(tr("Распознавание речи"), tr("Прямо на компьютере, без интернета"), "tune")
        opts = []
        if voice.tinyasr_available():
            opts.append(("tinyasr", tr("TinyASR (Telegram) · ~{0} МБ", voice.model_mb("tinyasr", voice.model_langs(c))),
                         tr("Рекомендуется: быстрее и точнее на русском, меньше памяти"), ""))
        if voice.whisper_available():
            opts.append(("base", tr("Быстрое · {0} МБ", voice.MODELS["base"]["mb"]),
                         tr("Фраза распознаётся за 1–2 секунды"), ""))
            opts.append(("small", tr("Точное · {0} МБ", voice.MODELS["small"]["mb"]),
                         tr("Лучше понимает быструю и невнятную речь, но в 2–3 раза дольше"), ""))
        model = Dropdown(tr("Модель"), opts, voice.effective_model(c))
        model.changed.connect(self._set_voice_model)
        card.add(model)
        self.voice_model_note = caption("")
        card.add(self.voice_model_note)
        self.voice_dl_btn = pill(tr("Скачать модель"), "primary", "download")
        self.voice_dl_btn.clicked.connect(self._voice_download)
        row = QHBoxLayout()
        row.addWidget(self.voice_dl_btn)
        row.addStretch(1)
        card.add(row)
        mics = voice.input_devices()
        cur = c.get("voice_mic", "")
        items = [("", tr("Как в системе"))] + [(m, m) for m in mics]
        if cur and cur not in mics:
            items.append((cur, tr("{0} (не подключён)", cur)))
        mic = self._combo(items, cur, lambda v: self._set_voice("voice_mic", v))
        card.add(self._labeled(tr("Микрофон"), mic))
        snd = SwitchRow(tr("Звуковые сигналы"), tr("Короткий звук, когда программа начала слушать и когда перевод "
                                                   "готов: в полноэкранной игре окна не видно"),
                        bool(c.get("voice_sounds", True)))
        snd.toggled.connect(lambda v: self._set_voice("voice_sounds", v))
        card.add(snd)
        card.add(caption(tr("Голос никуда не отправляется: в интернет уходит только распознанный текст — переводчику. "
                            "Сама программа в чат ничего не вставляет и клавиш не нажимает.")))
        return card

    def _build_voice_glossary(self) -> Card:
        card = Card(tr("Словарь для чата"), tr("Игровые слова, герои, ники — как сказать и как написать"), "book")
        self.voice_gloss_combo = Select()
        self.voice_gloss_combo.currentIndexChanged.connect(self._on_voice_gloss_combo)
        card.add(self._labeled(tr("Словарь"), self.voice_gloss_combo))
        row = FlowLayout(8)
        host = QWidget()
        host.setLayout(row)
        edit = pill(tr("Изменить"), "outline")
        edit.clicked.connect(self._edit_voice_glossary)
        new = pill(tr("Новый"), "tonal", "plus", tr("Новый словарь для игры: с вашего языка на язык чата"))
        new.clicked.connect(self._new_voice_glossary)
        folder = pill(tr("Папка"), "tonal", "folder", tr("Открыть папку с глоссариями"))
        folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(GLOSSARY_DIR))))
        for b in (edit, new, folder):
            row.addWidget(b)
        card.add(host)
        self.voice_gloss_note = caption("")
        card.add(self.voice_gloss_note)
        card.add(caption(tr("Слова из словаря распознаются в речи увереннее и попадают в перевод так, как записаны: "
                            "«го на мид» → «go mid». Склонения находятся сами: «катку», «мидом». Словари — те же "
                            "глоссарии, что у тайтлов; здесь видны те, что с вашего языка.")))
        self._fill_voice_glossaries()
        return card

    def _build_voice_recent(self) -> Card:
        card = Card(tr("Последние фразы"), tr("Щёлкните перевод, чтобы снова положить его в буфер"), "list")
        self.voice_recent = QLabel()
        self.voice_recent.setWordWrap(True)
        self.voice_recent.setTextFormat(Qt.TextFormat.RichText)
        self.voice_recent.linkActivated.connect(self._copy_recent)
        card.add(self.voice_recent)
        return card

    # ------------------------------------------------------------ словарь для чата
    def _fill_voice_glossaries(self) -> None:
        """Словари с моего языка (и выбранный, даже если он к языкам не подходит — чтобы было видно, что выбрано)."""
        if self.voice_gloss_combo is None:
            return
        mine = voice.my_language(self.cfg)
        cur = self.cfg.get("voice_glossary") or ""
        self._filling_voice = True
        self.voice_gloss_combo.clear()
        self.voice_gloss_combo.addItem(tr("Без словаря"), "")
        for path in list_glossaries(GLOSSARY_DIR):
            try:
                g = Glossary.load(path)
            except (OSError, ValueError):
                continue
            mine_ok = not g.source_lang or languages.whisper_code(g.source_lang) == languages.whisper_code(mine)
            if mine_ok or path.name == cur:
                self.voice_gloss_combo.addItem(tr("{0} · слов: {1}", g.title, len(g.entries)), path.name)
        self.voice_gloss_combo.setCurrentIndex(max(0, self.voice_gloss_combo.findData(cur)))
        self._filling_voice = False

    def _on_voice_gloss_combo(self, _i: int) -> None:
        if getattr(self, "_filling_voice", False):
            return
        self._set_voice("voice_glossary", self.voice_gloss_combo.currentData() or "")

    def _edit_voice_glossary(self) -> None:
        name = self.cfg.get("voice_glossary") or ""
        if not name or not (GLOSSARY_DIR / name).exists():
            self._new_voice_glossary()
            return
        GlossaryEditor(GLOSSARY_DIR / name, self).exec()
        self._fill_voice_glossaries()
        self._refresh_voice()

    def _new_voice_glossary(self) -> None:
        c = self.cfg
        path = new_glossary_file(self, voice.my_language(c), tr("Игра"), target_lang=voice.chat_language(c))
        if path:
            self.cfg["voice_glossary"] = path.name
            self.cfg.save()
            GlossaryEditor(path, self).exec()
            self._fill_voice_glossaries()
            self._refresh_voice()

    def _voice_glossary_text(self) -> str:
        c = self.cfg
        name = c.get("voice_glossary") or ""
        if not name:
            return tr("Без словаря игровые слова переводятся как получится.")
        try:
            g = Glossary.load(GLOSSARY_DIR / name)
        except (OSError, ValueError):
            return tr("Словарь не найден — выберите другой.")
        mine, chat = voice.my_language(c), voice.chat_language(c)
        if not voice.glossary_fits(g, mine, chat):
            return tr("Этот словарь — с языка «{0}» на «{1}», а сейчас выбраны другие языки, поэтому он не используется.",
                      i18n.lower(languages.name_of(g.source_lang) or "?"),
                      i18n.lower(languages.name_of(g.target_lang) or "?"))
        return tr("Используется: слов {0}.", len(g.entries))

    def _copy_recent(self, href: str) -> None:
        try:
            phrase = list(self.voice.recent)[int(href)]
        except (ValueError, IndexError):
            return
        QApplication.clipboard().setText(phrase.text)
        self._set_status(tr("Снова в буфере обмена: {0}", phrase.text))

    # ------------------------------------------------------------ настройки
    def _set_voice(self, key: str, value, refill: bool = False) -> None:
        self.cfg[key] = value
        self.cfg.save()
        if refill:
            self._fill_voice_glossaries()
        if key in ("voice_my_lang", "voice_chat_lang") and voice.effective_model(self.cfg) == "tinyasr":
            self.voice.preload()
        self._refresh_voice()

    def _set_voice_hotkey(self, value: str) -> None:
        self.cfg["hotkeys"]["voice"] = value
        self.cfg.save()
        self._start_hotkeys()
        self._refresh_voice()

    def _set_voice_model(self, name: str) -> None:
        if self._voice_dl is not None and self._voice_dl.running:
            self._voice_dl.cancel()
        self.voice.recognizer.unload()
        self._set_voice("voice_model", name)
        self.voice.preload()

    def _refresh_voice(self) -> None:
        """Карточки вкладки «Голос» и шапка — по текущему состоянию."""
        if self.cfg.get("ui_page") == "voice" and hasattr(self, "chip"):
            self._refresh_voice_hero()
        if self.voice_model_note is None:
            return
        c = self.cfg
        mine, chat = voice.my_language(c), voice.chat_language(c)
        from ..translators import TRANSLATORS
        tor = TRANSLATORS.get(c.get("translator", ""))
        note = tr("Переводит: {0}. Переводчик выбирается на вкладке «Скриншот» или «Live».",
                  tor.title if tor is not None else c.get("translator", ""))
        if languages.whisper_code(mine) == languages.whisper_code(chat):
            note += " " + tr("Сейчас языки совпадают — фраза будет копироваться без перевода.")
        self.voice_tor_note.setText(note)
        name = voice.effective_model(c)
        langs = (mine, chat)
        mb = voice.model_mb(name, langs)
        missing_mb = voice.model_mb(name, langs, missing_only=True) if name == "tinyasr" else mb
        ready = voice.model_ready(name, langs) if name == "tinyasr" else voice.model_ready(name)
        dl = self._voice_dl if self._voice_dl is not None and self._voice_dl.running else None
        if dl is not None:
            self.voice_model_note.setText(tr("Скачивание модели… {0} %", self._voice_pct))
            set_pill(self.voice_dl_btn, tr("Отменить"), "outline", "stop")
            self.voice_dl_btn.setVisible(True)
        elif ready:
            if name == "tinyasr":
                self.voice_model_note.setText(tr("Модель для выбранных языков скачана — можно пользоваться."))
            else:
                self.voice_model_note.setText(tr("Модель скачана ({0} МБ) — можно пользоваться.", mb))
            self.voice_dl_btn.setVisible(False)
        else:
            if name == "tinyasr" and missing_mb < mb:
                self.voice_model_note.setText(tr("Для выбранных языков нужно докачать пакет: ~{0} МБ.", missing_mb))
            else:
                self.voice_model_note.setText(tr("Модель распознавания скачивается один раз: {0} МБ.", missing_mb))
            set_pill(self.voice_dl_btn, tr("Скачать модель"), "primary", "download")
            self.voice_dl_btn.setVisible(True)
        self.voice_gloss_note.setText(self._voice_glossary_text())
        recent = list(self.voice.recent)
        if recent:
            pal = theme.palette()
            rows = []
            for i, ph in enumerate(recent):
                said = f"<br><span style='color:{pal.text2}'>{html.escape(ph.heard)}</span>" if ph.translated else ""
                link = (f"<a href='{i}' style='color:{pal.primary}; text-decoration:none; font-weight:600'>"
                        f"{html.escape(ph.text)}</a>")
                rows.append(f"<p style='margin:0 0 8px 0'>{link}{said}</p>")
            self.voice_recent.setText("".join(rows))
        else:
            self.voice_recent.setText(tr("Пока пусто: нажмите «Сказать фразу» или клавишу голоса."))
        relayout(self.voice_recent)

    def _voice_download(self) -> None:
        if self._voice_dl is not None and self._voice_dl.running:
            self._voice_dl.cancel()
            return
        dl = ModelDownload(voice.effective_model(self.cfg), self, langs=voice.model_langs(self.cfg))
        dl.progress.connect(self._on_voice_progress)
        dl.done.connect(self._on_voice_downloaded)
        dl.failed.connect(lambda msg: (self._set_status(msg, True), self._refresh_voice()))
        self._voice_dl, self._voice_pct = dl, 0
        dl.start()
        self._refresh_voice()

    def _on_voice_progress(self, done: int, total: int) -> None:
        pct = int(done * 100 / total) if total else 0
        if pct != self._voice_pct:
            self._voice_pct = pct
            self._refresh_voice()

    def _on_voice_downloaded(self) -> None:
        self._set_status(tr("Модель распознавания скачана — «Голос в чат» готов."), notify=True)
        self._refresh_voice()
        self.voice.preload()

    def _on_voice_done(self, phrase) -> None:
        if phrase.translated:
            self._set_status(tr("Перевод в буфере обмена: {0}", phrase.text))
        else:
            self._set_status(tr("Сказано на языке чата — скопировано без перевода: {0}", phrase.text))
        self._refresh_voice()

    def _on_voice_failed(self, message: str) -> None:
        self._set_status(message, True)
