"""Захват экрана, Live-режим, компактная панель, горячие клавиши, диалоги и установка OCR (миксин)."""

from __future__ import annotations

import sys
import threading

import numpy as np
from PIL import Image
from PySide6.QtCore import QRect, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from .. import i18n, languages, single, titles, voice
from ..capture import Region, find_screen, gray_thumb, qimage_to_pil
from ..config import DATA_ROOT, ROOT
from ..hotkeys import Hotkeys
from ..i18n import tr
from ..models import PageResult
from .main_dialogs import HelpDialog, ResultDialog
from .main_jobs import _Job
from .mini import MiniPanel
from .selector import SelectionWindow
from .widgets import set_pill


class CaptureMixin:
    """Миксин с логикой захвата, перевода, Live, мини-панели и установки Windows OCR для MainWindow."""

    # ================================================================ компактный режим
    @property
    def in_mini(self) -> bool:
        return self.mini is not None and self.mini.isVisible()

    def _mini_state(self) -> dict:
        return {
            "live_mode": self.cfg.get("translate_mode", "shot") == "live",
            "live_on": self.live_on,
            "busy": self.busy,
            "has_region": self.region is not None,
            # по выбору пользователя, а не по видимости окна: перед снимком экрана оно на миг прячется
            "overlay_visible": not self.overlay.user_hidden and self.shown_result is not None,
            "zone_visible": self.overlay.show_frame,
            "can_copy": bool(self.shown_result is not None and self.shown_result.translations()),
        }

    def _sync_mini(self) -> None:
        if self.in_mini:
            self.mini.refresh()

    def enter_mini(self) -> None:
        """Спрятать большое окно и оставить маленькую панель поверх экрана."""
        if self.mini is None:
            self.mini = MiniPanel(self._mini_state, float(self.cfg.get("mini_collapse_delay", 5)))
            self.mini.triggered.connect(self._mini_action)
            self.mini.moved.connect(self._mini_moved)
        self.mini.collapse_delay = float(self.cfg.get("mini_collapse_delay", 5))
        self.mini.place(self.cfg.get("mini_pos"))
        self.mini.show()
        self.mini.refresh()
        self.hide()
        if not self.cfg.get("mini_mode"):
            self.cfg["mini_mode"] = True
            self.cfg.save()

    def exit_mini(self) -> None:
        if self.mini is not None:
            self.mini.hide()
        if self.cfg.get("mini_mode"):
            self.cfg["mini_mode"] = False
            self.cfg.save()
        self.show()
        self.raise_()
        self.activateWindow()

    def _mini_moved(self, x: int, y: int) -> None:
        self.cfg["mini_pos"] = [x, y]
        self.cfg.save()

    def _mini_action(self, key: str) -> None:
        if key == "main":
            self._main_action()
        elif key == "retranslate":
            self.retranslate_now()
        elif key == "mode":
            self._set_mode("shot" if self.cfg.get("translate_mode") == "live" else "live")
        elif key == "toggle":
            self.toggle_overlay()
        elif key == "zone_new":
            self.start_selection()
        elif key == "zone_show":
            self.show_zone(hold=True)
        elif key == "zone_hide":
            self._hide_zone()
        elif key == "copy":
            self.copy_translation()
        elif key == "full":
            self.exit_mini()
        elif key == "quit":
            self.close()
        self._sync_mini()

    def _mini_in_shot(self) -> bool:
        """Попадёт ли панель в снимок области (если Windows не умеет скрывать окно от снимков)."""
        if not self.in_mini or self.region is None:
            return False
        geo = find_screen(self.region.screen).geometry()
        zone = QRect(geo.x() + self.region.x, geo.y() + self.region.y, self.region.w, self.region.h)
        return not self.mini.excluded and self.mini.visible_rect().intersects(zone)

    def _mini_hide_for_shot(self, hide: bool) -> None:
        self.mini.setWindowOpacity(0.0 if hide else 1.0)

    # ================================================================ горячие клавиши
    def _start_hotkeys(self) -> None:
        """Глобальные сочетания (работают при любой раскладке — см. app/hotkeys.py)."""
        self._stop_hotkeys()
        mapping = {}
        for action, combo in self.cfg["hotkeys"].items():
            if action == "voice" and not (self.cfg.get("voice_enabled") and voice.available()):
                continue
            if combo:
                mapping[combo] = (lambda a=action: self.bridge.fired.emit(a))
        if not mapping:
            return
        self._hotkeys = Hotkeys()
        try:
            errors = self._hotkeys.start(mapping)
        except Exception as e:  # noqa: BLE001
            errors = [str(e)]
        if errors:
            self._set_status(tr("Горячие клавиши: ") + "; ".join(errors), True)

    def _stop_hotkeys(self) -> None:
        if self._hotkeys is not None:
            try:
                self._hotkeys.stop()
            except Exception:  # noqa: BLE001
                pass
            self._hotkeys = None

    def _on_hotkey(self, action: str) -> None:
        if action == "select":
            self.start_selection()
        elif action == "translate":
            self.translate_now()
        elif action == "toggle":
            self.toggle_overlay()
        elif action == "auto":
            if self.cfg.get("translate_mode") != "live":
                self._set_mode("live")
            self.set_live(not self.live_on)
        elif action == "mini":
            if self.in_mini:
                self.exit_mini()
            else:
                self.enter_mini()
        elif action == "copy":
            self.copy_translation()
        elif action == "voice":
            self.voice.press(self.cfg["hotkeys"].get("voice", ""))

    def _main_action(self) -> None:
        if self.cfg.get("translate_mode") == "live":
            self.set_live(not self.live_on)
        else:
            self.translate_now()

    # ================================================================ выделение и зона
    def start_selection(self) -> None:
        if self.selector is not None:
            return
        if self.in_mini:
            self.mini.collapse()        # раскрытая панель мешала бы выделять
        was_visible = self.overlay.isVisible()
        self.overlay.hide()
        self.selector = SelectionWindow(bool(self.cfg.get("full_width_select", False)))
        self.selector.selected.connect(self._on_selected)
        self.selector.cancelled.connect(lambda: self._on_selection_end(was_visible))
        self.selector.start()

    def _on_selection_end(self, restore_overlay: bool) -> None:
        self.selector = None
        if restore_overlay and not self.overlay.user_hidden:
            self.overlay.show()

    def _on_selected(self, region: Region) -> None:
        self.selector = None
        self.region = region
        self.cfg["last_region"] = region.to_dict()
        self.cfg.save()
        self.overlay.clear()
        self.overlay.place(region)
        self.pipeline.reset_auto()      # в новой области язык может быть другим
        self._last_thumb = None
        self._refresh_status()
        if self.cfg.get("translate_mode") == "live":
            self.set_live(True)
        else:
            QTimer.singleShot(50, self.translate_now)

    def show_zone(self, hold: bool = False) -> None:
        """Показать рамку зоны: на пару секунд или (hold) пока её не скроют."""
        if not self.region:
            self._set_status(tr("Область ещё не выделена."), True)
            return
        self.overlay.place(self.region)
        self.overlay.show_frame = True
        self.overlay.user_hidden = False
        self._sync_hide_button()
        self.words.sync()
        self.overlay.show()
        self.overlay.update()
        if hold:
            self.zone_timer.stop()
        else:
            self.zone_timer.start(2500)
        self._sync_mini()

    def _hide_zone(self) -> None:
        self.zone_timer.stop()
        self.overlay.show_frame = False
        self.overlay.update()
        self._sync_mini()

    # ================================================================ перевод
    def retranslate_now(self) -> None:
        """Распознать и перевести текущую область заново, минуя кэш (работает и в Live)."""
        self.translate_now(force=True)

    def translate_now(self, force: bool = False) -> None:
        if self.region is None:
            self.start_selection()
            return
        if self.busy:
            return
        if self.overlay.user_hidden:
            # перевод скрыли, а теперь просят перевести — значит, хотят его увидеть
            self.overlay.user_hidden = False
            self._sync_hide_button()
            self.words.sync()
        if force:
            self.words.dismiss()
        # Если окно перевода (или компактная панель) не скрыто от снимков — прячем на время снимка
        hide_overlay = self.overlay.isVisible() and not self.overlay.excluded
        hide_mini = self._mini_in_shot()
        if hide_overlay or hide_mini:
            if hide_overlay:
                self.overlay.hide()
            if hide_mini:
                self._mini_hide_for_shot(True)
            # привязан к окну: закроют окно в эти 120 мс — снимок просто не делается
            QTimer.singleShot(120, self, lambda: self._grab_and_run(hide_overlay, hide_mini, force=force))
        else:
            self._grab_and_run(False, False, force=force)

    def _grab_and_run(self, restore: bool, restore_mini: bool = False, force: bool = False) -> None:
        from . import main_window as _mw
        image, k = _mw.grab_region(self.region)
        if restore and not self.overlay.user_hidden:
            self.overlay.show()
        if restore_mini and self.mini is not None:
            self._mini_hide_for_shot(False)
        if force and self.live_on:
            # Фиксируем текущий кадр, чтобы таймер Live не перерисовал свежий повтор до сдвига страницы
            self._dirty = False
            if image is not None:
                w, h = 64, max(1, int(64 * image.height / max(1, image.width)))
                self._last_thumb = np.asarray(image.convert("L").resize((w, h)), dtype=np.int16)
        if force:
            self._run(image, k, force=True)
        else:
            self._run(image, k)

    def _run(self, image: Image.Image, k: float, token=None, live: bool = False, force: bool = False) -> None:
        self._set_busy(True)
        self._token += 1
        self._set_status(tr("Распознаю и перевожу…"))
        self.pool.start(_Job(self.job_signals, self.pipeline, image, k,
                             token if token is not None else self._token, live, force=force))

    def _handle_done(self, result: PageResult, k: float, token) -> None:
        self._on_done(result, k, token)

    def _handle_failed(self, tb: str) -> None:
        self._on_failed(tb)

    def _on_done(self, result: PageResult, k: float, token) -> None:
        if token is not None and token != "file" and token != self._token:
            return
        self._set_busy(False)
        if result.detected_lang:
            self._on_language_detected(result.detected_lang)
        self._remember(result)
        if token == "file":
            self._report(result)
            self._show_file_result(result)
            return
        mode = self.cfg["display_mode"]
        self.shown_result = result
        self.shown_k = k
        if mode in ("overlay", "both") and self.region:
            self.overlay.set_result(result, k)
        if mode in ("list", "both"):
            self.list_window.set_result(result)
            if not self.list_window.isVisible():
                self.list_window.show()
        self.words.sync()
        self._report(result)
        self._fill_titles_counts()
        self._sync_mini()

    def _fill_titles_counts(self) -> None:
        """Обновить число сохранённых реплик у активного тайтла."""
        t = titles.load(self.cfg.get("active_title", ""))
        i = self.title_combo.currentIndex()
        if t and i > 0:
            self.title_combo.setItemText(i, tr("{0} · {1} реплик", t.name, len(t.history)))

    def _on_failed(self, tb: str) -> None:
        self._set_busy(False)
        self._set_status(tr("Непредвиденная ошибка, подробности в error.log"), True)
        try:
            (DATA_ROOT / "error.log").write_text(tb, encoding="utf-8")
        except OSError:
            pass

    def _report(self, result: PageResult) -> None:
        if self.cfg.get("dev_mode") and result.debug is not None:
            self._show_dev(result.debug.report())
        if result.missing_ocr_lang:
            self._set_status(result.error.split("\n")[0], True)
            self.offer_ocr_install(result.missing_ocr_lang, force=True)
            return
        if result.error:
            if "\n" in result.error:
                QMessageBox.warning(self, "ATlate", result.error)
            self._set_status(result.error.split("\n")[0], True)
            return
        n = sum(1 for b in result.bubbles if b.translation)
        parts = [tr("Переведено облаков: {0}", n)]
        if result.detected_lang:
            parts.append(tr("язык: ") + i18n.lower(languages.src(result.detected_lang)["name"].split(" (")[0]))
        if result.source_detected:
            parts.append(tr("язык определил переводчик: ") + i18n.lower(languages.name_of(result.source_detected)))
        if result.fallback:
            parts.append(result.fallback)
        if result.glossary_added:
            parts.append(tr("в глоссарий добавлено: {0}", result.glossary_added))
            self._fill_titles()         # число записей в списке глоссариев
        # технические подробности — только в режиме разработчика
        if self.cfg.get("dev_mode") and result.debug is not None:
            parts.append(result.debug.summary())
        if not result.bubbles:
            parts = [tr("Текст не найден. Попробуйте режим распознавания «Тщательный» или «Максимальный».")]
        self._set_status(" · ".join(parts), notify=not result.bubbles)

    # ================================================================ режим Live
    def set_live(self, on: bool) -> None:
        if on and self.region is None:
            self.start_selection()
            return
        self.live_on = on
        if on:
            self._last_thumb = None
            self._dirty = True
            self.auto_timer.start(int(self.cfg["auto_interval_ms"]))
            self._set_status(tr("Live: перевожу, когда страница перестаёт двигаться."))
        else:
            self.auto_timer.stop()
            self._set_status(tr("Live на паузе."))
        self._refresh_status()

    def _auto_tick(self) -> None:
        if self.busy or self.region is None or self.selector is not None:
            return
        hidden = False
        hidden_mini = self._mini_in_shot()
        if hidden_mini:
            self._mini_hide_for_shot(True)
        if self.overlay.isVisible() and not self.overlay.excluded:
            # Без скрытия от снимков приходится прятать окно — будет лёгкое мигание
            self.overlay.hide()
            hidden = True
        if hidden or hidden_mini:
            QApplication.processEvents()
        # кадр остаётся в виде QImage: пока страница движется, полная картинка не нужна —
        # раньше каждый кадр Live целиком переводился в PIL, хотя сравнивалась только маленькая копия
        from . import main_window as _mw
        frame, k = _mw.grab_region_raw(self.region)
        if hidden and not self.overlay.user_hidden:
            self.overlay.show()
        if hidden_mini:
            self._mini_hide_for_shot(False)
        thumb = gray_thumb(frame)
        changed = self._last_thumb is None or self._last_thumb.shape != thumb.shape \
            or float(np.abs(thumb - self._last_thumb).mean()) > 1.5
        self._last_thumb = thumb
        if changed:
            # Страница двигается: убираем старый перевод и ждём остановки
            self._dirty = True
            self.overlay.clear()
            self.words.sync()
            return
        if self._dirty:
            self._dirty = False
            self._run(qimage_to_pil(frame), k, live=True)

    # ================================================================ картинка из файла
    def translate_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, tr("Картинка"), "", tr("Изображения (*.png *.jpg *.jpeg *.webp *.bmp)"))
        if not path or self.busy:
            return
        try:
            image = Image.open(path).convert("RGB")
        except OSError as e:
            self._set_status(tr("Не удалось открыть: {0}", e), True)
            return
        self._file_image = image
        self._run(image, 1.0, token="file")

    def _show_file_result(self, result: PageResult) -> None:
        dlg = ResultDialog(self, result, self._file_image, self.cfg)
        dlg.exec()

    def _show_list(self) -> None:
        self.list_window.show()
        self.list_window.raise_()

    def copy_translation(self) -> None:
        """Скопировать перевод страницы, которая сейчас показана: облака по порядку, через пустую строку."""
        res = self.shown_result
        text = res.copy_text() if res is not None else ""
        if not text:
            self._set_status(tr("Копировать нечего — сначала переведите страницу."), notify=True)
            return
        QApplication.clipboard().setText(text)
        self._set_status(tr("Перевод скопирован: облаков {0}.", len(res.translations())), notify=True)

    def toggle_overlay(self) -> None:
        """Скрыть или показать перевод.

        Решает выбор пользователя (user_hidden), а не то, видно ли окно прямо сейчас. Раньше
        проверялось isVisible(): если программа не умеет прятать окно от снимков экрана, перед
        каждым снимком (в Live — каждые 0,7 с) окно на долю секунды скрывается, и нажатие в этот
        момент превращало «Скрыть» в «Показать».
        """
        if not self.overlay.user_hidden:
            self.overlay.user_hidden = True
            self.words.sync()
            self.overlay.hide()
            self.list_window.hide()
        else:
            self._unhide_overlay()
            self.words.sync()
        self._sync_hide_button()
        self._sync_mini()

    def _unhide_overlay(self) -> None:
        self.overlay.user_hidden = False
        mode = self.cfg["display_mode"]
        if mode in ("overlay", "both") and self.region:
            self.overlay.show()
        if mode in ("list", "both") and self.shown_result is not None:
            self.list_window.show()

    def _sync_hide_button(self) -> None:
        hidden = self.overlay.user_hidden
        set_pill(self.btn_hide, tr("Показать перевод") if hidden else tr("Скрыть перевод"), "heroOutline",
                 "eye" if hidden else "hide")

    def bring_to_front(self) -> None:
        """Программу запустили ещё раз: вторая копия закрылась, показываем эту (см. app/single.py)."""
        if self.in_mini:
            self.mini.show()
            self.mini.raise_()
            self.mini.toast(tr("ATlate уже запущен — вот он."))
            return
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        self._set_status(tr("ATlate уже запущен — вот его окно."))

    def reset_session(self) -> None:
        tid = self.cfg.get("active_title", "")
        if tid:
            titles.clear_context(tid)
        self.pipeline.reset_session()
        self.overlay.clear()
        self.shown_result = None
        self.words.sync()
        self.list_window.set_result(None)
        self._fill_titles()
        self._set_status(tr("Контекст и кэш очищены."))

    def show_history(self) -> None:
        from .history_window import HistoryDialog
        HistoryDialog(self).exec()

    def show_vocab(self) -> None:
        from .vocab_window import VocabDialog
        VocabDialog(self, target_lang=self.cfg.get("target_lang", "ru")).exec()

    def show_sync(self) -> None:
        from .sync_dialog import SyncDialog

        def on_changed() -> None:
            self._fill_titles()
            self._fill_voice_glossaries()
            self.pipeline.reload()

        SyncDialog(self, on_changed=on_changed).exec()

    def _on_word_added(self, entry, existed: bool) -> None:
        if existed:
            self._set_status(tr("Уже в словарике: {0} — {1}", entry.word, entry.translation or "?"))
        else:
            self._set_status(tr("В словарике: {0} — {1}", entry.word, entry.translation or "?"))

    def _remember(self, result: PageResult) -> None:
        """Режим разработчика: записать перевод в историю."""
        if not self.cfg.get("dev_mode"):
            return
        from .. import history
        t = titles.load(self.cfg.get("active_title", ""))
        history.add(result, self.cfg, t.name if t else "")

    def show_help(self) -> None:
        HelpDialog(self, self.cfg["hotkeys"]).exec()

    # ================================================================ докачка OCR
    def check_ocr_language(self) -> None:
        """Если для языка оригинала нет Windows OCR — предложить установить."""
        if sys.platform != "win32" or self.cfg["ocr_engine"] != "windows":
            return
        try:
            from ..win_setup import missing_ocr_languages
            missing = missing_ocr_languages([self.cfg["source_lang"]])
        except Exception:  # noqa: BLE001
            return
        if missing:
            self.offer_ocr_install(missing[0])

    def offer_ocr_install(self, lang: str, force: bool = False) -> None:
        if self._installing or sys.platform != "win32":
            return
        if QGuiApplication.platformName() in ("offscreen", "minimal"):
            # окна без экрана (проверки в CI): вопрос было бы некому увидеть, и он ждал бы вечно
            return
        if lang in self._install_declined and not force:
            return
        name = i18n.lower(languages.src(lang)["name"].split(" (")[0])
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr("Нужно докачать распознавание текста"))
        box.setText(tr("В Windows не установлено распознавание текста для языка: {0}.\n\nПрограмма может докачать "
                       "его сама (это компонент Windows, несколько МБ).\nWindows один раз спросит разрешение "
                       "администратора — нажмите «Да».\nПотом программа перезапустится и права больше не "
                       "понадобятся.", name))
        btn_one = box.addButton(tr("Установить: {0}", name), QMessageBox.ButtonRole.AcceptRole)
        btn_all = box.addButton(tr("Установить все языки"), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(tr("Позже"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_one)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_one:
            self._start_install([lang])
        elif clicked is btn_all:
            self._start_install(list(languages.SOURCE_LANGUAGES))
        else:
            self._install_declined.add(lang)
            self._set_status(tr("OCR не установлен — перевод не заработает. "
                                "Окно установки появится при следующем переводе."), True)

    def _start_install(self, langs: list[str]) -> None:
        from ..win_setup import install_ocr_languages

        self._installing = True
        self.set_live(False)
        self._set_status(tr("Устанавливаю распознавание текста… Следите за окном PowerShell."))

        def work():
            try:
                code = install_ocr_languages(langs)
            except OSError as e:
                code = str(e)
            self.install_bridge.finished.emit(code, langs)

        threading.Thread(target=work, daemon=True).start()

    def _on_install_finished(self, code, langs) -> None:
        self._installing = False
        if code is None:
            self._set_status(tr("Установка отменена: Windows не получила разрешение администратора."), True)
            return
        if code == 0:
            QMessageBox.information(self, tr("Готово"),
                                    tr("Распознавание текста установлено.\nПрограмма сейчас перезапустится."))
            self.restart_app()
            return
        cap = languages.src(langs[0])["name"].split(" (")[0]
        QMessageBox.warning(
            self, tr("Не получилось установить"),
            tr("Windows не смогла докачать компонент (нужен интернет и работающий Центр "
               "обновления).\n\nМожно установить вручную: Параметры Windows → Время и язык → Язык и "
               "регион → Добавить язык → {0}. Отметьте «Распознавание текста».\nПосле этого "
               "перезапустите программу.", cap)
            + (tr("\n\nОшибка: {0}", code) if isinstance(code, str) else ""))
        self._set_status(tr("OCR не установлен."), True)

    def restart_app(self) -> None:
        from PySide6.QtCore import QProcess

        self.cfg.save()
        if getattr(sys, "frozen", False):
            program, args = sys.executable, []
        else:
            program, args = sys.executable, [str(ROOT / "main.py")]
        single.release()        # иначе новая копия примет эту (ещё закрывающуюся) за уже запущенную
        QProcess.startDetached(program, args, str(ROOT))
        self.close()
