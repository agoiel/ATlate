"""Проверка внутри собранного exe: то, что кладётся в сборку отдельными файлами, нашлось.

Собирается PyInstaller с теми же параметрами для данных, что и программа (см. release.yml):

    python -m PyInstaller --noconfirm --onedir --name frozen_check --add-data "libs;libs" ^
        --collect-data pyphen tools/frozen_check.py
    dist/frozen_check/frozen_check.exe

* FriBiDi из libs подгружается (app/__init__.py) — сложная вёрстка Pillow включена;
* словари переносов Pyphen на месте;
* одна копия программы: второй запуск находит первый (QtNetwork в сборке);
* «Голос в чат» (с --voice ПАПКА_МОДЕЛИ [WAV]): запись звука (PortAudio) и распознавание речи
  работают в сборке — CTranslate2, VAD (onnxruntime) и токенизатор нашлись, а PyAV не нужен.
Код возврата 1, если что-то не нашлось.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")    # собранный exe пишет в консоль в кодировке системы
if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app  # noqa: E402,F401 — подгружает FriBiDi до Pillow
import pyphen  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402 — как в Студии (features грузит модуль по имени,
                                             # и PyInstaller его без ImageFont в сборку не кладёт)


def _shaped(word: str, font_name: str) -> bool:
    """Слово рисуется иначе, чем простой вёрсткой, — значит, буквы соединены и стоят как надо."""
    def shot(font) -> bytes:
        im = Image.new("L", (260, 90), 0)
        ImageDraw.Draw(im).text((10, 10), word, font=font, fill=255)
        return im.tobytes()
    try:
        return shot(ImageFont.truetype(font_name, 40)) != shot(
            ImageFont.truetype(font_name, 40, layout_engine=ImageFont.Layout.BASIC))
    except OSError:
        return False


rows = [("собрано PyInstaller", bool(getattr(sys, "frozen", False))),
        ("FriBiDi подхватился — сложная вёрстка включена", bool(ImageFont.core.HAVE_RAQM)),
        ("арабский текст сверстан (Segoe UI)", _shaped("تذهب", "segoeui.ttf" if sys.platform == "win32"
                                                         else "DejaVuSans.ttf")),
        ("словари переносов на месте", "ru" in pyphen.LANGUAGES and "de" in pyphen.LANGUAGES)]


def _voice(model_dir: str, wav: str) -> list[tuple[str, bool]]:
    import numpy as np

    from app import voice
    out = [("«Голос в чат»: распознавание и запись звука есть в сборке", voice.available())]
    try:
        import sounddevice  # noqa: F401 — PortAudio подгружается при импорте
        out.append(("PortAudio подхватился", True))
    except Exception as e:  # noqa: BLE001
        print("     sounddevice:", e)
        out.append(("PortAudio подхватился", False))
    real_model_dir = voice.model_dir
    voice.model_dir = lambda _name: Path(model_dir)
    rec = voice.Recognizer()
    try:
        if wav:
            import wave
            with wave.open(wav) as w:
                a = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
                a = voice.resample(a, w.getframerate())
            h = rec.recognize(a, "base", "ru", "en")
            print(f"     распознано: {h.lang} {h.text!r}")
            out.append(("речь распознаётся (CTranslate2, VAD, токенизатор)", bool(h.text) and h.lang == "en"))
        else:
            noise = (np.random.default_rng(1).standard_normal(16000 * 2) * 0.05).astype(np.float32)
            lang, _p, _all = rec._load("base").detect_language(noise)
            out.append(("модель распознавания загружается и работает (CTranslate2)", bool(lang)))
        out.append(("тишина — пусто (VAD на месте)", rec.recognize(np.zeros(32000, np.float32), "base", "ru", "en").text == ""))
    except Exception as e:  # noqa: BLE001
        print("     распознавание:", type(e).__name__, e)
        out.append(("речь распознаётся (CTranslate2, VAD, токенизатор)", False))
    finally:
        voice.model_dir = real_model_dir
        rec.unload()
    out.append(("PyAV не попал в сборку (не нужен)", "av" not in sys.modules or not getattr(sys.modules["av"], "__file__", None)))
    return out


def _tinyasr(models_dir: str, wav: str) -> list[tuple[str, bool]]:
    import numpy as np

    from app import tinyasr, voice
    out = [("TinyASR: tinyasr.dll подхватилась в сборке", tinyasr.available())]
    if not tinyasr.available():
        return out
    real_dir = voice.MODELS_DIR
    voice.MODELS_DIR = Path(models_dir).parent
    rec = voice.Recognizer()
    try:
        if wav:
            import wave
            with wave.open(wav) as w:
                a = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
                a = voice.resample(a, w.getframerate())
            h = rec.recognize(a, "tinyasr", "ru", "en")
            print(f"     TinyASR распознано: {h.lang} {h.text!r}")
            out.append(("TinyASR: речь распознаётся (tinyasr.dll + tinylid + VAD)",
                        bool(h.text) and h.lang == "en" and "bridge" in h.text.lower()))
        out.append(("TinyASR: тишина — пусто", rec.recognize(np.zeros(32000, np.float32), "tinyasr", "ru", "en").text == ""))
    except Exception as e:  # noqa: BLE001
        print("     TinyASR:", type(e).__name__, e)
        out.append(("TinyASR: речь распознаётся (tinyasr.dll + tinylid + VAD)", False))
    finally:
        voice.MODELS_DIR = real_dir
        rec.unload()
    return out


def _single() -> list[tuple[str, bool]]:
    """Одна копия программы (app/single.py) работает в сборке: QtNetwork на месте."""
    import uuid

    from PySide6.QtCore import QCoreApplication

    from app import single
    _qapp = QCoreApplication.instance() or QCoreApplication(sys.argv)   # noqa: F841
    name = "ATlate-frozen-" + uuid.uuid4().hex[:8]
    ok = single.claim(lambda: None, name) and single.ask_running(name, 1000)
    single.release()
    return [("одна копия программы: локальный канал работает (QtNetwork)", bool(ok))]


def _onnx_ocr() -> list[tuple[str, bool]]:
    """Спец-OCR для манги (ONNX) и генератор QR (segno) доступны в собранном exe."""
    from app.ocr import create_ocr, onnx_available
    from app.ocr.onnx_backend import OnnxOcrBackend
    ok_onnx = onnx_available() and isinstance(create_ocr("onnx", {}), OnnxOcrBackend)
    try:
        import segno
        ok_qr = len(segno.make("atlate-sync://127.0.0.1:1?t=x").matrix) >= 21
    except Exception:  # noqa: BLE001
        ok_qr = False
    return [
        ("спец-OCR (ONNX): onnxruntime и OnnxOcrBackend на месте", ok_onnx),
        ("синхронизация: генератор QR-кодов (segno) на месте", ok_qr),
    ]


rows += _single()
rows += _onnx_ocr()
if "--voice" in sys.argv:
    i = sys.argv.index("--voice")
    wav = sys.argv[i + 2] if len(sys.argv) > i + 2 and not sys.argv[i + 2].startswith("--") else ""
    rows += _voice(sys.argv[i + 1], wav)
if "--tinyasr" in sys.argv:
    i = sys.argv.index("--tinyasr")
    wav = sys.argv[i + 2] if len(sys.argv) > i + 2 and not sys.argv[i + 2].startswith("--") else ""
    rows += _tinyasr(sys.argv[i + 1], wav)
for name, ok in rows:
    print(f"{'OK  ' if ok else 'FAIL'} {name}")
print(f"FriBiDi: {app.fribidi or 'не загружался'}")
failed = sum(not ok for _, ok in rows)
print(f"failed: {failed}")
sys.exit(1 if failed else 0)
