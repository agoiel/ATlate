"""Проверка спец-OCR для манги на ONNX: DBNet-детектор, CTC-декодер, manga-ocr токены, SHA-256 загрузчик.

    python tools/test_onnx_ocr.py out/

Код возврата 1 при ошибках.
"""

from __future__ import annotations

import hashlib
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

import requests  # noqa: E402

from app.ocr import create_ocr, onnx_available  # noqa: E402
from app.ocr import models as ocr_models  # noqa: E402
from app.ocr.base import OcrError  # noqa: E402
from app.ocr.onnx_backend import (OnnxOcrBackend, ctc_decode, decode_manga_tokens,  # noqa: E402
                                  detect_boxes)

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


def main() -> int:
    test_detect_and_decoders()
    test_catalog_and_sha256_downloader()
    failed = [r for r in rows if not r[0]]
    print(f"failed: {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
