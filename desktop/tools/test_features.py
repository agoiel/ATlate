"""Функции 0.6.6+: проверка обновлений, копирование перевода, журнал переводов, профили тайтлов,
одна копия программы и «Скрыть перевод».

    QT_QPA_PLATFORM=offscreen python tools/test_features.py out/

Код возврата 1 при ошибках.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("ATLATE_UI_LANG", "ru")   # проверки написаны для русского интерфейса
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from app import __version__, updates  # noqa: E402
from app.config import Config  # noqa: E402
from app.models import Box, Bubble, PageResult  # noqa: E402

out = Path(sys.argv[1] if len(sys.argv) > 1 else "out")
out.mkdir(parents=True, exist_ok=True)
rows: list[tuple[bool, str]] = []
app = QApplication.instance() or QApplication(sys.argv)


def check(name: str, ok: bool, details: str = "") -> None:
    rows.append((ok, name))
    print(f"{'OK  ' if ok else 'FAIL'} {name:62} {details}", flush=True)


def settle(n: int = 5) -> None:
    for _ in range(n):
        app.processEvents()


def new_cfg() -> Config:
    return Config(Path(tempfile.mkdtemp()) / "config.json")


def texts(w) -> list[str]:
    return [lb.text() for lb in w.findChildren(QLabel)]


# ---------------------------------------------------------------- обновления
def test_updates() -> None:
    check("версии: 0.6.6 новее 0.6.5", updates.is_newer("v0.6.6", "0.6.5"))
    check("версии: 0.7 новее 0.6.12", updates.is_newer("0.7", "0.6.12"))
    check("версии: та же и старая — не новее",
          not updates.is_newer("v0.6.5", "0.6.5") and not updates.is_newer("0.6.4", "0.6.5")
          and not updates.is_newer("", "0.6.5"))
    cfg = new_cfg()
    check("проверка: в первый раз — пора", updates.due(cfg, now=1_000_000))
    cfg["update_checked_at"] = 1_000_000
    check("проверка: через час — рано, через сутки — пора",
          not updates.due(cfg, now=1_003_600) and updates.due(cfg, now=1_000_000 + 86_400))
    cfg["update_check"] = False
    check("проверка выключена — не проверяем", not updates.due(cfg, now=9_999_999_999))
    newer = "9.9.9"
    cfg["update_skip"] = ""
    check("новая версия предлагается", updates.offer(cfg, (newer, "https://github.com/x")) == (newer, "https://github.com/x"))
    check("чужая ссылка заменяется страницей релизов",
          updates.offer(cfg, (newer, "https://evil.example/x")) == (newer, updates.PAGE))
    cfg["update_skip"] = newer
    check("«Позже» — об этой версии не напоминаем", updates.offer(cfg, (newer, "https://github.com/x")) is None)
    check("испорченная запись в настройках не ломает программу", updates.offer(cfg, ("x",)) is None)

    from app.ui.main_window import MainWindow
    calls: list[int] = []
    real_fetch = updates.fetch
    updates.fetch = lambda timeout=10: (calls.append(1), (newer, "https://github.com/agoiel/ATlate/releases/tag/v9.9.9"))[1]
    try:
        cfg = new_cfg()
        win = MainWindow(cfg)
        check("без новой версии плашки нет", not any("Вышла версия" in t for t in texts(win)))
        win.check_updates()
        for _ in range(50):
            settle()
            if calls and any("Вышла версия" in t for t in texts(win)):
                break
            import time
            time.sleep(0.02)
        check("новая версия — плашка появилась", any(f"Вышла версия {newer}" in t for t in texts(win)))
        check("время проверки и версия запомнены",
              cfg["update_checked_at"] > 0 and cfg["update_found"][0] == newer)
        win.check_updates()
        settle()
        check("второй раз за сутки GitHub не спрашиваем", len(calls) == 1, f"запросов {len(calls)}")
        win.close()
        win2 = MainWindow(cfg)
        check("после перезапуска плашка на месте", any(f"Вышла версия {newer}" in t for t in texts(win2)))
        win2._skip_update()
        settle()
        check("«Позже» убирает плашку", not any("Вышла версия" in t for t in texts(win2)) and cfg["update_skip"] == newer)
        win2.close()
        win3 = MainWindow(cfg)
        check("после «Позже» и перезапуска плашки нет", not any("Вышла версия" in t for t in texts(win3)))
        win3.close()
    finally:
        updates.fetch = real_fetch
    print(f"     текущая версия: {__version__}")


# ---------------------------------------------------------------- копирование
def page(*pairs) -> PageResult:
    return PageResult(bubbles=[Bubble(Box(0, i * 50, 100, 40), [], text=o, translation=t)
                               for i, (o, t) in enumerate(pairs)])


def test_copy() -> None:
    from PySide6.QtCore import QUrl

    from app.ui.list_window import ListWindow
    from app.ui.main_window import MainWindow
    from app.ui import mini as mini_mod

    res = page(("어디 가?", "Куда идёшь?"), ("소리", ""), ("기다려", "Подожди!"))
    check("текст для копирования: облака по порядку, пустые пропущены",
          res.copy_text() == "Куда идёшь?\n\nПодожди!", repr(res.copy_text()))
    clip = app.clipboard()

    cfg = new_cfg()
    check("горячая клавиша «копировать» по умолчанию", cfg["hotkeys"].get("copy") == "<alt>+c")
    win = MainWindow(cfg)
    clip.setText("старое")
    win.copy_translation()
    check("нечего копировать — буфер не трогаем, говорим почему",
          clip.text() == "старое" and "Копировать нечего" in win.status.text(), win.status.text())
    win.shown_result = res
    win._on_hotkey("copy")
    check("горячая клавиша копирует перевод страницы", clip.text() == res.copy_text())
    check("в строке состояния — сколько скопировано", "облаков 2" in win.status.text(), win.status.text())
    check("в подсказке шапки есть клавиша копирования", "<alt>+c — копировать перевод" in win.hint.text())

    # компактная панель: значок появляется, только когда есть что копировать
    win.enter_mini()
    settle()
    keys = [it.key for it in win.mini._items("translate")]
    check("компактная панель: значок «копировать», когда перевод есть", "copy" in keys, str(keys))
    win.shown_result = None
    keys = [it.key for it in win.mini._items("translate")]
    check("компактная панель: без перевода значка нет", "copy" not in keys, str(keys))
    win.shown_result = res
    clip.setText("")
    win._mini_action("copy")
    check("компактная панель: значок копирует", clip.text() == res.copy_text())
    for i, g in enumerate(win.mini.groups):
        win.mini._layout(i)
    widest = max(g.width for g in win.mini.groups)
    detail = "; ".join(f"{g.key} {g.width:.0f}: " + ", ".join(f"{it.text or it.key} {it.w:.0f}" for it in g.items)
                       for g in win.mini.groups)
    check("компактная панель: вытянутая кнопка помещается в окно", widest <= win.mini.ext,
          f"{widest:.0f} из {win.mini.ext} · шрифт {win.mini._font.family()} · {detail}")
    # крупный шрифт (масштаб Windows, другой шрифт): окно панели расширяется, сама панель не сдвигается
    from PySide6.QtGui import QFontMetricsF
    before = win.mini.panel_pos()
    win.mini._font.setPixelSize(30)
    win.mini._fm = QFontMetricsF(win.mini._font)
    win.mini._layout(0)
    check("компактная панель: крупный шрифт — окно шире, панель на месте",
          win.mini.groups[0].width <= win.mini.ext and win.mini.panel_pos() == before and win.mini.ext > mini_mod.EXT,
          f"{win.mini.groups[0].width:.0f} из {win.mini.ext}")
    win.mini._font.setPixelSize(13)
    win.mini._fm = QFontMetricsF(win.mini._font)
    copy_item = next(it for it in win.mini.groups[0].items if it.key == "copy")
    check("значок без надписи, с подсказкой", copy_item.text == "" and copy_item.hint == "Копировать перевод")
    win.exit_mini()
    win.close()

    lw = ListWindow()
    lw.set_result(res)
    clip.setText("")
    lw._on_link(QUrl("copy:2"))
    check("окно списка: щелчок по переводу копирует это облако", clip.text() == "Подожди!", repr(clip.text()))
    lw._on_link(QUrl("copy:1"))
    check("окно списка: облако без перевода не копируется", clip.text() == "Подожди!")
    lw._copy_all()
    check("окно списка: «Копировать всё»", clip.text() == res.copy_text())
    lw.set_result(None)
    check("окно списка: без перевода кнопка неактивна", not lw.copy_all.isEnabled())


# ---------------------------------------------------------------- история переводов
def test_history() -> None:
    import csv
    import io

    from PySide6.QtWidgets import QMessageBox

    from app import history
    from app.ui.history_window import HistoryDialog
    from app.ui.main_window import MainWindow

    tmp = Path(tempfile.mkdtemp())
    path = tmp / "history.jsonl"
    cfg = {"target_lang": "ru", "translator": "google_free", "source_lang": "ko"}
    p1 = page(("어디 가?", "Куда идёшь?"), ("쿵", ""))
    p1.bubbles[0].lang = "ko"
    n1 = history.add(p1, cfg, "Соло", path)
    n2 = history.add(page(("Hola", "Привет")), dict(cfg, translator="deepl"), "", path)
    lines = history.load(path)
    check("история: записаны только реплики с переводом", n1 == 1 and n2 == 1 and len(lines) == 2)
    check("история: новые сверху", lines[0].original == "Hola" and lines[1].original == "어디 가?")
    check("история: тайтл, языки и переводчик сохранены",
          (lines[1].title, lines[1].src, lines[1].tgt, lines[1].translator) == ("Соло", "ko", "ru", "google_free"))
    check("история: поиск по оригиналу, переводу и тайтлу (без регистра)",
          [x.original for x in history.search(lines, "куда")] == ["어디 가?"]
          and len(history.search(lines, "СОЛО")) == 1 and len(history.search(lines, "")) == 2)
    rows = list(csv.reader(io.StringIO(history.to_csv(lines))))
    check("история: CSV с заголовком", rows[0][0] == "time" and rows[1][5:] == ["Hola", "Привет"], str(rows[1]))
    check("история: текст для буфера — парами", history.to_text(lines[:1]) == "Hola\nПривет")
    with path.open("a", encoding="utf-8") as f:
        f.write("{оборванная запись\n")
    check("история: повреждённая строка пропускается", len(history.load(path)) == 2)
    old_max = history.MAX_BYTES
    history.MAX_BYTES = 4000
    try:
        for i in range(200):
            history.add(page((f"원문 {i}", f"перевод {i}")), cfg, "", path)
    finally:
        history.MAX_BYTES = old_max
    kept = history.load(path)
    check("история: файл не растёт бесконечно, новое остаётся",
          path.stat().st_size <= 4000 + 200 and kept[0].original == "원문 199", f"{path.stat().st_size} байт")

    # окно программы: пишет только в режиме разработчика
    real = history.PATH
    history.PATH = tmp / "app_history.jsonl"
    try:
        wcfg = new_cfg()
        win = MainWindow(wcfg)
        win._remember(page(("a", "б")))
        check("режим разработчика выключен — история не пишется", not history.PATH.exists())
        wcfg["dev_mode"] = True
        win._remember(page(("a", "б")))
        check("режим разработчика включён — пишется", len(history.load()) == 1)
        dlg = HistoryDialog(win)
        check("окно истории: видна запись", dlg.shown and "б" in dlg.view.toPlainText())
        dlg.search.setText("нет такого")
        check("окно истории: поиск", not dlg.shown and "Ничего не найдено" in dlg.view.toPlainText())
        dlg.search.setText("")
        real_q = QMessageBox.question
        QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
        try:
            dlg._clear()
        finally:
            QMessageBox.question = real_q
        check("окно истории: очистка удаляет файл", not history.PATH.exists() and not dlg.all)
        dlg.close()
        win.close()
    finally:
        history.PATH = real


# ---------------------------------------------------------------- профили тайтлов
def test_profiles() -> None:
    from app import titles
    from app.ui.main_window import MainWindow

    real_dir = titles.TITLES_DIR
    titles.TITLES_DIR = Path(tempfile.mkdtemp()) / "titles"
    try:
        cfg = new_cfg()
        cfg.update({"source_lang": "ko", "target_lang": "ru", "translate_mode": "shot", "content_mode": "manhwa",
                    "last_region": {"screen": "", "x": 10, "y": 20, "w": 300, "h": 400}})
        win = MainWindow(cfg)
        a = titles.create("Соло")
        b = titles.create("Ван Пис")
        win._switch_title(a.id)
        settle()
        # на тайтле A поменяли область, режим и язык оригинала
        cfg["last_region"] = {"screen": "", "x": 50, "y": 60, "w": 500, "h": 700}
        cfg["translate_mode"] = "live"
        cfg["source_lang"] = "ja"
        win._switch_title(b.id)
        settle()
        check("тайтл A запомнил свою область, режим и язык",
              titles.load(a.id).profile.get("source_lang") == "ja"
              and titles.load(a.id).profile.get("last_region", {}).get("w") == 500)
        check("у нового тайтла B своего профиля ещё нет — настройки не меняются",
              cfg["source_lang"] == "ja" and cfg["translate_mode"] == "live")
        # на тайтле B — другие
        cfg["last_region"] = {"screen": "", "x": 0, "y": 0, "w": 200, "h": 900}
        cfg["translate_mode"] = "shot"
        cfg["source_lang"] = "zh"
        win._switch_title(a.id)
        settle()
        check("вернулись к A — его область, режим и язык восстановлены",
              cfg["source_lang"] == "ja" and cfg["translate_mode"] == "live" and win.region is not None
              and win.region.w == 500, f"{cfg['source_lang']} {cfg['translate_mode']} {win.region and win.region.w}")
        win._switch_title(b.id)
        settle()
        check("и к B — его", cfg["source_lang"] == "zh" and cfg["translate_mode"] == "shot" and win.region.w == 200)
        t = titles.load(b.id)
        t.history.append(("원문", "перевод"))
        titles.save(t)
        check("профиль не теряется при сохранении истории тайтла", titles.load(b.id).profile.get("source_lang") == "zh")
        win.close()
    finally:
        titles.TITLES_DIR = real_dir


def test_single() -> None:
    """Вторая копия программы не открывается, а показывает первую (app/single.py)."""
    import subprocess
    import time
    import uuid

    from app import single

    name = "ATlate-test-" + uuid.uuid4().hex[:8]       # не мешает настоящей запущенной программе
    shown = []
    check("первая копия занимает имя", single.claim(lambda: shown.append(1), name))
    code = ("import sys; sys.path.insert(0, {root!r})\n"
            "from PySide6.QtCore import QCoreApplication\n"
            "app = QCoreApplication([])\n"
            "from app import single\n"
            "print('running' if single.ask_running({name!r}, 3000) else 'alone')\n").format(
                root=str(Path(__file__).resolve().parents[1]), name=name)
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    end = time.time() + 20
    while proc.poll() is None and time.time() < end:
        app.processEvents()
        time.sleep(0.02)
    out_text = (proc.communicate(timeout=5)[0] or "").strip()
    for _ in range(50):
        if shown:
            break
        app.processEvents()
        time.sleep(0.02)
    check("вторая копия видит первую и просит её показаться", out_text == "running" and shown == [1],
          f"{out_text!r}, показов {len(shown)}")
    single.release()
    check("после release (перезапуск) имя свободно", not single.ask_running(name, 300))

    # «Скрыть перевод» — по выбору пользователя, а не по видимости окна в этот миг
    from app.capture import Region
    from app.ui.main_window import MainWindow
    cfg = new_cfg()
    win = MainWindow(cfg)
    win.region = Region(win.screen().name(), 10, 10, 300, 200)
    win.overlay.place(win.region)
    win._on_done(page(("안녕", "Привет")), 1.0, None)
    settle()
    win.overlay.hide()              # как перед снимком экрана, когда окно нельзя спрятать от снимков
    win.toggle_overlay()
    win.overlay.show() if not win.overlay.user_hidden else None     # снимок готов: окно вернули бы
    check("«Скрыть перевод» в миг снимка скрывает, а не показывает",
          win.overlay.user_hidden and not win.overlay.isVisible() and win.btn_hide.text() == "Показать перевод",
          win.btn_hide.text())
    check("компактная панель знает, что перевод скрыт", not win._mini_state()["overlay_visible"])
    win.toggle_overlay()
    check("и показывает снова", not win.overlay.user_hidden and win.overlay.isVisible()
          and win.btn_hide.text() == "Скрыть перевод")
    win.overlay.user_hidden = True
    win.busy = True                 # перевод не запускаем — проверяем только, что скрытие снято
    win.busy = False
    import app.ui.main_window as mw
    real_grab = mw.grab_region
    mw.grab_region = lambda region: (None, 1.0)
    real_run = win._run
    win._run = lambda image, k, token=None, live=False: None
    win.translate_now()
    import time as _t
    end = _t.time() + 0.5           # снимок делается через 120 мс после «Перевести»
    while _t.time() < end:
        app.processEvents()
        _t.sleep(0.01)
    mw.grab_region = real_grab
    win._run = real_run
    check("«Перевести» после «Скрыть» снова показывает перевод", not win.overlay.user_hidden
          and win.btn_hide.text() == "Скрыть перевод")
    win.close()


# ================================================================ повторный перевод (без кэша)
def test_retranslate() -> None:
    from PIL import Image

    import app.ui.main_window as mw
    from app.capture import Region
    from app.models import Box, TextLine
    from app.pipeline import Pipeline
    from app.ui.main_window import MainWindow

    # 1. Pipeline.process(force=True) в OCR-пути обходит self.cache и сбрасывает auto_ok
    cfg = new_cfg()
    cfg.update(source_lang="en", target_lang="ru", translator="google_free", auto_lang=True)
    pipe = Pipeline(cfg)
    calls = [0]
    seen_histories: list[list[tuple[str, str]]] = []

    class CountingTr:
        uses_llm = False
        title = "Counting"

        def translate(self, req):
            calls[0] += 1
            seen_histories.append(list(req.history))
            return [f"Перевод #{calls[0]}" for _ in req.texts]

    pipe._translator = CountingTr()
    pipe._translator_key = "google_free"
    pipe._sync_title()
    pipe.history.append(("Earlier line", "Предыдущая строка"))
    fake_line = TextLine(Box(20, 20, 120, 24), "Hello world")
    pipe.recognize = lambda *a, **kw: ([fake_line], [], {}, 1)
    pipe._recognize_auto = lambda image, lang, mode, live, res: (lang, ([fake_line], [], {}, 1))
    img = Image.new("RGB", (300, 120), (250, 250, 250))

    pipe._auto_ok = True
    r1 = pipe.process(img, translate=True, force=False)
    r2 = pipe.process(img, translate=True, force=False)
    pipe._auto_ok = True
    r3 = pipe.process(img, translate=True, force=True)
    r4 = pipe.process(img, translate=True, force=True)
    r5 = pipe.process(img, translate=True, force=True)
    check("Pipeline.process(force=True): обходит текстовый кэш и заново переводит",
          calls[0] == 4 and r1.cache_hits == 0 and r2.cache_hits == 1 and r3.cache_hits == 0
          and r1.bubbles[0].translation == "Перевод #1"
          and r2.bubbles[0].translation == "Перевод #1"
          and r3.bubbles[0].translation == "Перевод #2"
          and r5.bubbles[0].translation == "Перевод #4"
          and not pipe._auto_ok,
          f"calls={calls[0]} hits={(r1.cache_hits, r2.cache_hits, r3.cache_hits)} tr3={r3.bubbles[0].translation!r}")
    check("Pipeline.process(force=True): не дублирует историю и не шлёт старый перевод этой реплики в контекст",
          list(pipe.history) == [("Earlier line", "Предыдущая строка"), ("Hello world", "Перевод #4")]
          and all(all(src != "Hello world" for src, _ in h) for h in seen_histories[1:])
          and all(("Earlier line", "Предыдущая строка") in h for h in seen_histories[1:]),
          f"history={list(pipe.history)!r} seen={seen_histories!r}")
    pipe.close()

    # 2. Отдельная кнопка «Повторить» в главном окне и в компактной панели (в Shot и Live)
    win = MainWindow(new_cfg())
    win.show()
    settle()
    check("главное окно: отдельная кнопка «Повторить» выключена без области",
          win.btn_retranslate.isVisible() and not win.btn_retranslate.isEnabled())
    win.region = Region(win.screen().name(), 10, 10, 300, 200)
    win.overlay.place(win.region)
    win._refresh_status()
    check("главное окно: кнопка «Повторить» активна с областью (Скриншот)",
          win.btn_retranslate.isVisible() and win.btn_retranslate.isEnabled())

    win._set_mode("live")
    win.set_live(True)
    settle()
    check("главное окно: кнопка «Повторить» доступна и в режиме Live",
          win.btn_retranslate.isVisible() and win.btn_retranslate.isEnabled())

    win.enter_mini()
    settle()
    group_keys = [g.key for g in win.mini.groups]
    rt_items = win.mini._items("retranslate")
    check("компактная панель: отдельная кнопка «Повторить перевод» активна в Live",
          "retranslate" in group_keys and len(rt_items) == 1
          and rt_items[0].key == "retranslate" and rt_items[0].enabled,
          f"groups={group_keys} items={[(it.key, it.enabled) for it in rt_items]}")

    # 3. Вызов retranslate из компактной панели в активном Live запускает _run(live=False, force=True)
    seen: list[tuple[bool, bool]] = []
    real_grab = mw.grab_region
    mw.grab_region = lambda region: (img, 1.0)
    real_run = win._run
    win._run = lambda image, k, token=None, live=False, force=False: seen.append((live, force))
    win.overlay.user_hidden = True
    win._dirty = True
    win._mini_action("retranslate")
    import time as _t
    end = _t.time() + 0.4
    while _t.time() < end and not seen:
        app.processEvents()
        _t.sleep(0.01)
    mw.grab_region = real_grab
    win._run = real_run
    win.set_live(False)
    check("retranslate в Live: запускает force=True, live=False, снимает скрытие и фиксирует кадр",
          seen == [(False, True)] and not win.overlay.user_hidden
          and not win._dirty and win._last_thumb is not None,
          f"seen={seen} hidden={win.overlay.user_hidden} dirty={win._dirty}")
    win.close()


# ================================================================ правка артефактов КАПС-шрифта
def test_caps_ocr_fix() -> None:
    from PIL import Image

    from app.models import Box, TextLine
    from app.ocr.enhance import fix_caps_artifacts
    from app.pipeline import Pipeline

    check("fix_caps_artifacts: правит THIg lg в КАПС-облаке",
          fix_caps_artifacts("THIg lg GOING TO BE TOUCH...") == "THIS IS GOING TO BE TOUCH...",
          repr(fix_caps_artifacts("THIg lg GOING TO BE TOUCH...")))
    check("fix_caps_artifacts: правит l/0/1 внутри заглавных слов, сохраняя LV10 и 1ST",
          fix_caps_artifacts("l'M F1NE, l W0N LV10 AT 1ST TRY!") == "I'M FINE, I WON LV10 AT 1ST TRY!",
          repr(fix_caps_artifacts("l'M F1NE, l W0N LV10 AT 1ST TRY!")))
    check("fix_caps_artifacts: не трогает домены и ссылки даже внутри КАПС-облака",
          fix_caps_artifacts("OOTL.moe") == "OOTL.moe"
          and fix_caps_artifacts("THIg IS AT OOTL.moe OR https://SITE.COM/lg RIGHT NOW!")
          == "THIS IS AT OOTL.moe OR https://SITE.COM/lg RIGHT NOW!")
    check("fix_caps_artifacts: не трогает обычный текст, смешанный регистр, числа, единицы, Al и не-латиницу",
          fix_caps_artifacts("This is going to be tough.") == "This is going to be tough."
          and fix_caps_artifacts("THIg McDONALD'S iOS PhD 100% HP0 S1!") == "THIS McDONALD'S iOS PhD 100% HP0 S1!"
          and fix_caps_artifacts("Al CARRIES 10Kg AND 500 Ml! THIg lg HEAVY!")
          == "Al CARRIES 10Kg AND 500 Ml! THIS IS HEAVY!"
          and fix_caps_artifacts("Al'S BAG IS 10Kg!") == "Al'S BAG IS 10Kg!"
          and fix_caps_artifacts("안녕") == "안녕"
          and fix_caps_artifacts("") == "")

    def run_pipe(fix_caps: bool, content_mode: str) -> str:
        cfg = new_cfg()
        cfg.update(source_lang="en", target_lang="ru", fix_caps_ocr=fix_caps, content_mode=content_mode)
        pipe = Pipeline(cfg)
        fake_line = TextLine(Box(20, 20, 220, 24), "THIg lg GOING TO BE TOUCH...")
        pipe.recognize = lambda *a, **kw: ([fake_line], [], {}, 1)
        img = Image.new("RGB", (300, 120), (250, 250, 250))
        res = pipe.process(img, translate=False)
        pipe.close()
        return res.bubbles[0].text

    t_off = run_pipe(False, "manhwa")
    t_on = run_pipe(True, "manhwa")
    t_scr = run_pipe(True, "screen")
    check("Pipeline: fix_caps_ocr по умолчанию выкл, работает в манхве и не трогает режим «экран»",
          t_off == "THIg lg GOING TO BE TOUCH..."
          and t_on == "THIS IS GOING TO BE TOUCH..."
          and t_scr == "THIg lg GOING TO BE TOUCH...",
          f"off={t_off!r} on={t_on!r} screen={t_scr!r}")


def main() -> int:
    test_updates()
    test_copy()
    test_history()
    test_profiles()
    test_single()
    test_retranslate()
    test_caps_ocr_fix()
    failed = [r for r in rows if not r[0]]
    print(f"failed: {len(failed)}")
    return 1 if failed else 0


def _close_qt() -> None:
    """Закрыть и удалить все окна Qt, пока Python жив. Иначе на Windows Qt разбирает их при выходе
    из процесса и зовёт обработчики Python, которых уже нет (падение после «failed: 0»)."""
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is None:
        return
    for w in app.topLevelWidgets():
        w.close()
        w.deleteLater()
    QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete.value))
    app.processEvents()


if __name__ == "__main__":
    code = main()
    _close_qt()
    sys.stdout.flush()
    os._exit(code)
