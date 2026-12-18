"""Проверка спец-OCR для манги на ONNX: DBNet-детектор, CTC-декодер, manga-ocr токены, SHA-256 загрузчик.

    python tools/test_onnx_ocr.py out/

Код возврата 1 при ошибках.
"""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import time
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

import requests  # noqa: E402

from app.config import Config  # noqa: E402
from app.ocr import create_ocr, onnx_available  # noqa: E402
from app.ocr import models as ocr_models  # noqa: E402
from app.ocr.base import OcrError  # noqa: E402
from app.ocr.onnx_backend import (OnnxOcrBackend, ctc_decode, decode_manga_tokens,  # noqa: E402
                                  detect_boxes)
from app.pipeline import Pipeline  # noqa: E402

rows: list[tuple[bool, str]] = []


def check(name: str, ok: bool, details: str = "") -> None:
    rows.append((bool(ok), name))
    print(f"{'OK  ' if ok else 'FAIL'} {name:66} {details}", flush=True)


def test_detect_and_decoders() -> None:
    # 1. DBNet detect_boxes на синтетической вероятностной карте с двумя текстовыми блоками
    pm = np.zeros((1, 1, 200, 300), dtype=np.float32)
    pm[0, 0, 20:50, 30:140] = 0.9
    pm[0, 0, 120:160, 150:260] = 0.85
    pm[0, 0, 5:7, 5:7] = 0.2   # ниже порога — должен быть отброшен
    boxes = detect_boxes(pm, orig_w=600, orig_h=400, thresh=0.3, box_thresh=0.5)
    check("detect_boxes: находит 2 текстовые области в исходных координатах",
          len(boxes) == 2 and boxes[0].y < boxes[1].y
          and 40 <= boxes[0].x <= 70 and 280 <= boxes[1].x <= 320,
          str(boxes))

    # 2. CTC greedy decoding (индекс 0 = blank, повторы схлопываются)
    charset = ["a", "b", "c", " "]
    seq = [0, 1, 1, 0, 2, 2, 2, 0, 1, 3]    # -> "a" + "b" + "a" + "c"
    logits = np.full((1, len(seq), len(charset) + 1), -5.0, dtype=np.float32)
    for t, idx in enumerate(seq):
        logits[0, t, idx] = 5.0
    text, conf = ctc_decode(logits, charset)
    check("ctc_decode: схлопывает повторы и пропускает blank",
          text == "abac" and conf > 0.95, f"{text!r} conf={conf:.3f}")

    # 3. manga-ocr WordPiece декодирование
    vocab = ["[PAD]", "[UNK]", "[CLS]", "[SEP]", "お", "##い", "！", "テスト"]
    decoded = decode_manga_tokens([2, 4, 5, 6, 3, 7], vocab)
    check("decode_manga_tokens: убирает ##, спецтокены и останавливается на EOS",
          decoded == "おい！", repr(decoded))


def test_catalog_and_sha256_downloader() -> None:
    check("module_for_lang: ja→manga_ocr, ko→paddle_ko, zh→paddle_zh, en→paddle_latin",
          ocr_models.module_for_lang("ja") == "manga_ocr"
          and ocr_models.module_for_lang("ko") == "paddle_ko"
          and ocr_models.module_for_lang("zh-tw") == "paddle_zh"
          and ocr_models.module_for_lang("en") == "paddle_latin")
    check("onnx_available: onnxruntime доступен в окружении", onnx_available())
    check("create_ocr('onnx'): возвращает OnnxOcrBackend", isinstance(create_ocr("onnx", {}), OnnxOcrBackend))

    # Проверка SHA-256 при скачивании через подменённую HTTP-сессию
    tmp = Path(tempfile.mkdtemp())
    good_payload = b"dummy-onnx-binary-content"
    good_sha = hashlib.sha256(good_payload).hexdigest()

    fake_mod = ocr_models.OcrModuleInfo(
        id="test_mod", title="Test", repo="example/repo", mb=1,
        files=(ocr_models.ModelFile("m.onnx", "m.onnx", good_sha),),
        needs_detector=False,
    )
    ocr_models.OCR_MODULES["test_mod"] = fake_mod

    class _FakeResp:
        def __init__(self, data: bytes):
            self._data = data
            self.headers = {"Content-Length": str(len(data))}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def raise_for_status(self):
            pass

        def iter_content(self, _size):
            yield self._data

    class _FakeSession:
        payload = good_payload

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, _url, **_kw):
            return _FakeResp(self.payload)

    real_session = requests.Session
    requests.Session = _FakeSession
    try:
        ocr_models.download_model("test_mod", base_dir=tmp)
        check("download_model: проходит при верной SHA-256 и помечает модуль готовым",
              ocr_models.model_ready("test_mod", base_dir=tmp))

        ocr_models.delete_model("test_mod", base_dir=tmp)
        check("delete_model: удаляет модуль", not ocr_models.model_ready("test_mod", base_dir=tmp))

        _FakeSession.payload = b"corrupted-bytes"
        rejected = False
        try:
            ocr_models.download_model("test_mod", base_dir=tmp)
        except OcrError:
            rejected = True
        check("download_model: отклоняет битый SHA-256 и не оставляет .part",
              rejected and not ocr_models.model_ready("test_mod", base_dir=tmp)
              and not (tmp / "test_mod.part").exists())
    finally:
        requests.Session = real_session
        ocr_models.OCR_MODULES.pop("test_mod", None)

    # Проверка фолбэка, когда модель не скачана
    backend = OnnxOcrBackend({}, base_dir=tmp)
    called_fallback = []
    backend._fallback_recognize = lambda img, lang: (called_fallback.append(lang), [])[1]
    backend.recognize(Image.new("RGB", (100, 100), "white"), "ja")
    check("OnnxOcrBackend: при отсутствии скачанной модели откатывается на фолбэк",
          called_fallback == ["ja"])


def test_speed_optimizations() -> None:
    tmp = Path(tempfile.mkdtemp())
    cfg = Config(tmp / "config.json")
    cfg.update(ocr_engine="onnx", ocr_mode="max", parallel_ocr=True)

    # 1. Pipeline.recognize: 1 проход при готовом ONNX-модуле (даже в mode='max') и 3 прохода при фолбэке
    pipe = Pipeline(cfg)
    backend = OnnxOcrBackend(cfg, base_dir=tmp)
    rec_calls: list[str] = []
    backend.prefers_single_pass = lambda _lang: True
    backend.recognize = lambda _img, lang: (rec_calls.append(lang), [])[1]
    pipe._ocr = backend
    pipe._ocr_name = "onnx"
    img = Image.new("RGB", (200, 120), "white")
    _, passes_ready, _, _ = pipe.recognize(img, "ja", "max", parallel=True)
    backend.prefers_single_pass = lambda _lang: False
    rec_calls.clear()
    _, passes_fb, _, _ = pipe.recognize(img, "ja", "thorough", parallel=False)
    check("Pipeline.recognize: ONNX с готовой моделью идёт в 1 проход, при фолбэке — в 3",
          len(passes_ready) == 1 and len(passes_fb) == 3 and len(rec_calls) == 3,
          f"ready={len(passes_ready)}, fb={len(passes_fb)}")
    pipe.close()

    # 2. Параллельное распознавание кропов сохраняет порядок чтения
    class _FakeInp:
        def __init__(self, name: str):
            self.name = name

    class _FakeDet:
        def get_inputs(self):
            return [_FakeInp("x")]

        def run(self, _out, _feed):
            pm = np.zeros((1, 1, 150, 100), dtype=np.float32)
            pm[0, 0, 10:30, 10:90] = 0.9
            pm[0, 0, 60:80, 10:90] = 0.9
            pm[0, 0, 110:130, 10:90] = 0.9
            return [pm]

    par_backend = OnnxOcrBackend({"parallel_ocr": True}, base_dir=tmp)
    par_backend._sessions["detector"] = _FakeDet()
    page = Image.new("RGB", (100, 150), (0, 0, 0))
    page.paste((50, 50, 50), (0, 0, 100, 50))
    page.paste((150, 150, 150), (0, 50, 100, 100))
    page.paste((240, 240, 240), (0, 100, 100, 150))

    def fake_paddle(crop: Image.Image, _mod_id: str, _mod_dir: Path) -> tuple[str, float]:
        mean_v = float(np.asarray(crop).mean())
        if mean_v < 100:
            time.sleep(0.03)
            return "FIRST", 0.99
        if mean_v < 200:
            time.sleep(0.01)
            return "SECOND", 0.98
        return "THIRD", 0.97

    real_ready = ocr_models.model_ready
    ocr_models.model_ready = lambda _mid, _base=None: True
    par_backend._recognize_paddle_crop = fake_paddle
    try:
        lines = par_backend.recognize(page, "ko")
    finally:
        ocr_models.model_ready = real_ready
    check("OnnxOcrBackend.recognize: параллельные кропы сохраняют порядок чтения",
          [ln.text for ln in lines] == ["FIRST", "SECOND", "THIRD"],
          str([ln.text for ln in lines]))

    # 3. manga-ocr: досрочная остановка при зацикливании одного токена (не все 160 шагов)
    dec_steps = [0]

    class _FakeEnc:
        def get_inputs(self):
            return [_FakeInp("pixel_values")]

        def run(self, _out, _feed):
            return [np.zeros((1, 4, 8), dtype=np.float32)]

    class _FakeLoopDec:
        def get_inputs(self):
            return [_FakeInp("input_ids"), _FakeInp("encoder_hidden_states")]

        def run(self, _out, feed):
            dec_steps[0] += 1
            seq_len = feed["input_ids"].shape[1]
            logits = np.full((1, seq_len, 6), -5.0, dtype=np.float32)
            logits[0, -1, 4] = 5.0   # всегда повторяет один и тот же токен "あ"
            return [logits]

    rep_backend = OnnxOcrBackend({}, base_dir=tmp)
    rep_backend._sessions["manga_enc"] = _FakeEnc()
    rep_backend._sessions["manga_dec"] = _FakeLoopDec()
    rep_backend._dicts["manga_vocab"] = ["[PAD]", "[UNK]", "[CLS]", "[SEP]", "あ", "い"]
    txt = rep_backend._recognize_manga_crop(Image.new("RGB", (40, 40), "white"), tmp)
    check("manga-ocr: досрочная остановка при зацикливании токенов",
          dec_steps[0] == 6 and txt == "あああああ",
          f"steps={dec_steps[0]} txt={txt!r}")


def main() -> int:
    test_detect_and_decoders()
    test_catalog_and_sha256_downloader()
    test_speed_optimizations()
    failed = [r for r in rows if not r[0]]
    print(f"failed: {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
