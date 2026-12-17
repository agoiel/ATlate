"""Менеджер опциональных ONNX-моделей спец-OCR для манги (без PyTorch).

Модели скачиваются один раз по кнопке из настроек в ``DATA_ROOT/models/ocr/<id>``
с проверкой SHA-256 контрольной суммы, атомарно через ``.part``-папку.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..config import DATA_ROOT
from ..i18n import tr
from .base import OcrError

OCR_MODELS_DIR = DATA_ROOT / "models" / "ocr"
HF = os.environ.get("HF_ENDPOINT", "https://huggingface.co").rstrip("/")


@dataclass(frozen=True)
class ModelFile:
    remote_path: str     # путь внутри репозитория Hugging Face
    local_name: str      # имя файла в локальной папке модуля
    sha256: str = ""     # ожидаемый SHA-256 (для бинарников .onnx)


@dataclass(frozen=True)
class OcrModuleInfo:
    id: str
    title: str
    repo: str
    mb: int
    files: tuple[ModelFile, ...]
    needs_detector: bool = True


OCR_MODULES: dict[str, OcrModuleInfo] = {
    "detector": OcrModuleInfo(
        id="detector",
        title="Детектор текста (PP-OCRv3)",
        repo="monkt/paddleocr-onnx",
        mb=3,
        files=(
            ModelFile("detection/v3/det.onnx", "det.onnx",
                      "ee40e80071ba3a320d4efda75f3e22047a7d049e9bf7bcaaf9daea23fc21b935"),
        ),
        needs_detector=False,
    ),
    "manga_ocr": OcrModuleInfo(
        id="manga_ocr",
        title="Японская манга (manga-ocr)",
        repo="l0wgear/manga-ocr-2025-onnx",
        mb=141,
        files=(
            ModelFile("encoder_model.onnx", "encoder_model.onnx",
                      "f87668ae0f62d6f032dac6b213e8c0fea84cd15895ac8cab624cc9a2f49d4a27"),
            ModelFile("decoder_model.onnx", "decoder_model.onnx",
                      "6b1fb216d542c4b2a4fa5b9d7ae3522081eb85fb959d2cecd28055af956a8a5e"),
            ModelFile("vocab.txt", "vocab.txt"),
        ),
    ),
    "paddle_ko": OcrModuleInfo(
        id="paddle_ko",
        title="Корейский (PP-OCRv5)",
        repo="monkt/paddleocr-onnx",
        mb=14,
        files=(
            ModelFile("languages/korean/rec.onnx", "rec.onnx",
                      "322f140154c820fcb83c3d24cfe42c9ec70dd1a1834163306a7338136e4f1eaa"),
            ModelFile("languages/korean/dict.txt", "dict.txt"),
        ),
    ),
    "paddle_zh": OcrModuleInfo(
        id="paddle_zh",
        title="Китайский (PP-OCRv5)",
        repo="monkt/paddleocr-onnx",
        mb=85,
        files=(
            ModelFile("languages/chinese/rec.onnx", "rec.onnx",
                      "26fa4f47060f58e25962b9af6beaee05c8182b90e026c4ecc6db165d9dfdc38a"),
            ModelFile("languages/chinese/dict.txt", "dict.txt"),
        ),
    ),
    "paddle_latin": OcrModuleInfo(
        id="paddle_latin",
        title="Латиница / Английский (PP-OCRv5)",
        repo="monkt/paddleocr-onnx",
        mb=8,
        files=(
            ModelFile("languages/latin/rec.onnx", "rec.onnx",
                      "614ffc2d6d3902d360fad7f1b0dd455ee45e877069d14c4e51a99dc4ef144409"),
            ModelFile("languages/latin/dict.txt", "dict.txt"),
        ),
    ),
}

USER_MODULES = ("manga_ocr", "paddle_ko", "paddle_zh", "paddle_latin")


def onnx_available() -> bool:
    """Установлен ли onnxruntime в текущей сборке."""
    try:
        return importlib.util.find_spec("onnxruntime") is not None
    except (ImportError, ValueError):
        return False


def module_for_lang(lang: str) -> str:
    """Какой ONNX-модуль распознаёт указанный код языка."""
    code = (lang or "").lower()
    if code == "ja":
        return "manga_ocr"
    if code == "ko":
        return "paddle_ko"
    if code.startswith("zh"):
        return "paddle_zh"
    return "paddle_latin"


def model_dir(module_id: str, base_dir: Path | None = None) -> Path:
    return Path(base_dir or OCR_MODELS_DIR) / module_id


def model_ready(module_id: str, base_dir: Path | None = None) -> bool:
    info = OCR_MODULES.get(module_id)
    if info is None:
        return False
    d = model_dir(module_id, base_dir)
    if not all((d / f.local_name).is_file() and (d / f.local_name).stat().st_size > 0 for f in info.files):
        return False
    if info.needs_detector and not model_ready("detector", base_dir):
        return False
    return True


def _download_single(info: OcrModuleInfo, base_dir: Path | None,
                     progress: Callable[[int, int], None] | None,
                     cancelled: Callable[[], bool] | None,
                     done_offset: int, total_est: int) -> int:
    import requests

    dest = model_dir(info.id, base_dir)
    tmp = dest.with_name(dest.name + ".part")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    done = done_offset
    try:
        with requests.Session() as http:
            for mf in info.files:
                url = f"{HF}/{info.repo}/resolve/main/{mf.remote_path}"
                h = hashlib.sha256()
                with http.get(url, stream=True, timeout=30) as r:
                    r.raise_for_status()
                    size = int(r.headers.get("Content-Length") or 0)
                    got = 0
                    with open(tmp / mf.local_name, "wb") as out_f:
                        for chunk in r.iter_content(1 << 20):
                            if cancelled is not None and cancelled():
                                raise OcrError(tr("Загрузка модели OCR отменена."))
                            if not chunk:
                                continue
                            out_f.write(chunk)
                            h.update(chunk)
                            got += len(chunk)
                            done += len(chunk)
                            if progress is not None:
                                progress(done, max(total_est, done))
                    if size and got != size:
                        raise OcrError(tr("Файл модели OCR скачался не полностью — попробуйте ещё раз."))
                if mf.sha256 and h.hexdigest().lower() != mf.sha256.lower():
                    raise OcrError(tr("Не совпала контрольная сумма файла модели OCR ({0}).", mf.local_name))
        shutil.rmtree(dest, ignore_errors=True)
        tmp.replace(dest)
        return done
    except OcrError:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    except Exception as e:  # noqa: BLE001 — сеть/диск
        shutil.rmtree(tmp, ignore_errors=True)
        raise OcrError(tr("Не удалось скачать модель OCR: {0}", e)) from e


def download_model(module_id: str, progress: Callable[[int, int], None] | None = None,
                   cancelled: Callable[[], bool] | None = None,
                   base_dir: Path | None = None) -> None:
    """Скачать ONNX-модуль (и при необходимости детектор текста) с проверкой SHA-256."""
    info = OCR_MODULES[module_id]
    queue: list[OcrModuleInfo] = []
    if info.needs_detector and not model_ready("detector", base_dir):
        queue.append(OCR_MODULES["detector"])
    queue.append(info)
    total_est = sum(m.mb for m in queue) * 1_000_000
    done = 0
    for m in queue:
        done = _download_single(m, base_dir, progress, cancelled, done, total_est)


def delete_model(module_id: str, base_dir: Path | None = None) -> None:
    shutil.rmtree(model_dir(module_id, base_dir), ignore_errors=True)
