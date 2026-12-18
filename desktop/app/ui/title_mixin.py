"""Карточка «Тайтл и глоссарий» и управление авто-глоссарием (миксин для MainWindow)."""

from __future__ import annotations

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QInputDialog, QMenu, QMessageBox, QWidget

from .. import i18n, languages, titles
from ..capture import Region
from ..config import GLOSSARY_DIR
from ..glossary import Glossary, list_glossaries, universal_for
from ..i18n import tr
from .glossary_editor import GlossaryEditor, new_glossary_file
from .widgets import Card, FlowLayout, Select, SwitchRow, caption, pill


class TitleMixin:
    """Управление тайтлами, глоссариями и авто-пополнением в главном окне."""

    def _build_title(self) -> Card:
        card = Card(tr("Тайтл"), tr("Контекст, глоссарий, область и языки — свои у каждой манхвы"), "book")
        self.title_combo = Select()
        self.title_combo.currentIndexChanged.connect(self._on_title_combo)
        card.add(self._labeled(tr("Активный тайтл"), self.title_combo))
        row = FlowLayout(8)
        host = QWidget()
        host.setLayout(row)
        manage = pill(tr("Управление"), "outline")
        manage.clicked.connect(lambda: self._title_menu(manage))
        new_t = pill(tr("Новый тайтл"), "tonal", "plus")
        new_t.clicked.connect(self.create_title)
        row.addWidget(manage)
        row.addWidget(new_t)
        card.add(host)

        self.gloss_combo = Select()
        self.gloss_combo.currentIndexChanged.connect(self._on_gloss_combo)
        card.add(self._labeled(tr("Глоссарий"), self.gloss_combo))
        grow = FlowLayout(8)
        ghost = QWidget()
        ghost.setLayout(grow)
        edit = pill(tr("Изменить"), "outline")
        edit.clicked.connect(self.edit_glossary)
        new_g = pill(tr("Новый"), "tonal", "plus")
        new_g.clicked.connect(self.new_glossary)
        auto_g = pill(tr("Авто-глоссарий"), "tonal", "bolt",
                      tr("Новый глоссарий, который ИИ-переводчик пополняет сам: имена и термины из переводов"))
        auto_g.clicked.connect(self.new_auto_glossary)
        folder = pill(tr("Папка"), "tonal", "folder", tr("Открыть папку с глоссариями"))
        folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(GLOSSARY_DIR))))
        for b in (edit, new_g, auto_g, folder):
            grow.addWidget(b)
        card.add(ghost)
        self.auto_gloss = SwitchRow(tr("Пополнять глоссарий сам"),
                                    tr("ИИ-переводчик добавляет новые имена и термины, повторы пропускаются"), False)
        self.auto_gloss.toggled.connect(self._set_glossary_auto)
        card.add(self.auto_gloss)
        self.auto_gloss_hint = caption("")
        card.add(self.auto_gloss_hint)
        sync_btn = pill(tr("Синхронизация с Android"), "tonal", "refresh",
                        tr("Объединить глоссарии, словарик и тайтлы по Wi-Fi или через файл"))
        sync_btn.clicked.connect(self.show_sync)
        card.add(sync_btn)
        self._fill_titles()
        return card

    # ---------------------------------------------------------------- авто-глоссарий
    def _current_glossary(self) -> Glossary | None:
        name = self.cfg.get("glossary") or ""
        if not name:
            return None
        try:
            return Glossary.load(GLOSSARY_DIR / name)
        except (OSError, ValueError):
            return None

    def _refresh_auto_glossary(self) -> None:
        """Переключатель «Пополнять сам» — по текущему глоссарию; подсказка — почему он недоступен."""
        if not hasattr(self, "auto_gloss"):
            return
        name = self.cfg.get("glossary") or ""
        g = self._current_glossary()
        universal = name.startswith("universal_")
        self.auto_gloss.switch.blockSignals(True)
        self.auto_gloss.switch.setChecked(bool(g and g.auto and not universal))
        self.auto_gloss.switch.blockSignals(False)
        self.auto_gloss.setEnabled(g is not None and not universal)
        from ..translators import TRANSLATORS
        llm = getattr(TRANSLATORS.get(self.cfg["translator"]), "uses_llm", False)
        if g is not None and not g.fits(self.cfg["target_lang"]):
            hint = tr("Этот глоссарий — для перевода на {0}, поэтому сейчас он не используется. Выберите другой "
                      "или создайте авто-глоссарий.", i18n.lower(languages.name_of(g.target_lang)))
        elif g is None:
            hint = tr("Выберите или создайте глоссарий — или нажмите «Авто-глоссарий».")
        elif universal:
            hint = tr("Встроенный универсальный глоссарий не пополняется — нажмите «Авто-глоссарий».")
        elif g.auto and not llm:
            hint = (tr("Пополнение работает только с ИИ-переводчиками (Gemini, Claude, OpenAI-совместимые). "
                       "С выбранным переводчиком глоссарий только используется."))
        elif g.auto:
            hint = (tr("Добавлено автоматически: {0}. Такие записи помечены в редакторе — проверьте их и "
                       "исправьте, если ИИ ошибся.", g.auto_count))
        else:
            hint = ""
        self.auto_gloss_hint.setText(hint)
        self.auto_gloss_hint.setVisible(bool(hint))

    def _set_glossary_auto(self, on: bool) -> None:
        g = self._current_glossary()
        if g is None or (self.cfg.get("glossary") or "").startswith("universal_"):
            self._refresh_auto_glossary()
            return
        g.auto = on
        try:
            g.save()
        except OSError as e:
            self._set_status(tr("Не удалось сохранить глоссарий: {0}", e), True)
        self.pipeline.reload()
        self._refresh_auto_glossary()

    def new_auto_glossary(self) -> None:
        """Новый пустой глоссарий, который пополняется сам; сразу выбирается для текущего тайтла."""
        t = titles.load(self.cfg.get("active_title", ""))
        path = new_glossary_file(self, self.cfg["source_lang"], default=t.name if t else "", auto=True,
                                 target_lang=self.cfg["target_lang"])
        if not path:
            return
        self.cfg["glossary"] = path.name
        if t:
            t.glossary = path.name
            titles.save(t)
        self._save_and_reload()
        self._fill_titles()
        from ..translators import TRANSLATORS
        llm = getattr(TRANSLATORS.get(self.cfg["translator"]), "uses_llm", False)
        self._set_status(tr("Авто-глоссарий создан: новые имена и термины будут добавляться при переводе.")
                         if llm else tr("Авто-глоссарий создан. Чтобы он пополнялся, выберите ИИ-переводчик "
                                        "(Gemini, Claude или OpenAI-совместимый)."), notify=True)

    def _fill_titles(self) -> None:
        self._filling = True
        self.title_combo.clear()
        self.title_combo.addItem(tr("Без тайтла — контекст только до выхода"), "")
        for t in titles.list_titles():
            self.title_combo.addItem(tr("{0} · {1} реплик", t.name, len(t.history)), t.id)
        idx = self.title_combo.findData(self.cfg.get("active_title", ""))
        if idx < 0:
            self.cfg["active_title"] = ""
            idx = 0
        self.title_combo.setCurrentIndex(idx)
        t = titles.load(self.cfg.get("active_title", ""))
        if t and t.glossary != self.cfg.get("glossary"):
            self.cfg["glossary"] = t.glossary
        self.gloss_combo.clear()
        self.gloss_combo.addItem(tr("Без глоссария"), "")
        for p in list_glossaries(GLOSSARY_DIR):
            try:
                g = Glossary.load(p)
                mark = tr(" · авто") if g.auto else ""
                self.gloss_combo.addItem(tr("{0} · {1} зап.{2}", g.title, len(g.entries), mark), p.name)
            except (OSError, ValueError):
                continue
        self.gloss_combo.setCurrentIndex(max(0, self.gloss_combo.findData(self.cfg.get("glossary", ""))))
        self._filling = False
        self._refresh_auto_glossary()

    def _on_title_combo(self, _i: int) -> None:
        if getattr(self, "_filling", False):
            return
        tid = self.title_combo.currentData() or ""
        self._switch_title(tid)

    def _switch_title(self, tid: str) -> None:
        """Сменить тайтл: уходящий запоминает свою область, режим и языки, выбранный — восстанавливает свои."""
        old = self.cfg.get("active_title", "")
        if old and old != tid:
            titles.remember(old, self.cfg)
        self.cfg["active_title"] = tid
        self.pipeline.reset_auto()      # у другого тайтла язык может быть другим
        t = titles.load(tid)
        changed = False
        if t:
            self.cfg["glossary"] = t.glossary
            changed = self._apply_profile(t.profile)
        self._save_and_reload()
        if changed:
            # области, режим и языки показаны в разных карточках — проще собрать окно заново
            QTimer.singleShot(0, self._rebuild)
        else:
            self._fill_titles()
        self._refresh_status()

    def _apply_profile(self, profile: dict) -> bool:
        """Восстановить область, режим и языки тайтла. Возвращает, поменялось ли что-нибудь."""
        diff = {k: v for k, v in (profile or {}).items() if self.cfg.get(k) != v}
        if not diff:
            return False
        live = self.live_on
        if live:
            self.set_live(False)
        for k, v in diff.items():
            self.cfg[k] = v
        if "last_region" in diff:
            self.region = Region.from_dict(self.cfg.get("last_region"))
            self.overlay.clear()
            self.shown_result = None
            if self.region:
                self.overlay.place(self.region)
            self._last_thumb = None
        if live and self.cfg.get("translate_mode") == "live" and self.region:
            self.set_live(True)
        self._sync_mini()
        return True

    def _on_gloss_combo(self, _i: int) -> None:
        if getattr(self, "_filling", False):
            return
        self.cfg["glossary"] = self.gloss_combo.currentData() or ""
        t = titles.load(self.cfg.get("active_title", ""))
        if t:
            t.glossary = self.cfg["glossary"]
            titles.save(t)
        self._save_and_reload()
        self._refresh_auto_glossary()

    def _title_menu(self, anchor: QWidget) -> None:
        t = titles.load(self.cfg.get("active_title", ""))
        m = QMenu(self)
        if t is None:
            m.addAction(tr("Создать тайтл"), self.create_title)
            m.addAction(tr("Очистить контекст"), self.reset_session)
        else:
            m.addAction(tr("Переименовать"), self.rename_title)
            m.addAction(tr("Очистить контекст"), self.reset_session)
            m.addSeparator()
            m.addAction(tr("Удалить тайтл"), self.delete_title)
        m.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def create_title(self) -> None:
        name, ok = QInputDialog.getText(self, tr("Новый тайтл"), tr("Название тайтла:"))
        if not ok or not name.strip():
            return
        old = self.cfg.get("active_title", "")
        if old:
            titles.remember(old, self.cfg)      # прежний тайтл запоминает свою область, режим и языки
        t = titles.create(name, universal_for(GLOSSARY_DIR, self.cfg["source_lang"]))
        self.cfg["active_title"] = t.id
        self.cfg["glossary"] = t.glossary
        self._save_and_reload()
        self._fill_titles()
        self._set_status(tr("Тайтл «{0}» создан. Контекст будет сохраняться между запусками.", t.name))

    def rename_title(self) -> None:
        t = titles.load(self.cfg.get("active_title", ""))
        if not t:
            return
        name, ok = QInputDialog.getText(self, tr("Переименовать"), tr("Название тайтла:"), text=t.name)
        if ok and name.strip():
            t.name = name.strip()
            titles.save(t)
            self._fill_titles()

    def delete_title(self) -> None:
        t = titles.load(self.cfg.get("active_title", ""))
        if not t:
            return
        if QMessageBox.question(self, tr("Удалить тайтл?"),
                                tr("Сохранённые реплики и кэш переводов «{0}» будут удалены. Глоссарий останется.",
                                   t.name)) != QMessageBox.StandardButton.Yes:
            return
        titles.delete(t.id)
        self.cfg["active_title"] = ""
        self._save_and_reload()
        self._fill_titles()

    def edit_glossary(self) -> None:
        name = self.cfg.get("glossary") or ""
        if not name:
            self.new_glossary()
            return
        GlossaryEditor(GLOSSARY_DIR / name, self).exec()
        self._fill_titles()
        self.pipeline.reload()

    def new_glossary(self) -> None:
        path = new_glossary_file(self, self.cfg["source_lang"])
        if path:
            self.cfg["glossary"] = path.name
            t = titles.load(self.cfg.get("active_title", ""))
            if t:
                t.glossary = path.name
                titles.save(t)
            self._save_and_reload()
            GlossaryEditor(path, self).exec()
            self._fill_titles()
