"""Конвейер: картинка → строки (OCR) → облака → перевод.

Здесь же живёт память сессии:
- кэш уже переведённых облаков (при прокрутке те же облака не переводятся повторно
  и не тратят лимиты);
- последние реплики, которые передаются переводчику как контекст.
"""

from __future__ import annotations

import copy
import hashlib
import os
import re
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

import numpy as np
from PIL import Image

from . import angle, autolang, i18n, languages, titles, vision
from .bubbles import group_lines
from .config import GLOSSARY_DIR, Config
from .glossary import Glossary
from .i18n import tr
from .models import DebugInfo, PageResult, PassInfo
from .ocr import OcrBackend, OcrError, OcrLanguageMissing, create_ocr, enhance
# FREE_TRANSLATORS — бесплатные переводчики без ключа, в этом порядке пробуются, если выбранный не ответил
from .translators import (FREE_TRANSLATORS, TRANSLATORS, RateLimit, TranslateError, TranslateRequest, Translator,
                          create_translator)


_GLOSSARY_LOCK = threading.Lock()   # глоссарий могут пополнять и главное окно, и Студия


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


def parallelism(variants: int, live: bool = False) -> int:
    """Сколько проходов распознавать одновременно: по числу ядер, не больше 3 (в Live — 2)."""
    cores = os.cpu_count() or 2
    return max(1, min(variants, cores - 1, 2 if live else 3))


class _Stopwatch:
    """Время этапов одного запуска."""

    def __init__(self):
        self.start = self.last = time.perf_counter()
        self.stages: list[tuple[str, float]] = []

    def mark(self, name: str) -> float:
        now = time.perf_counter()
        ms = (now - self.last) * 1000
        self.stages.append((name, ms))
        self.last = now
        return ms

    def total(self) -> float:
        return (time.perf_counter() - self.start) * 1000


class Pipeline:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._ocr: OcrBackend | None = None
        self._ocr_name = ""
        self._translator: Translator | None = None
        self._translator_key = ""
        self.glossary: Glossary | None = None
        self._glossary_name = None
        self.cache: OrderedDict[str, str] = OrderedDict()
        self._vision_cache: OrderedDict[tuple[int, str, bytes], tuple[list, np.ndarray, list]] = OrderedDict()
        self.history: deque[tuple[str, str]] = deque(maxlen=titles.MAX_HISTORY)
        self._title_id: str | None = None
        self._title_mtime: float = 0.0
        self._pool: ThreadPoolExecutor | None = None
        self._glossary_stamp = 0
        self._fallbacks: dict[str, Translator] = {}
        self.fallback_note = ""         # кто перевёл вместо выбранного бесплатного переводчика
        self.glossary_added = 0         # сколько терминов авто-глоссарий добавил за последний перевод
        self.last_detected = ""         # язык, который определил сам переводчик (для текста на латинице)
        # автоопределение языка: подтверждён ли текущий язык (тогда пробовать остальные не нужно)
        self._auto_ok = False
        self._auto_note = ""

    # ------------------------------------------------------------ сессия и тайтлы
    def _close_translators(self) -> None:
        for tr_obj in (self._translator, *self._fallbacks.values()):
            if tr_obj is not None and hasattr(tr_obj, "close"):
                try:
                    tr_obj.close()
                except Exception:  # noqa: BLE001
                    pass
        self._translator = None
        self._translator_key = ""
        self._fallbacks.clear()

    def _close_ocr(self) -> None:
        # Сначала ждём завершения активных потоков OCR, и только потом выгружаем движок (защита от гонки в C++/ONNX)
        if self._pool is not None:
            self._pool.shutdown(wait=True, cancel_futures=True)
            self._pool = None
        if self._ocr is not None and hasattr(self._ocr, "unload"):
            try:
                self._ocr.unload()
            except Exception:  # noqa: BLE001
                pass
        self._ocr = None
        self._ocr_name = ""

    def close(self) -> None:
        """Освободить пул потоков OCR и HTTP-сессии переводчиков."""
        self._close_ocr()
        self._close_translators()

    def reset_session(self) -> None:
        """Забыть контекст в памяти; контекст тайтла перечитается с диска."""
        self.cache.clear()
        self._vision_cache.clear()
        self.history.clear()
        self._title_id = None
        self._title_mtime = 0.0
        self.reset_auto()

    def _sync_title(self) -> str:
        """Подгрузить контекст активного тайтла, если тайтл сменился или обновился на диске (например, после синхронизации)."""
        tid = self.cfg.get("active_title") or ""
        mtime = titles.mtime(tid)
        if tid == self._title_id and mtime == self._title_mtime:
            return tid
        self.cache.clear()
        self._vision_cache.clear()
        self.history.clear()
        t = titles.load(tid)
        if t:
            self.cache.update(t.cache)
            self.history.extend(t.history)
        self._title_id = tid
        self._title_mtime = titles.mtime(tid)
        return tid

    def _persist_title(self, tid: str | None = None) -> None:
        if tid is None:
            tid = self._title_id if self._title_id is not None else (self.cfg.get("active_title") or "")
        if not tid:
            return
        with titles.LOCK:
            t = titles.load(tid)
            if not t:
                return
            disk_mtime = titles.mtime(tid)
            if disk_mtime != self._title_mtime and self._title_mtime > 0.0:
                # Файл обновился извне (например, синхронизацией) во время перевода — не затираем чужие записи
                seen = set(t.history)
                for pair in self.history:
                    if pair not in seen:
                        t.history.append(pair)
                        seen.add(pair)
                t.cache.update(self.cache)
                self.history.clear()
                self.history.extend(t.history)
                self.cache.clear()
                self.cache.update(t.cache)
            else:
                t.history.clear()
                t.history.extend(self.history)
                t.cache.clear()
                t.cache.update(self.cache)
            titles.save(t)
            if tid == self._title_id:
                self._title_mtime = titles.mtime(tid)

    def reload(self) -> None:
        """Перечитать настройки (после окна настроек)."""
        self._close_translators()
        self._glossary_name = None
        self._vision_cache.clear()
        if self.cfg["ocr_engine"] != self._ocr_name:
            self._close_ocr()

    # ------------------------------------------------------------ ленивые объекты
    @property
    def ocr(self) -> OcrBackend:
        if self._ocr is None:
            self._ocr = create_ocr(self.cfg["ocr_engine"], self.cfg)
            self._ocr_name = self.cfg["ocr_engine"]
        return self._ocr

    @property
    def translator(self) -> Translator:
        key = self.cfg["translator"]
        if self._translator is None or self._translator_key != key:
            if self._translator is not None and hasattr(self._translator, "close"):
                try:
                    self._translator.close()
                except Exception:  # noqa: BLE001
                    pass
            self._translator = create_translator(key, self.cfg)
            self._translator_key = key
        return self._translator

    def _load_glossary(self) -> Glossary | None:
        """Глоссарий из настроек. Перечитывается, если файл изменился (правка в редакторе,
        пополнение из Студии или из главного окна)."""
        name = self.cfg.get("glossary") or ""
        path = GLOSSARY_DIR / name
        try:
            stamp = path.stat().st_mtime_ns if name else 0
        except OSError:
            stamp = 0
        if name != self._glossary_name or stamp != self._glossary_stamp:
            self._glossary_name = name
            self._glossary_stamp = stamp
            self.glossary = None
            if name and stamp:
                try:
                    self.glossary = Glossary.load(path)
                except (OSError, ValueError):
                    self.glossary = None
        return self.glossary

    def _fallback(self, req: TranslateRequest, err: TranslateError) -> tuple[list[str], Translator]:
        """Выбранный бесплатный переводчик не ответил — пробуем другие бесплатные.

        Бесплатные способы неофициальные: Google ограничивает запросы при VPN, у Lingva падают
        серверы, DuckDuckGo меняет страницу. Если один не ответил, страницу переводит следующий,
        а в строке статуса видно, кто перевёл. Переводчики с ключом не подменяются.
        """
        cur = self._translator_key
        paid_yandex = cur == "yandex" and self.cfg.translator_settings("yandex").get("api_key")
        if not self.cfg.get("free_fallback", True) or cur not in FREE_TRANSLATORS or paid_yandex:
            raise err
        for name in FREE_TRANSLATORS:
            if name == cur:
                continue
            alt = self._fallbacks.get(name)
            if alt is None:
                # Яндекс — только бесплатным способом: платный ключ без спроса не тратим
                settings = {} if name == "yandex" else self.cfg.translator_settings(name)
                alt = self._fallbacks[name] = TRANSLATORS[name](settings)
            try:
                out = alt.translate(req)
            except TranslateError:
                continue
            self.fallback_note = tr("{0} не ответил — перевёл {1}", self.translator.title, alt.title)
            return out, alt
        raise err

    def _grow_glossary(self, glossary: Glossary, terms: list[dict], texts: list[str], tgt: str) -> None:
        """Авто-глоссарий: добавить новые термины от ИИ-переводчика в тот глоссарий, которым
        переводили (пока шёл запрос, в настройках могли выбрать другой), и сохранить файл."""
        with _GLOSSARY_LOCK:
            try:
                glossary = Glossary.load(glossary.path)     # файл мог поменяться, пока шёл перевод
            except (OSError, ValueError, TypeError):
                return
            # за время запроса пополнение могли выключить; встроенные и чужие по языку — не трогаем
            if not glossary.auto or glossary.path.name.startswith("universal_") or not glossary.fits(tgt):
                return
            added = glossary.add_terms(terms, texts)
            if not added:
                return
            if not glossary.target_lang:
                glossary.target_lang = tgt          # термины переведены на этот язык
            try:
                glossary.save()
                if glossary.path.name == self._glossary_name:
                    self._glossary_stamp = glossary.path.stat().st_mtime_ns
                    self.glossary = glossary
            except OSError:
                return
        self.glossary_added += len(added)

    # ------------------------------------------------------------ автоопределение языка
    def reset_auto(self) -> None:
        """Язык на экране мог смениться (новая область, другой тайтл) — проверить заново."""
        self._auto_ok = False

    def _pick_language(self, image: Image.Image, current: str, result: PageResult) -> str:
        """Пробное распознавание всеми доступными языками; возвращает выбранный язык.

        Если уверенно сказать нельзя (текста мало), остаётся текущий язык.
        """
        ocr = self.ocr
        # по одному языку на письменность: все языки на латинице читает одна и та же модель
        cands = ocr.available_languages(list(languages.PROBE))
        if not cands:
            return current
        if len(cands) == 1:
            best, scores = cands[0], {}
        else:
            def read(code: str) -> str:
                try:
                    return " ".join(ln.text for ln in ocr.recognize(image, code))
                except OcrError:
                    return ""

            if ocr.supports_parallel and bool(self.cfg.get("parallel_ocr", True)):
                if self._pool is None:
                    self._pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="ocr")
                texts = dict(zip(cands, self._pool.map(read, cands)))
            else:
                texts = {c: read(c) for c in cands}
            best, scores = autolang.choose(texts, current)
        names = {c: i18n.lower(languages.src(c)["name"].split(" (")[0]) for c in cands}
        self._auto_note = tr("Язык: ") + ", ".join(f"{names[c]} {scores.get(c, 0):g}" for c in cands) \
            + f" → {names.get(best, tr('не определён'))}"
        if best == "latin" and languages.is_latin(current):
            best = current      # выбранный язык на латинице точнее, чем «язык определит переводчик»
        if best is None:
            # текста слишком мало; но язык без установленного распознавания оставлять нельзя
            usable = current in cands or (languages.is_latin(current) and "latin" in cands)
            best = current if usable else cands[0]
        if best != current:
            self.cfg["source_lang"] = best
            result.detected_lang = best
        return best

    def _recognize_auto(self, image: Image.Image, lang: str, mode: str, live: bool,
                        result: PageResult) -> tuple[str, tuple]:
        """Распознавание с автоопределением языка → (язык, итог recognize).

        Проба всеми языками делается не каждый раз, а только когда язык ещё не подтверждён
        или когда текст вышел непохожим на выбранный язык (или не нашёлся совсем).
        """
        parallel = bool(self.cfg.get("parallel_ocr", True))
        self._auto_note = ""
        probed = False
        if not self._auto_ok:
            lang = self._pick_language(image, lang, result)
            probed = True
        out = self.recognize(image, lang, mode, parallel, live)
        state = autolang.fit(" ".join(ln.text for ln in out[0]), lang)
        if state != "good" and not probed:
            # текст не похож на выбранный язык или его почти нет. Второе бывает и на странице без текста,
            # и когда текущий распознаватель просто не читает этот язык — отличить нельзя, поэтому
            # перепроверяем языки (на странице без текста это лишняя работа, но безвредная)
            new = self._pick_language(image, lang, result)
            if new != lang:
                lang = new
                out = self.recognize(image, lang, mode, parallel, live)
                state = autolang.fit(" ".join(ln.text for ln in out[0]), lang)
        if state == "good":
            self._auto_ok = True
        elif state == "bad":
            self._auto_ok = False
        return lang, out

    # ------------------------------------------------------------ распознавание
    def recognize(self, image: Image.Image, lang: str, mode: str, parallel: bool,
                  live: bool = False, max_threads: int = 0,
                  checkpoint=None) -> tuple[list, list[PassInfo], dict, int]:
        """Все проходы распознавания → (строки, проходы, итог объединения, сколько шло одновременно).

        Параллельно или по очереди — результат одинаковый: проходы не зависят друг от друга
        и объединяются всегда в одном и том же порядке.
        max_threads — не больше стольких проходов одновременно (0 — по числу ядер);
        checkpoint — вызывается перед каждым проходом (пауза и остановка Студии).
        """
        ocr = self.ocr
        if getattr(ocr, "prefers_single_pass", None) and ocr.prefers_single_pass(lang):
            keys = ["orig"]
        else:
            keys = enhance.variant_keys(mode)
        src = enhance.Source(image)
        threads = parallelism(len(keys), live) if parallel and ocr.supports_parallel else 1
        if max_threads > 0:
            threads = max(1, min(threads, max_threads))

        def one(key: str) -> PassInfo:
            if checkpoint is not None:
                checkpoint()
            t = time.perf_counter()
            img = enhance.make(key, src)
            prep = (time.perf_counter() - t) * 1000
            t = time.perf_counter()
            try:
                lines = ocr.recognize(img, lang)
            except OcrLanguageMissing:
                raise
            except OcrError as e:
                return PassInfo(key, [], prep, (time.perf_counter() - t) * 1000, str(e))
            return PassInfo(key, lines, prep, (time.perf_counter() - t) * 1000)

        if threads > 1:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="ocr")
            passes: list[PassInfo | None] = [None] * len(keys)
            # Запускаем следующий проход сразу, как освободится любой поток (FIRST_COMPLETED),
            # сохраняя при этом исходный порядок passes для детерминированного enhance.merge.
            active = {self._pool.submit(one, keys[i]): i for i in range(threads)}
            next_idx = threads
            try:
                while active:
                    done, _ = wait(active, return_when=FIRST_COMPLETED)
                    for fut in done:
                        idx = active.pop(fut)
                        passes[idx] = fut.result()
                        if next_idx < len(keys):
                            active[self._pool.submit(one, keys[next_idx])] = next_idx
                            next_idx += 1
            except BaseException:
                for fut in active:
                    fut.cancel()
                raise
        else:
            passes = [one(k) for k in keys]
        stats: dict = {}
        lines = enhance.merge([p.lines for p in passes], stats)
        if not lines:
            failed = next((p for p in passes if p.error), None)
            if failed:
                raise OcrError(failed.error)
        return lines, passes, stats, threads

    # ------------------------------------------------------------ основная работа
    def _vision_mode(self, live: bool = False) -> str:
        mode = vision.normalize_mode(self.cfg.get("vision_mode"))
        if mode == vision.VISION_OFF:
            return vision.VISION_OFF
        if live and not bool(self.cfg.get("vision_in_live", False)):
            return vision.VISION_OFF
        return mode if self.translator.uses_llm else vision.VISION_OFF

    def _vision_cache_get(self, frame_hash: int, scope: str,
                          image: Image.Image, new_thumb: np.ndarray) -> list | None:
        cands: list[tuple[int, tuple[int, str, bytes]]] = []
        for k in self._vision_cache:
            h, sc, _ = k
            if sc != scope:
                continue
            d = vision.hamming(h, frame_hash)
            if d <= vision.DHASH_MAX_DIST:
                cands.append((d, k))
        cands.sort(key=lambda pair: pair[0])
        for _d, k in cands:
            bubbles, old_thumb, old_patches = self._vision_cache[k]
            if vision.frames_match(old_thumb, new_thumb, old_patches, image, [b.box for b in bubbles]):
                self._vision_cache.move_to_end(k)
                return copy.deepcopy(bubbles)
        return None

    def _vision_cache_put(self, frame_hash: int, scope: str, bubbles: list,
                          image: Image.Image, thumb: np.ndarray) -> None:
        digest = hashlib.blake2b(thumb.tobytes(), digest_size=8).digest()
        key = (frame_hash, scope, digest)
        patches = vision.bubble_patches(image, [b.box for b in bubbles])
        self._vision_cache[key] = (copy.deepcopy(bubbles), thumb.copy(), patches)
        self._vision_cache.move_to_end(key)
        while len(self._vision_cache) > 20:
            self._vision_cache.popitem(last=False)

    def _process_full_vision(self, image: Image.Image, result: PageResult, watch: _Stopwatch,
                             screen: bool, t0: float, force: bool = False,
                             title_id: str | None = None) -> PageResult:
        cfg = self.cfg
        src_code = cfg["source_lang"]
        tor = self.translator
        glossary = self._load_glossary()
        if glossary is not None and not glossary.fits(cfg["target_lang"]):
            glossary = None
        skip_sfx = bool(cfg.get("skip_free_text", False)) and not screen
        frame_hash = vision.dhash(image)
        thumb = vision.frame_thumb(image)
        model_tag = self._model_tag()
        gloss_tag = (f"{self._glossary_name or ''}:{self._entries_hash(glossary.entries)}"
                     if glossary is not None else "")
        scope = (f"{src_code}>{cfg['target_lang']}|{cfg['translator']}@{model_tag}|"
                 f"{gloss_tag}|{int(screen)}|{int(skip_sfx)}|{image.width}x{image.height}")
        cached = self._vision_cache_get(frame_hash, scope, image, thumb)
        if cached is not None and not force:
            result.bubbles = cached
            result.line_count = len(result.bubbles)
            result.cache_hits = len(result.bubbles)
            result.timings["ocr"] = 0.0
            result.timings["bubbles"] = 0.0
            result.timings["translate"] = time.perf_counter() - t0
            watch.mark("Vision (cache)")
            result.debug = DebugInfo(
                stages=list(watch.stages), total_ms=watch.total(),
                lines=len(result.bubbles), bubbles=len(result.bubbles),
                cache_hits=result.cache_hits, note="Vision full · cache",
            )
            return result
        skip_srcs = {b.text for b in cached} if (force and cached is not None) else set()

        RateLimit.interval = max(0.0, float(cfg.get("request_interval", 1.0)))
        n_ctx = int(cfg["context_size"])
        collect = bool(glossary and glossary.auto and tor.uses_llm
                       and not (self._glossary_name or "").startswith("universal_"))
        gloss_entries = (glossary.entries[:60]
                         if glossary and not (self._glossary_name or "").startswith("universal_")
                         else [])
        max_side = int(cfg.get("vision_max_side", vision.MAX_SIDE))
        arr = np.asarray(image.convert("RGB"))
        tiles = vision.slice_webtoon(image)

        self.glossary_added, self.last_detected, self.fallback_note = 0, "", ""
        all_bubbles = []
        all_meta: list[tuple[int, float]] = []
        all_terms: list[dict] = []
        truncated = False
        try:
            for tile_idx, (y_off, tile) in enumerate(tiles):
                jpeg = vision.prepare_full_image(tile, max_side=max_side)
                hist = [p for p in self.history if p[0] not in skip_srcs] if skip_srcs else list(self.history)
                req = TranslateRequest(
                    texts=[], src=src_code, tgt=cfg["target_lang"],
                    history=hist[-n_ctx:] if n_ctx > 0 else [],
                    glossary=gloss_entries, screen=screen, collect_terms=collect,
                    image_jpeg=jpeg, vision_mode=vision.VISION_FULL, skip_sfx=skip_sfx,
                )
                tor.translate(req)
                if req.vision_truncated:
                    truncated = True
                if req.detected:
                    self.last_detected = req.detected
                if req.terms:
                    all_terms.extend(req.terms)
                tile_bubbles = vision.parse_vision_boxes(
                    req.vision_items, tile.width, tile.height, y_offset=y_off,
                    arr=arr, skip_sfx=skip_sfx, default_lang=src_code, screen=screen,
                )
                for b in tile_bubbles:
                    all_bubbles.append(b)
                    all_meta.append((tile_idx, vision.tile_seam_margin(b.box, y_off, y_off + tile.height, image.height)))
        except TranslateError as e:
            result.error = str(e)

        result.truncated = truncated
        if truncated and not result.error:
            result.error = tr("Ответ ИИ оборвался — показана только часть облаков. Попробуйте ещё раз.")

        result.bubbles = vision.dedupe_bubbles(all_bubbles, tile_meta=all_meta)
        result.line_count = len(result.bubbles)
        if collect and all_terms:
            self._grow_glossary(glossary, all_terms, [b.text for b in result.bubbles], cfg["target_lang"])
        if not result.error and not truncated:
            # Пересчитываем gloss_tag после возможного авто-пополнения глоссария, чтобы следующий кадр попал в кэш
            post_gloss = self._load_glossary()
            if post_gloss is not None and not post_gloss.fits(cfg["target_lang"]):
                post_gloss = None
            post_gloss_tag = (f"{self._glossary_name or ''}:{self._entries_hash(post_gloss.entries)}"
                              if post_gloss is not None else "")
            post_scope = (f"{src_code}>{cfg['target_lang']}|{cfg['translator']}@{model_tag}|"
                          f"{post_gloss_tag}|{int(screen)}|{int(skip_sfx)}|{image.width}x{image.height}")
            self._vision_cache_put(frame_hash, post_scope, result.bubbles, image, thumb)
        for b in result.bubbles:
            if b.translation:
                self._remember(b.text, b.translation)
        self._persist_title(title_id)
        result.glossary_added = self.glossary_added
        result.source_detected = self.last_detected
        result.fallback = self.fallback_note
        result.timings["ocr"] = 0.0
        result.timings["bubbles"] = 0.0
        result.timings["translate"] = time.perf_counter() - t0
        watch.mark("Vision")
        result.debug = DebugInfo(
            stages=list(watch.stages), total_ms=watch.total(),
            lines=len(result.bubbles), bubbles=len(result.bubbles),
            error=result.error, note=f"Vision full · {len(tiles)}x",
        )
        return result

    def process(self, image: Image.Image, translate: bool = True, live: bool = False,
                screen: bool | None = None, force: bool = False) -> PageResult:
        cfg = self.cfg
        lang = cfg["source_lang"]
        info = languages.src(lang)
        result = PageResult(image_size=image.size)
        if screen is None:
            screen = cfg.get("content_mode") == "screen"
        t0 = time.perf_counter()
        watch = _Stopwatch()
        title_id = self._sync_title()

        if translate and self._vision_mode(live=live) == vision.VISION_FULL:
            return self._process_full_vision(image, result, watch, screen, t0, force=force, title_id=title_id)

        note = ""
        try:
            mode = cfg.get("ocr_mode", "thorough")
            if cfg.get("auto_lang"):
                if force:
                    self._auto_ok = False
                lang, (lines, passes, mstats, threads) = self._recognize_auto(image, lang, mode, live, result)
                info = languages.src(lang)
                note = self._auto_note
            else:
                lines, passes, mstats, threads = self.recognize(
                    image, lang, mode, bool(cfg.get("parallel_ocr", True)), live)
        except OcrLanguageMissing as e:
            result.error = str(e)
            result.missing_ocr_lang = e.lang
            return result
        except OcrError as e:
            result.error = str(e)
            watch.mark(tr("распознавание"))
            result.debug = DebugInfo(stages=watch.stages, total_ms=watch.total(), error=str(e))
            return result
        t1 = time.perf_counter()
        result.timings["ocr"] = t1 - t0
        watch.mark(tr("распознавание"))

        def debug() -> DebugInfo:
            return DebugInfo(passes=passes, stages=list(watch.stages), total_ms=watch.total(), threads=threads,
                             added=mstats.get("added", 0), replaced=mstats.get("replaced", 0), lines=len(lines),
                             bubbles=len(result.bubbles), cache_hits=result.cache_hits, error=result.error,
                             note=note)

        arr = np.asarray(image.convert("RGB"))
        if screen:
            # обычный текст: строки собираются в абзацы, ничего не отбрасывается из-за фона или края
            result.bubbles = group_lines(lines, arr, joiner=info["joiner"], direction="ltr", gap=0.9,
                                         row_gap=float(cfg["bubble_row_gap"]), border_check=False,
                                         skip_free_text=False, skip_cut=False)
        else:
            result.bubbles = group_lines(
                lines, arr,
                joiner=info["joiner"], direction=info["direction"],
                gap=float(cfg["bubble_gap"]), row_gap=float(cfg["bubble_row_gap"]),
                border_check=bool(cfg["bubble_border_check"]),
                skip_free_text=bool(cfg["skip_free_text"]),
                skip_cut=bool(cfg["skip_cut_bubbles"]),
            )
        if cfg.get("keep_tilt", True):
            self._find_tilt(result.bubbles, arr, info["joiner"])
        for b in result.bubbles:
            b.lang = languages.detect(b.text, lang)
            if not screen and cfg.get("fix_caps_ocr") and languages.is_latin(b.lang or lang):
                b.text = enhance.fix_caps_artifacts(b.text)
            if screen:
                b.kind = "screen"
        result.line_count = len(lines)
        t2 = time.perf_counter()
        result.timings["bubbles"] = t2 - t1
        watch.mark(tr("облака"))
        if not translate:
            result.debug = debug()
            return result

        # Кэш: то, что уже переводили, не отправляем повторно (кроме ручного повтора force=True)
        todo = []
        for b in result.bubbles:
            if not b.translatable:
                continue
            hit = None if force else self.cache.get(self._cache_key(b.text, screen=screen))
            if hit is not None:
                b.translation = hit
                result.cache_hits += 1
            else:
                todo.append(b)

        if todo:
            self.glossary_added, self.last_detected, self.fallback_note = 0, "", ""
            try:
                # облака на разных языках переводятся отдельными запросами
                groups: dict[str, list] = {}
                for b in todo:
                    groups.setdefault(b.lang or lang, []).append(b)
                for code, group in groups.items():
                    self._translate(group, code, image=image, live=live, force=force)
            except TranslateError as e:
                result.error = str(e)
            self._persist_title(title_id)
            result.glossary_added = self.glossary_added
            result.source_detected = self.last_detected
            result.fallback = self.fallback_note
        result.timings["translate"] = time.perf_counter() - t2
        watch.mark(tr("перевод"))
        result.debug = debug()
        return result

    @staticmethod
    def _find_tilt(bubbles, arr: np.ndarray, joiner: str) -> None:
        """Наклон текста каждого облака: перевод встанет под тем же углом, что и оригинал."""
        for b in bubbles:
            boxes = [ln.box for ln in b.lines]
            t = angle.find(arr, b.box, boxes, b.kind, b.bg_color, [ln.angle for ln in b.lines])
            if not t.angle:
                continue
            b.angle, b.line_h = t.angle, t.line_h
            b.tilt_size, b.tilt_center = (t.length, t.thick), (t.cx, t.cy)
            if t.kind != b.kind:
                # наклонённая реплика оказалась в облаке, а не «поверх рисунка»
                b.kind, b.bg_color = t.kind, t.bg
                if b.skip_reason == "текст поверх рисунка":
                    b.skip_reason = ""
            if len(b.lines) > 1:
                # прямые рамки наклонённых строк налезают друг на друга — порядок строк собираем заново
                b.text = angle.join(b.lines, t.angle, t.line_h, joiner) or b.text

    # ------------------------------------------------------------ сравнение
    def compare(self, image: Image.Image) -> str:
        """Распознать картинку по очереди и параллельно, сравнить время и результат."""
        cfg = self.cfg
        lang = cfg["source_lang"]
        mode = cfg.get("ocr_mode", "thorough")
        try:
            self.recognize(image, lang, "fast", False)  # прогрев: загрузка распознавателя не попадёт в замер
        except OcrError:
            pass

        def run(parallel: bool):
            t = time.perf_counter()
            try:
                lines, _, _, threads = self.recognize(image, lang, mode, parallel)
            except OcrError:
                lines, threads = [], 1
            return (time.perf_counter() - t) * 1000, lines, threads

        seq_ms, seq, _ = run(False)
        par_ms, par, threads = run(True)

        def keys(ls):
            return sorted(f"{l.text}|{int(l.box.x // 4)}|{int(l.box.y // 4)}|{int(l.box.w // 4)}|{int(l.box.h // 4)}"
                          for l in ls)

        a, b = keys(seq), keys(par)
        out = [tr("Сравнение распознавания"), tr("По очереди: {0:.0f} мс", seq_ms)]
        if threads > 1:
            out.append(tr("Параллельно (×{0}): {1:.0f} мс", threads, par_ms))
            k = seq_ms / par_ms if par_ms else 0
            out.append(tr("Быстрее в {0:.1f} раза",
                          k) if k >= 1 else tr("Медленнее в {0:.1f} раза", 1 / k) if k else "")
        else:
            out.append(tr("Параллельно: недоступно (один проход, одно ядро или EasyOCR)"))
        if a == b:
            out.append(tr("Результат совпал: {0} строк", len(a)))
        else:
            diff = len(set(a) ^ set(b))
            out.append(tr("Результат различается: {0} и {1} строк, расхождений {2}", len(a), len(b), diff))
        return "\n".join(x for x in out if x)

    def _model_tag(self) -> str:
        """Имя модели для LLM-переводчиков (для инвалидации кэша при смене модели)."""
        key = self.cfg.get("translator") or ""
        if key not in ("gemini", "openai", "claude"):
            return ""
        return str(self.cfg.translator_settings(key).get("model") or "").strip()

    @staticmethod
    def _entries_hash(entries) -> str:
        if not entries:
            return ""
        items = sorted({f"{e.source.strip().lower()}={e.target.strip()}" for e in entries})
        return hashlib.sha256("\n".join(items).encode("utf-8")).hexdigest()[:8]

    def _glossary_sig(self, text: str, glossary: Glossary | None) -> str:
        """Короткий стабильный хэш только тех записей глоссария, которые сработали на этой реплике.

        Правка имени персонажа инвалидирует только реплики с этим персонажем; авто-пополнение
        глоссария новыми словами с других страниц не сбрасывает кэш.
        """
        if glossary is None:
            return ""
        return self._entries_hash(glossary.find([text]))

    def _cache_key(self, text: str, glossary: Glossary | None = None, screen: bool | None = None) -> str:
        c = self.cfg
        src = languages.detect(text, c['source_lang'])
        tor = c['translator']
        model = self._model_tag()
        tor_tag = f"{tor}@{model}" if model else tor
        is_screen = (c.get("content_mode") == "screen") if screen is None else bool(screen)
        if glossary is None:
            g = self._load_glossary()
            glossary = g if (g is not None and g.fits(c["target_lang"])) else None
        gsig = self._glossary_sig(text, glossary)
        extra = ("|s" if is_screen else "") + (f"|g:{gsig}" if gsig else "")
        return f"{src}>{c['target_lang']}|{tor_tag}{extra}|{_norm(text)}"

    def _remember(self, src: str, tr_text: str) -> None:
        """Добавить реплику в историю без дубликатов по оригиналу."""
        for pair in [p for p in self.history if p[0] == src]:
            self.history.remove(pair)
        self.history.append((src, tr_text))

    def _translate(self, bubbles, src_code: str, image: Image.Image | None = None,
                   live: bool = False, force: bool = False) -> None:
        cfg = self.cfg
        texts = [b.text for b in bubbles]
        glossary = self._load_glossary()
        if glossary is not None and not glossary.fits(cfg["target_lang"]):
            glossary = None         # например, встроенный русский глоссарий при переводе на английский
        RateLimit.interval = max(0.0, float(cfg.get("request_interval", 1.0)))
        tor = self.translator

        n_ctx = int(cfg["context_size"])
        if force:
            src_set = set(texts)
            hist = [p for p in self.history if p[0] not in src_set]
        else:
            hist = list(self.history)
        req = TranslateRequest(
            texts=texts, src=src_code, tgt=cfg["target_lang"],
            history=hist[-n_ctx:] if n_ctx > 0 else [],
            screen=cfg.get("content_mode") == "screen",
        )
        if image is not None and self._vision_mode(live=live) == vision.VISION_CONTEXT:
            boxes = [b.box for b in bubbles if hasattr(b, "box")]
            if len(boxes) == len(bubbles):
                max_side = int(cfg.get("vision_max_side", vision.MAX_SIDE))
                req.image_jpeg = vision.prepare_context_image(image, boxes, max_side=max_side)
                req.vision_mode = vision.VISION_CONTEXT
        if glossary:
            req.glossary = glossary.find(texts)
            if not tor.uses_llm and req.glossary:
                req.anchored = [glossary.apply_anchors(t) for t in texts]
        # авто-глоссарий — только с ИИ-переводчиками и не для встроенных универсальных глоссариев
        req.collect_terms = bool(glossary and glossary.auto and tor.uses_llm
                                 and not (self._glossary_name or "").startswith("universal_"))

        fallback = False
        try:
            out = tor.translate(req)
        except TranslateError as e:
            out, tor = self._fallback(req, e)
            fallback = True
        if req.vision_fallback and not self.fallback_note:
            self.fallback_note = tr("Модель не поддерживает картинки — переведено текстом")
        if req.detected:
            self.last_detected = req.detected
        if req.collect_terms and req.terms:
            self._grow_glossary(glossary, req.terms, texts, req.tgt)
        for b, t in zip(bubbles, out):
            b.translation = t
            if t:
                # перевод запасного переводчика в кэш не идёт: когда выбранный снова заработает,
                # эти реплики переведёт он
                if not fallback:
                    self.cache[self._cache_key(b.text, screen=req.screen)] = t
                self._remember(b.text, t)
        while len(self.cache) > 3000:
            self.cache.popitem(last=False)
