"""Проверка Vision-режима для ИИ (Set-of-Mark, Full Vision, тайлинг вебтунов, провайдеры, Студия).

    python tools/test_vision.py out/

Код возврата 1 при ошибках.
"""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("ATLATE_NO_UPDATE_CHECK", "1")
os.environ.setdefault("ATLATE_UI_LANG", "ru")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

out = Path(sys.argv[1] if len(sys.argv) > 1 else "out")
out.mkdir(parents=True, exist_ok=True)

from app import titles, vision  # noqa: E402
from app.config import Config  # noqa: E402
from app.models import Box, Bubble, TextLine  # noqa: E402
from app.pipeline import Pipeline  # noqa: E402
from app.studio import engine as studio_engine  # noqa: E402
from app.studio.project import Project  # noqa: E402
from app.translators.base import TranslateError, TranslateRequest  # noqa: E402
from app.translators.llm import (ClaudeTranslator, GeminiTranslator, OpenAICompatTranslator,  # noqa: E402
                                 build_messages, is_local_http_url, parse_full_vision)

rows: list[tuple[bool, str]] = []


def check(name: str, ok: bool, details: str = "") -> None:
    rows.append((bool(ok), name))
    print(f"{'OK  ' if ok else 'FAIL'} {name:66} {details}", flush=True)


class _Resp:
    def __init__(self, payload: dict):
        self._payload = payload

    def json(self) -> dict:
        return self._payload


def test_image_prep_and_tiling() -> None:
    img = Image.new("RGB", (2400, 1200), (245, 245, 245))
    raw_full = vision.prepare_full_image(img, max_side=1280)
    im_full = Image.open(io.BytesIO(raw_full))
    check("prepare_full_image: JPEG и масштабирование до max_side",
          im_full.format == "JPEG" and max(im_full.size) == 1280 and im_full.size == (1280, 640),
          str(im_full.size))

    boxes = [Box(100, 100, 300, 150), Box(1200, 500, 400, 200)]
    raw_ctx = vision.prepare_context_image(img, boxes, max_side=1280)
    im_ctx = Image.open(io.BytesIO(raw_ctx))
    check("prepare_context_image: Set-of-Mark меняет картинку и сохраняет размер",
          im_ctx.format == "JPEG" and im_ctx.size == (1280, 640) and raw_ctx != raw_full)

    normal_tiles = vision.slice_webtoon(Image.new("RGB", (800, 1200), "white"))
    check("slice_webtoon: обычная страница — 1 тайл", len(normal_tiles) == 1 and normal_tiles[0][0] == 0)

    tall = Image.new("RGB", (800, 4200), "white")
    tiles = vision.slice_webtoon(tall, tile_height=1600, overlap=160)
    covered_bottom = tiles[-1][0] + tiles[-1][1].height
    check("slice_webtoon: длинная вебтун-лента режется с перекрытием до конца",
          len(tiles) >= 3 and tiles[0][0] == 0 and covered_bottom == 4200,
          f"tiles={[(y, t.height) for y, t in tiles]}")


def test_parse_and_dedupe() -> None:
    raw = """```json
    {
      "source_language": "ja",
      "items": [
        {"box": [100, 200, 300, 600], "orig": "おい！", "tr": "Эй!", "sfx": false},
        {"box": [500, 50, 650, 250], "orig": "ドン", "tr": "БАХ", "sfx": true},
        {"box": [800, 700, 750, 600], "orig": "テスト", "tr": "Тест", "sfx": false}
      ],
      "terms": [{"source": "魔王", "target": "Владыка демонов", "note": "title"}]
    }
    ```"""
    items, detected, terms = parse_full_vision(raw)
    check("parse_full_vision: items, source_language и terms",
          len(items) == 3 and detected == "ja" and len(terms) == 1 and terms[0]["target"] == "Владыка демонов")

    bubbles = vision.parse_vision_boxes(items, 1000, 2000, skip_sfx=False, default_lang="ja")
    check("parse_vision_boxes: 0..1000 → пиксели и авто-поправка перепутанных границ",
          len(bubbles) == 3
          and abs(bubbles[0].box.x - 200) < 1 and abs(bubbles[0].box.y - 200) < 1
          and abs(bubbles[0].box.w - 400) < 1 and abs(bubbles[0].box.h - 400) < 1
          and bubbles[2].box.w > 0 and bubbles[2].box.h > 0)

    no_sfx = vision.parse_vision_boxes(items, 1000, 2000, skip_sfx=True, default_lang="ja")
    check("parse_vision_boxes: skip_sfx отфильтровывает звуки", len(no_sfx) == 2)

    b1 = Bubble(Box(100, 100, 200, 80), [TextLine(Box(100, 100, 200, 80), "A")], text="A", translation="Коротко")
    b2 = Bubble(Box(105, 102, 198, 80), [TextLine(Box(105, 102, 198, 80), "A!")], text="A!", translation="Более полный перевод")
    b3 = Bubble(Box(500, 500, 150, 60), [TextLine(Box(500, 500, 150, 60), "B")], text="B", translation="Другое")
    deduped = vision.dedupe_bubbles([b1, b2, b3])
    check("dedupe_bubbles: убирает дубль со стыка и оставляет более полный перевод",
          len(deduped) == 2 and deduped[0].translation == "Более полный перевод")


def test_multimodal_providers_and_fallback() -> None:
    jpeg = vision.prepare_full_image(Image.new("RGB", (120, 120), "white"))
    b64 = base64.b64encode(jpeg).decode("ascii")

    # Gemini (context)
    gem = GeminiTranslator({"api_key": "k", "model": "gemini-2.5-flash"})
    seen_gem: dict = {}

    def fake_gem_post(url, **kw):
        seen_gem["body"] = kw["json"]
        return _Resp({"candidates": [{"content": {"parts": [{"text": json.dumps({"translations": ["Привет"]})}]},
                                      "finishReason": "STOP"}]})

    gem._post = fake_gem_post
    req_ctx = TranslateRequest(texts=["안녕"], src="ko", tgt="ru", image_jpeg=jpeg, vision_mode="context")
    res_gem = gem.translate(req_ctx)
    gparts = seen_gem["body"]["contents"][0]["parts"]
    check("GeminiTranslator: отправляет inline_data JPEG в режиме context",
          res_gem == ["Привет"] and gparts[0]["inline_data"]["mime_type"] == "image/jpeg"
          and gparts[0]["inline_data"]["data"] == b64)

    # Claude (full)
    cl = ClaudeTranslator({"api_key": "k", "model": "claude-haiku-5-5"})
    seen_cl: dict = {}

    def fake_cl_post(url, **kw):
        seen_cl["body"] = kw["json"]
        payload = json.dumps({"items": [{"box": [10, 20, 110, 220], "orig": "안녕", "tr": "Привет", "sfx": False}]})
        return _Resp({"content": [{"type": "text", "text": payload}], "stop_reason": "end_turn"})

    cl._post = fake_cl_post
    req_full = TranslateRequest(texts=[], src="ko", tgt="ru", image_jpeg=jpeg, vision_mode="full")
    res_cl = cl.translate(req_full)
    cparts = seen_cl["body"]["messages"][0]["content"]
    check("ClaudeTranslator: отправляет image base64 и разбирает Full Vision",
          res_cl == ["Привет"] and len(req_full.vision_items) == 1
          and cparts[0]["type"] == "image" and cparts[0]["source"]["data"] == b64)

    # OpenAI-compat: HTTP 400 -> автооткат на текстовый режим
    oa = OpenAICompatTranslator({"base_url": "http://localhost:11434/v1", "model": "text-only"})
    calls: list = []

    def fake_oa_post(url, **kw):
        calls.append(kw["json"]["messages"][1]["content"])
        if len(calls) == 1:
            raise TranslateError("image not supported", code=400)
        return _Resp({"choices": [{"message": {"content": json.dumps({"translations": ["Привет"]})},
                                   "finish_reason": "stop"}]})

    oa._post = fake_oa_post
    req_oa = TranslateRequest(texts=["안녕"], src="ko", tgt="ru", image_jpeg=jpeg, vision_mode="context")
    res_oa = oa.translate(req_oa)
    check("OpenAICompatTranslator: автооткат на текст при HTTP 400 (не-Vision модель)",
          res_oa == ["Привет"] and req_oa.vision_fallback and len(calls) == 2
          and isinstance(calls[0], list) and isinstance(calls[1], str))

    sys_full, usr_full = build_messages(req_full)
    check("build_messages: Full Vision промпт требует [ymin, xmin, ymax, xmax] 0..1000",
          "0..1000" in sys_full and "attached image" in usr_full)


def test_pipeline_and_studio_full_vision() -> None:
    tmp = Path(tempfile.mkdtemp())
    cfg = Config(tmp / "config.json")
    cfg.update(source_lang="ja", target_lang="ru", translator="gemini", vision_mode="full")
    cfg["translators"]["gemini"]["api_key"] = "test-key"

    class FakeVisionLLM:
        uses_llm = True
        title = "FakeVision"

        def translate(self, req: TranslateRequest) -> list[str]:
            assert req.vision_mode == "full" and req.image_jpeg is not None
            req.vision_items = [{"box": [100, 100, 300, 500], "orig": "行くぞ", "tr": "Погнали!", "sfx": False}]
            return ["Погнали!"]

    pipe = Pipeline(cfg)
    pipe._translator = FakeVisionLLM()
    pipe._translator_key = "gemini"

    page_img = Image.new("RGB", (800, 1000), (255, 255, 255))
    res = pipe.process(page_img, translate=True)
    check("Pipeline.process: Full Vision пропускает OCR и создаёт облака",
          not res.error and len(res.bubbles) == 1 and res.bubbles[0].translation == "Погнали!"
          and res.timings.get("ocr") == 0.0 and len(pipe.history) == 1)

    chap = tmp / "chapter"
    chap.mkdir()
    page_img.save(chap / "01.png")
    proj = Project.open(chap)
    studio_engine.prepare_page(pipe, proj, proj.pages[0])
    check("Studio prepare_page: Full Vision создаёт и переводит блоки страницы",
          proj.pages[0].status == "done" and len(proj.pages[0].blocks) == 1
          and proj.pages[0].blocks[0].translation == "Погнали!")
    pipe.close()


def test_dhash_cache_and_live_toggle() -> None:
    # Перцептивный dHash: одинаковые и почти одинаковые кадры совпадают, разные расходятся
    x = np.linspace(0, 255, 200, dtype=np.uint8)
    grad = np.tile(x, (160, 1))
    img_a = Image.fromarray(np.stack([grad, grad, grad], axis=-1), "RGB")
    img_a2 = img_a.copy()
    img_a2.putpixel((0, 0), (255, 0, 0))
    inv = 255 - grad
    img_b = Image.fromarray(np.stack([inv, inv, inv], axis=-1), "RGB")

    ha, ha2, hb = vision.dhash(img_a), vision.dhash(img_a2), vision.dhash(img_b)
    check("dhash + hamming: похожий кадр в пределах порога, другой кадр далёк",
          vision.hamming(ha, ha2) <= vision.DHASH_MAX_DIST and vision.hamming(ha, hb) > 20,
          f"same={vision.hamming(ha, ha2)} diff={vision.hamming(ha, hb)}")

    tmp = Path(tempfile.mkdtemp())
    cfg = Config(tmp / "config.json")
    cfg.update(source_lang="ja", target_lang="ru", translator="gemini", vision_mode="full", vision_in_live=False)
    cfg["translators"]["gemini"]["api_key"] = "test-key"

    calls = [0]

    class CountingVisionLLM:
        uses_llm = True
        title = "CountingVision"

        def translate(self, req: TranslateRequest) -> list[str]:
            calls[0] += 1
            req.vision_items = [{"box": [100, 100, 300, 500], "orig": "行くぞ", "tr": f"Кадр #{calls[0]}", "sfx": False}]
            return [f"Кадр #{calls[0]}"]

    pipe = Pipeline(cfg)
    pipe._translator = CountingVisionLLM()
    pipe._translator_key = "gemini"

    r1 = pipe.process(img_a, translate=True, live=False)
    r2 = pipe.process(img_a2, translate=True, live=False)
    r3 = pipe.process(img_b, translate=True, live=False)
    check("Full Vision dHash-кэш: повторный/похожий кадр не тратит запрос LLM, новый — вызывает",
          calls[0] == 2 and r1.cache_hits == 0 and r2.cache_hits == 1
          and r2.bubbles[0].translation == "Кадр #1" and r3.bubbles[0].translation == "Кадр #2",
          f"calls={calls[0]} hits={(r1.cache_hits, r2.cache_hits, r3.cache_hits)}")

    live_off = pipe._vision_mode(live=True)
    cfg["vision_in_live"] = True
    live_on = pipe._vision_mode(live=True)
    check("vision_in_live: по умолчанию Vision отключён в Live и включается настройкой",
          live_off == vision.VISION_OFF and live_on == vision.VISION_FULL,
          f"live_off={live_off} live_on={live_on}")
    pipe.close()


def test_snap_to_bubble() -> None:
    # 1. Белое облако [100..260, 80..200] на тёмном фоне, с чёрным текстом внутри;
    #    ИИ дал слегка неточную рамку (сдвинутую и великоватую)
    arr = np.full((300, 400, 3), 40, dtype=np.uint8)
    arr[80:200, 100:260] = 250
    arr[125:145, 130:220] = 20   # «строка текста» внутри облака
    loose = Box(85, 70, 190, 145)
    snapped = vision.snap_to_bubble(arr, loose, (250, 250, 250))
    check("snap_to_bubble: подтягивает неточную рамку к реальным границам облака",
          abs(snapped.x - 104) <= 6 and abs(snapped.y - 84) <= 6
          and abs(snapped.x2 - 256) <= 6 and abs(snapped.y2 - 196) <= 6,
          f"loose={loose} snapped={snapped}")

    # 2. Открытый белый лист без контура облака: защита от утечки сохраняет исходную рамку
    white = np.full((300, 400, 3), 255, dtype=np.uint8)
    white[120:140, 140:240] = 10
    kept = vision.snap_to_bubble(white, loose, (255, 255, 255))
    check("snap_to_bubble: не раздувает рамку на открытом белом листе без контура",
          kept == loose, f"kept={kept}")


def test_salvage_and_openai_and_studio_retranslate() -> None:
    # 1. Спасение закрытых объектов из оборванного JSON Full Vision
    truncated = (
        '```json\n'
        '{"source_language": "ko", "items": [\n'
        '  {"box": [10, 10, 100, 100], "orig": "안녕", "tr": "Привет", "sfx": false},\n'
        '  {"box": [10, 200, 100, 300], "orig": "세상", "tr": "Мир", "sfx": false},\n'
        '  {"box": [10, 400, 100, 500], "orig": "잘려'
    )
    items, detected, _ = parse_full_vision(truncated)
    check("parse_full_vision: спасает закрытые объекты из оборванного JSON",
          detected == "ko" and len(items) == 2 and items[0]["tr"] == "Привет" and items[1]["tr"] == "Мир",
          f"detected={detected!r} items={items}")

    # 2. OpenAICompatTranslator: content в виде списка частей (и пустой ответ → TranslateError)
    class FakeResp:
        def __init__(self, payload: dict):
            self._payload = payload

        def json(self) -> dict:
            return self._payload

    oa = OpenAICompatTranslator({"base_url": "https://api.example.com/v1", "api_key": "k", "model": "m"})
    oa._post = lambda *a, **kw: FakeResp({
        "choices": [{
            "message": {"content": [
                {"type": "text", "text": '{"translations": ['},
                {"type": "text", "text": None},
                {"type": "image_url", "text": "ignored"},
                {"type": "text", "text": '"Ок"]}'},
            ]},
            "finish_reason": "stop",
        }],
    })
    raw_list, cut = oa._ask_raw(TranslateRequest(texts=["Hi"], src="en", tgt="ru"))
    check("OpenAICompatTranslator: собирает content-массив из text-частей",
          raw_list == '{"translations": ["Ок"]}' and not cut, f"raw={raw_list!r}")

    oa._post = lambda *a, **kw: FakeResp({"choices": [{"message": {"content": None}, "finish_reason": "stop"}]})
    empty_err = False
    try:
        oa._ask_raw(TranslateRequest(texts=["Hi"], src="en", tgt="ru"))
    except TranslateError:
        empty_err = True
    check("OpenAICompatTranslator: пустой/null content даёт понятную TranslateError", empty_err)

    # 3. Студия Full Vision: всегда screen=False и retranslate=True обходит dHash-кэш
    tmp = Path(tempfile.mkdtemp())
    cfg = Config(tmp / "config.json")
    cfg.update(source_lang="ja", target_lang="ru", translator="gemini",
               vision_mode="full", content_mode="screen")
    cfg["translators"]["gemini"]["api_key"] = "test-key"
    seen_calls: list[bool] = []
    seen_hist: list[list[tuple[str, str]]] = []

    class StudioVisionLLM:
        uses_llm = True
        title = "StudioVision"

        def translate(self, req: TranslateRequest) -> list[str]:
            seen_calls.append(req.screen)
            seen_hist.append(list(req.history))
            n = len(seen_calls)
            req.vision_items = [{"box": [100, 100, 300, 500], "orig": "行くぞ", "tr": f"Дубль {n}", "sfx": False}]
            return [f"Дубль {n}"]

    pipe = Pipeline(cfg)
    pipe._translator = StudioVisionLLM()
    pipe._translator_key = "gemini"
    pipe._sync_title()
    pipe.history.append(("前の台詞", "Предыдущая реплика"))
    chap = tmp / "chapter"
    chap.mkdir()
    Image.new("RGB", (400, 600), (245, 245, 245)).save(chap / "01.png")
    proj = Project.open(chap)
    studio_engine.prepare_page(pipe, proj, proj.pages[0])
    studio_engine.prepare_page(pipe, proj, proj.pages[0], retranslate=True)
    check("Studio Full Vision: использует screen=False, retranslate=True переводит заново и не засоряет историю",
          seen_calls == [False, False] and proj.pages[0].blocks[0].translation == "Дубль 2"
          and list(pipe.history) == [("前の台詞", "Предыдущая реплика"), ("行くぞ", "Дубль 2")]
          and all(src != "行くぞ" for src, _ in seen_hist[1]),
          f"seen_calls={seen_calls} hist={list(pipe.history)!r} seen_hist={seen_hist!r}")
    pipe.close()


def test_audit_pass2_fixes_and_security() -> None:
    tmp = Path(tempfile.mkdtemp())

    # 1. Студия Full Vision: неудачный retranslate НЕ стирает существующие блоки и ручные правки
    cfg = Config(tmp / "cfg1.json")
    cfg.update(source_lang="ja", target_lang="ru", translator="gemini", vision_mode="full")
    cfg["translators"]["gemini"]["api_key"] = "test-key"
    mode = ["ok"]

    class FlakyVisionLLM:
        uses_llm = True
        title = "FlakyVision"

        def translate(self, req: TranslateRequest) -> list[str]:
            if mode[0] == "fail":
                raise TranslateError("network down")
            req.vision_items = [{"box": [100, 100, 300, 500], "orig": "行くぞ", "tr": "Пошли!", "sfx": False}]
            return ["Пошли!"]

    pipe = Pipeline(cfg)
    pipe._translator = FlakyVisionLLM()
    pipe._translator_key = "gemini"
    chap = tmp / "chap_keep"
    chap.mkdir()
    Image.new("RGB", (400, 600), (245, 245, 245)).save(chap / "01.png")
    proj = Project.open(chap)
    studio_engine.prepare_page(pipe, proj, proj.pages[0])
    proj.pages[0].blocks[0].translation = "Ручная правка"
    mode[0] = "fail"
    studio_engine.prepare_page(pipe, proj, proj.pages[0], retranslate=True)
    check("Studio Full Vision: ошибка при retranslate сохраняет прежние блоки и ручные правки",
          proj.pages[0].status == "error" and len(proj.pages[0].blocks) == 1
          and proj.pages[0].blocks[0].translation == "Ручная правка",
          f"status={proj.pages[0].status} blocks={len(proj.pages[0].blocks)}")
    pipe.close()

    # 2. Частичный ответ Full Vision: предупреждение в error, НЕ кэшируется в _vision_cache, в Студии status='error'
    cfg2 = Config(tmp / "cfg2.json")
    cfg2.update(source_lang="ko", target_lang="ru", translator="gemini", vision_mode="full")
    cfg2["translators"]["gemini"]["api_key"] = "test-key"
    trunc_calls = [0]

    class TruncatingGemini(GeminiTranslator):
        def _ask_raw(self, req: TranslateRequest) -> tuple[str, bool]:
            trunc_calls[0] += 1
            return ('{"source_language": "ko", "items": ['
                    '{"box": [10, 10, 100, 100], "orig": "안녕", "tr": "Привет", "sfx": false},'
                    '{"box": [10, 200, 100, 300], "orig": "잘려'), True

    pipe2 = Pipeline(cfg2)
    pipe2._translator = TruncatingGemini({"api_key": "k"})
    pipe2._translator_key = "gemini"
    img_t = Image.new("RGB", (400, 600), (240, 240, 240))
    r_first = pipe2.process(img_t, translate=True)
    r_second = pipe2.process(img_t, translate=True)
    check("Full Vision: оборванный ответ показывает предупреждение, сохраняет спасённые облака и не кэшируется",
          bool(r_first.error) and len(r_first.bubbles) == 1 and r_first.bubbles[0].translation == "Привет"
          and trunc_calls[0] == 2 and r_second.cache_hits == 0,
          f"err={r_first.error!r} calls={trunc_calls[0]} hits={r_second.cache_hits}")

    chap2 = tmp / "chap_trunc"
    chap2.mkdir()
    img_t.save(chap2 / "01.png")
    proj2 = Project.open(chap2)
    studio_engine.prepare_page(pipe2, proj2, proj2.pages[0])
    check("Studio Full Vision: оборванная страница получает status='error' и partial=True",
          proj2.pages[0].status == "error" and proj2.pages[0].partial
          and bool(proj2.pages[0].error) and len(proj2.pages[0].blocks) == 1,
          f"status={proj2.pages[0].status} partial={proj2.pages[0].partial} err={proj2.pages[0].error!r}")

    # Повторный «Перевести главу» (retranslate=False) на частичной странице: добирает пропущенные блоки,
    # сохраняя ручные правки оригинала/перевода/угла И не теряя отредактированный блок, пропущенный новым проходом
    from app.studio.project import Block
    proj2.pages[0].blocks[0].source = "Исправленный оригинал"
    proj2.pages[0].blocks[0].translation = "Ручная правка на частичной"
    proj2.pages[0].blocks[0].angle = 12.0
    extra_edited = Block.new(Box(200, 420, 120, 80), source="Пропущенная реплика", translation="Её ручная правка")
    proj2.pages[0].blocks.append(extra_edited)

    class CompleteGemini(GeminiTranslator):
        def _ask_raw(self, req: TranslateRequest) -> tuple[str, bool]:
            return (json.dumps({
                "source_language": "ko",
                "items": [
                    {"box": [10, 10, 100, 100], "orig": "안녕", "tr": "Привет", "sfx": False},
                    {"box": [10, 200, 100, 300], "orig": "세상", "tr": "Мир", "sfx": False},
                ],
            }), False)

    pipe2._translator = CompleteGemini({"api_key": "k"})
    studio_engine.prepare_page(pipe2, proj2, proj2.pages[0], retranslate=False)
    check("Studio Full Vision: повтор частичной страницы хранит правки оригинала/перевода/угла и не теряет блоки",
          proj2.pages[0].status == "done" and not proj2.pages[0].partial
          and len(proj2.pages[0].blocks) == 3
          and proj2.pages[0].blocks[0].source == "Исправленный оригинал"
          and proj2.pages[0].blocks[0].translation == "Ручная правка на частичной"
          and proj2.pages[0].blocks[0].angle == 12.0
          and proj2.pages[0].blocks[1].translation == "Мир"
          and proj2.pages[0].blocks[2].translation == "Её ручная правка",
          f"status={proj2.pages[0].status} partial={proj2.pages[0].partial} "
          f"blocks={[(b.source, b.translation, b.angle) for b in proj2.pages[0].blocks]}")

    # Ручной блок поверх облака при слиянии частичной страницы не даёт дубль поверх авто-блока
    manual_blk = Block.new(Box(80, 6, 40, 54), source="세상", translation="Ручной поверх облака", manual=True)
    auto_a = Block.new(Box(4, 6, 36, 54), source="안녕", translation="Привет")
    auto_b = Block.new(Box(80, 6, 40, 54), source="세상", translation="Мир")
    merged = studio_engine._merge_manual_edits([manual_blk], [auto_a, auto_b])
    check("Studio _merge_manual_edits: ручной блок поверх облака заменяет перекрытый авто-блок без дубля",
          len(merged) == 2 and [b.translation for b in merged] == ["Привет", "Ручной поверх облака"],
          f"merged={[(b.translation, b.manual) for b in merged]}")

    # Студия OCR: prepare_page(..., reset=True) (как «Перевести заново» для главы) обходит кэш и контекст
    cfg_ocr = Config(tmp / "cfg_studio_reset.json")
    cfg_ocr.update(source_lang="en", target_lang="ru", translator="google_free", vision_mode="off")
    pipe_ocr = Pipeline(cfg_ocr)
    ocr_calls = [0]
    ocr_hists: list[list[tuple[str, str]]] = []

    class ResetCountingTr:
        uses_llm = False
        title = "ResetCounting"

        def translate(self, req: TranslateRequest) -> list[str]:
            ocr_calls[0] += 1
            ocr_hists.append(list(req.history))
            return [f"Перевод #{ocr_calls[0]}" for _ in req.texts]

    pipe_ocr._translator = ResetCountingTr()
    pipe_ocr._translator_key = "google_free"
    pipe_ocr._sync_title()
    pipe_ocr.history.append(("Prev", "Ранее"))
    chap_rst = tmp / "chap_reset"
    chap_rst.mkdir()
    img_t.save(chap_rst / "01.png")
    proj_rst = Project.open(chap_rst)
    proj_rst.pages[0].status = "done"
    proj_rst.pages[0].blocks = [Block.new(Box(10, 10, 100, 40), source="Hello", translation="")]
    studio_engine.prepare_page(pipe_ocr, proj_rst, proj_rst.pages[0], retranslate=False, reset=False)
    studio_engine.prepare_page(pipe_ocr, proj_rst, proj_rst.pages[0], retranslate=False, reset=True)
    check("Studio OCR: prepare_page(reset=True) обходит кэш и не передаёт прежний перевод в историю",
          ocr_calls[0] == 2
          and proj_rst.pages[0].blocks[0].translation == "Перевод #2"
          and list(pipe_ocr.history) == [("Prev", "Ранее"), ("Hello", "Перевод #2")]
          and ocr_hists[1] == [("Prev", "Ранее")],
          f"calls={ocr_calls[0]} tr={proj_rst.pages[0].blocks[0].translation!r} hist={list(pipe_ocr.history)!r} hists={ocr_hists!r}")
    pipe_ocr.close()
    pipe2.close()

    # 3. Переключение тайтла во время перевода: реплики уходят в исходный тайтл A, а не в тайтл B
    old_titles_dir = titles.TITLES_DIR
    try:
        titles.TITLES_DIR = tmp / "titles_switch"
        ta = titles.create("Тайтл A")
        tb = titles.create("Тайтл B")
        cfg3 = Config(tmp / "cfg3.json")
        cfg3.update(source_lang="ja", target_lang="ru", translator="gemini",
                    vision_mode="full", active_title=ta.id)
        cfg3["translators"]["gemini"]["api_key"] = "test-key"

        class SwitchingLLM:
            uses_llm = True
            title = "Switching"

            def translate(self, req: TranslateRequest) -> list[str]:
                # Имитируем переключение тайтла пользователем в середине перевода
                cfg3["active_title"] = tb.id
                req.vision_items = [{"box": [50, 50, 250, 250], "orig": "台詞A", "tr": "Реплика А", "sfx": False}]
                return ["Реплика А"]

        pipe3 = Pipeline(cfg3)
        pipe3._translator = SwitchingLLM()
        pipe3._translator_key = "gemini"
        pipe3.process(Image.new("RGB", (400, 400), (245, 245, 245)), translate=True)
        ta_after = titles.load(ta.id)
        tb_after = titles.load(tb.id)
        check("Pipeline: смена active_title во время перевода сохраняет реплики в исходный тайтл",
              ta_after is not None and tb_after is not None
              and len(ta_after.history) == 1 and ta_after.history[0][1] == "Реплика А"
              and len(tb_after.history) == 0,
              f"A={list(ta_after.history) if ta_after else None} B={list(tb_after.history) if tb_after else None}")
        pipe3.close()
    finally:
        titles.TITLES_DIR = old_titles_dir

    # 4. Защита API-ключа при http:// на внешний сервер (но разрешён localhost / LAN / https://)
    check("is_local_http_url: различает https, локальный/LAN http и внешний http",
          is_local_http_url("https://api.openai.com/v1")
          and is_local_http_url("http://localhost:11434/v1")
          and is_local_http_url("http://127.0.0.1:1234/v1")
          and is_local_http_url("http://192.168.1.50:11434/v1")
          and not is_local_http_url("http://api.openai.com/v1")
          and not is_local_http_url("http://8.8.8.8:8080/v1"))
    oa_http = OpenAICompatTranslator({"base_url": "http://api.example.com/v1", "api_key": "sk-secret", "model": "m"})
    blocked_http = False
    try:
        oa_http._ask_raw(TranslateRequest(texts=["Hi"], src="en", tgt="ru"))
    except TranslateError:
        blocked_http = True
    check("OpenAICompatTranslator: блокирует отправку API-ключа по внешнему http://", blocked_http)

    # 5. Шифрование API-ключей в config.json через Windows DPAPI и автомиграция старого открытого ключа
    if sys.platform == "win32":
        cpath = tmp / "secret_cfg.json"
        c = Config(cpath)
        c["translators"]["gemini"]["api_key"] = "AIza-super-secret-123"
        c["translators"]["papago"]["client_secret"] = "papago-secret-456"
        c.save()
        raw_disk = cpath.read_text(encoding="utf-8")
        c_reloaded = Config(cpath)
        check("Config DPAPI: API-ключи шифруются на диске и прозрачно расшифровываются при загрузке",
              "AIza-super-secret-123" not in raw_disk
              and "papago-secret-456" not in raw_disk
              and "dpapi:" in raw_disk
              and c_reloaded["translators"]["gemini"]["api_key"] == "AIza-super-secret-123"
              and c_reloaded["translators"]["papago"]["client_secret"] == "papago-secret-456")

        legacy_path = tmp / "legacy_cfg.json"
        legacy_path.write_text(json.dumps({"translators": {"claude": {"api_key": "sk-ant-legacy"}}}), encoding="utf-8")
        c_leg = Config(legacy_path)
        migrated_disk = legacy_path.read_text(encoding="utf-8")
        check("Config DPAPI: старый открытый ключ автомигрируется в зашифрованный вид",
              c_leg["translators"]["claude"]["api_key"] == "sk-ant-legacy"
              and "sk-ant-legacy" not in migrated_disk and "dpapi:" in migrated_disk)

        # Сбой расшифровки DPAPI (чужой ПК/пользователь): пусто в памяти, но шифротекст на диске НЕ затирается
        foreign_blob = "dpapi:bm90LWEtdmFsaWQtZHBhcGktYmxvYg=="
        foreign_path = tmp / "foreign_cfg.json"
        foreign_path.write_text(
            json.dumps({"translators": {"gemini": {"api_key": foreign_blob}}, "theme": "light"}),
            encoding="utf-8",
        )
        c_for = Config(foreign_path)
        c_for["theme"] = "dark"
        c_for.save()
        saved_after_other_edit = json.loads(foreign_path.read_text(encoding="utf-8"))
        c_for["translators"]["gemini"]["api_key"] = "new-key-789"
        c_for.save()
        saved_after_new_key = json.loads(foreign_path.read_text(encoding="utf-8"))
        check("Config DPAPI: сбой расшифровки сохраняет прежний шифротекст, пока не введён новый ключ",
              c_for["translators"]["gemini"]["api_key"] == "new-key-789"
              and saved_after_other_edit["translators"]["gemini"]["api_key"] == foreign_blob
              and saved_after_new_key["translators"]["gemini"]["api_key"] != foreign_blob
              and saved_after_new_key["translators"]["gemini"]["api_key"].startswith("dpapi:"),
              f"kept={saved_after_other_edit['translators']['gemini']['api_key']!r}")


def main() -> int:
    test_image_prep_and_tiling()
    test_parse_and_dedupe()
    test_multimodal_providers_and_fallback()
    test_pipeline_and_studio_full_vision()
    test_dhash_cache_and_live_toggle()
    test_snap_to_bubble()
    test_salvage_and_openai_and_studio_retranslate()
    test_audit_pass2_fixes_and_security()
    failed = [r for r in rows if not r[0]]
    print(f"failed: {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
