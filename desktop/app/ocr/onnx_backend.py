"""Специализированный ONNX OCR для манги и манхвы (чистый onnxruntime + numpy + Pillow).

Не требует PyTorch и OpenCV — использует ``onnxruntime``, который уже входит в сборку ATlate.exe:
- Детекция текста: PP-OCRv3 DBNet (``det.onnx``).
- Японская манга (вертикальный текст, фуригана, стилизованные шрифты): ``manga-ocr`` (ViT + BERT ONNX).
- Корейский, китайский, латиница: PP-OCRv5 ``rec.onnx`` + CTC greedy decoding.
Если нужный модуль ещё не скачан — аккуратно откатывается на Windows OCR (если доступен).
"""

from __future__ import annotations

import os
import re
import sys
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image

from ..i18n import tr
from ..models import Box, TextLine
from . import models as ocr_models
from .base import OcrBackend, OcrError

_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32).reshape(1, 3, 1, 1)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32).reshape(1, 3, 1, 1)

_MANGA_BOS = 2
_MANGA_EOS = 3
_MANGA_MAX_REPEAT = 6
_MANGA_SPECIAL = {"[PAD]", "[UNK]", "[CLS]", "[SEP]", "[MASK]"}


def _prepare_det_input(img: Image.Image, max_side: int = 960) -> tuple[np.ndarray, float, float]:
    """Подготовить вход для DBNet-детектора: кратно 32, NCHW float32 с нормализацией ImageNet."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    ratio = 1.0
    if max(w, h) > max_side:
        ratio = max_side / max(w, h)
    rw = max(32, int(round(w * ratio / 32.0)) * 32)
    rh = max(32, int(round(h * ratio / 32.0)) * 32)
    resized = rgb.resize((rw, rh), Image.Resampling.BILINEAR)
    arr = np.asarray(resized, dtype=np.float32) / 255.0
    tensor = np.transpose(arr, (2, 0, 1))[None, ...]
    tensor = (tensor - _IMAGENET_MEAN) / _IMAGENET_STD
    return tensor, w / rw, h / rh


def detect_boxes(prob_map: np.ndarray, orig_w: int, orig_h: int,
                 thresh: float = 0.3, box_thresh: float = 0.5,
                 min_size: int = 4, unclip: float = 1.35) -> list[Box]:
    """Выделить рамки текста из вероятностной карты DBNet на чистом numpy (без OpenCV)."""
    pm = np.asarray(prob_map, dtype=np.float32)
    if pm.ndim == 4:
        pm = pm[0, 0]
    elif pm.ndim == 3:
        pm = pm[0]
    mh, mw = pm.shape
    if mh == 0 or mw == 0 or orig_w <= 0 or orig_h <= 0:
        return []

    # Даунсэмплинг маски до ≤320px по длинной стороне делает BFS мгновенным на чистом Python
    ds = max(1, max(mh, mw) // 320)
    small_pm = pm[::ds, ::ds]
    mask = small_pm > thresh
    sh, sw = mask.shape
    visited = np.zeros((sh, sw), dtype=np.bool_)
    sx = orig_w / mw
    sy = orig_h / mh

    ys, xs = np.nonzero(mask)
    boxes: list[Box] = []
    for y0, x0 in zip(ys.tolist(), xs.tolist()):
        if visited[y0, x0]:
            continue
        q: deque[tuple[int, int]] = deque([(y0, x0)])
        visited[y0, x0] = True
        min_x = max_x = x0
        min_y = max_y = y0
        score_sum = 0.0
        count = 0
        while q:
            cy, cx = q.popleft()
            score_sum += float(small_pm[cy, cx])
            count += 1
            if cx < min_x:
                min_x = cx
            if cx > max_x:
                max_x = cx
            if cy < min_y:
                min_y = cy
            if cy > max_y:
                max_y = cy
            for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                if 0 <= ny < sh and 0 <= nx < sw and not visited[ny, nx] and mask[ny, nx]:
                    visited[ny, nx] = True
                    q.append((ny, nx))

        if count < 2 or (score_sum / count) < box_thresh:
            continue
        bx1 = min_x * ds * sx
        by1 = min_y * ds * sy
        bx2 = (max_x + 1) * ds * sx
        by2 = (max_y + 1) * ds * sy
        bw, bh = bx2 - bx1, by2 - by1
        if bw < min_size or bh < min_size:
            continue
        # DBNet сжимает полигоны при обучении — слегка расширяем рамку обратно
        pad = min(bw, bh) * max(0.0, (unclip - 1.0) * 0.5)
        nx1 = max(0.0, bx1 - pad)
        ny1 = max(0.0, by1 - pad)
        nx2 = min(float(orig_w), bx2 + pad)
        ny2 = min(float(orig_h), by2 + pad)
        boxes.append(Box(nx1, ny1, nx2 - nx1, ny2 - ny1))

    boxes.sort(key=lambda b: (b.y, b.x))
    return boxes


def ctc_decode(logits: np.ndarray, charset: list[str]) -> tuple[str, float]:
    """CTC greedy decoding для моделей распознавания PP-OCR (индекс 0 — blank)."""
    arr = np.asarray(logits, dtype=np.float32)
    if arr.ndim == 3:
        arr = arr[0]
    if arr.ndim != 2 or arr.shape[0] == 0:
        return "", 0.0
    ids = np.argmax(arr, axis=-1)
    # Softmax-уверенность для выбранных символов
    shifted = arr - np.max(arr, axis=-1, keepdims=True)
    probs = np.exp(shifted)
    probs /= np.sum(probs, axis=-1, keepdims=True)
    confs = probs[np.arange(len(ids)), ids]

    chars: list[str] = []
    kept_confs: list[float] = []
    prev = -1
    for idx, c in zip(ids.tolist(), confs.tolist()):
        if idx != 0 and idx != prev:
            ch_idx = idx - 1
            if 0 <= ch_idx < len(charset):
                chars.append(charset[ch_idx])
                kept_confs.append(float(c))
        prev = idx
    text = "".join(chars).strip()
    avg_conf = sum(kept_confs) / len(kept_confs) if kept_confs else 0.0
    return text, avg_conf


def decode_manga_tokens(token_ids: list[int], vocab: list[str]) -> str:
    """Собрать японскую строку из WordPiece-токенов manga-ocr."""
    parts: list[str] = []
    for tid in token_ids:
        if tid == _MANGA_EOS:
            break
        if tid < 0 or tid >= len(vocab):
            continue
        tok = vocab[tid]
        if tok in _MANGA_SPECIAL:
            continue
        if tok.startswith("##"):
            parts.append(tok[2:])
        else:
            parts.append(tok)
    text = "".join(parts)
    # Убираем случайные пробелы между японскими символами и нормализуем троеточие
    text = re.sub(r"\s+", "", text).replace("…", "...")
    return text.strip()


def _prepare_paddle_rec(crop: Image.Image, target_h: int = 48, max_w: int = 1024) -> np.ndarray:
    rgb = crop.convert("RGB")
    w, h = rgb.size
    scale = target_h / max(1, h)
    nw = max(8, min(max_w, int(round(w * scale))))
    resized = rgb.resize((nw, target_h), Image.Resampling.BILINEAR)
    arr = np.asarray(resized, dtype=np.float32) / 255.0
    arr = (arr - 0.5) / 0.5
    return np.transpose(arr, (2, 0, 1))[None, ...]


def _prepare_manga_ocr(crop: Image.Image) -> np.ndarray:
    rgb = crop.convert("RGB").resize((224, 224), Image.Resampling.BILINEAR)
    arr = np.asarray(rgb, dtype=np.float32) / 255.0
    arr = (arr - 0.5) / 0.5
    return np.transpose(arr, (2, 0, 1))[None, ...]


class OnnxOcrBackend(OcrBackend):
    """Гибридный ONNX OCR: manga-ocr для японского и PP-OCR для ko/zh/latin."""

    name = "onnx"
    supports_parallel = False

    def __init__(self, cfg, base_dir: Path | None = None):
        super().__init__(cfg)
        self._base_dir = base_dir
        self._lock = threading.Lock()
        self._sessions: dict[str, object] = {}
        self._dicts: dict[str, list[str]] = {}
        self._fallback: OcrBackend | None = None

    def prefers_single_pass(self, lang: str) -> bool:
        """DBNet + manga-ocr / PP-OCRv5 сами читают тёмные и пёстрые фоны —
        многопроходные фильтры enhance только кратно замедляют работу."""
        mod_id = ocr_models.module_for_lang(lang)
        return ocr_models.model_ready(mod_id, self._base_dir)

    def _crop_workers(self) -> int:
        if not bool(self.cfg.get("parallel_ocr", True)):
            return 1
        cores = os.cpu_count() or 2
        return min(4, max(1, cores // 2))

    def _ort(self):
        try:
            import onnxruntime as ort
            return ort
        except ImportError as e:
            raise OcrError(tr("ONNX Runtime не установлен в этой сборке.")) from e

    def _session(self, key: str, path: Path):
        with self._lock:
            sess = self._sessions.get(key)
            if sess is None:
                ort = self._ort()
                opts = ort.SessionOptions()
                opts.log_severity_level = 3
                cores = os.cpu_count() or 2
                if key == "detector":
                    opts.intra_op_num_threads = min(4, cores)
                else:
                    opts.intra_op_num_threads = max(1, cores // self._crop_workers())
                sess = ort.InferenceSession(str(path), sess_options=opts, providers=["CPUExecutionProvider"])
                self._sessions[key] = sess
            return sess

    def _load_lines(self, key: str, path: Path) -> list[str]:
        with self._lock:
            lines = self._dicts.get(key)
            if lines is None:
                lines = [ln.rstrip("\r\n") for ln in path.read_text(encoding="utf-8").splitlines()]
                self._dicts[key] = lines
            return lines

    def unload(self) -> None:
        with self._lock:
            self._sessions.clear()
            self._dicts.clear()

    def _fallback_recognize(self, image: Image.Image, lang: str) -> list[TextLine]:
        if sys.platform == "win32":
            if self._fallback is None:
                from .windows_ocr import WindowsOcrBackend
                self._fallback = WindowsOcrBackend(self.cfg)
            return self._fallback.recognize(image, lang)
        raise OcrError(tr("Модуль ONNX OCR для этого языка не скачан. Скачайте его в «Тонкой настройке»."))

    def _recognize_manga_crop(self, crop: Image.Image, mod_dir: Path) -> str:
        enc = self._session("manga_enc", mod_dir / "encoder_model.onnx")
        dec = self._session("manga_dec", mod_dir / "decoder_model.onnx")
        vocab = self._load_lines("manga_vocab", mod_dir / "vocab.txt")

        pixel_values = _prepare_manga_ocr(crop)
        enc_in = enc.get_inputs()[0].name
        hidden = enc.run(None, {enc_in: pixel_values})[0]

        dec_inputs = {i.name for i in dec.get_inputs()}
        token_ids: list[int] = [_MANGA_BOS]
        last_id = -1
        repeat_count = 0
        for _ in range(160):
            feed: dict[str, np.ndarray] = {
                "input_ids": np.array([token_ids], dtype=np.int64),
                "encoder_hidden_states": hidden,
            }
            if "attention_mask" in dec_inputs:
                feed["attention_mask"] = np.ones((1, len(token_ids)), dtype=np.int64)
            logits = dec.run(None, feed)[0]
            next_id = int(np.argmax(logits[0, -1]))
            if next_id == _MANGA_EOS:
                break
            if next_id == last_id:
                repeat_count += 1
                if repeat_count >= _MANGA_MAX_REPEAT:
                    break
            else:
                last_id = next_id
                repeat_count = 1
            token_ids.append(next_id)
        return decode_manga_tokens(token_ids[1:], vocab)

    def _recognize_paddle_crop(self, crop: Image.Image, mod_id: str, mod_dir: Path) -> tuple[str, float]:
        rec = self._session(f"rec_{mod_id}", mod_dir / "rec.onnx")
        charset = self._load_lines(f"dict_{mod_id}", mod_dir / "dict.txt")
        inp = rec.get_inputs()[0]
        target_h = inp.shape[2] if len(inp.shape) >= 3 and isinstance(inp.shape[2], int) and inp.shape[2] > 0 else 48
        tensor = _prepare_paddle_rec(crop, target_h=target_h)
        logits = rec.run(None, {inp.name: tensor})[0]
        return ctc_decode(logits, charset)

    def recognize(self, image: Image.Image, lang: str) -> list[TextLine]:
        mod_id = ocr_models.module_for_lang(lang)
        if not ocr_models.model_ready(mod_id, self._base_dir):
            return self._fallback_recognize(image, lang)

        det_dir = ocr_models.model_dir("detector", self._base_dir)
        mod_dir = ocr_models.model_dir(mod_id, self._base_dir)
        det = self._session("detector", det_dir / "det.onnx")

        rgb = image.convert("RGB")
        det_tensor, _, _ = _prepare_det_input(rgb)
        det_in = det.get_inputs()[0].name
        prob_map = det.run(None, {det_in: det_tensor})[0]
        boxes = detect_boxes(prob_map, rgb.width, rgb.height)

        crops: list[tuple[Box, Image.Image]] = []
        for box in boxes:
            crop = rgb.crop((int(box.x), int(box.y), int(box.x2), int(box.y2)))
            if crop.width >= 2 and crop.height >= 2:
                crops.append((box, crop))

        def _rec_one(item: tuple[Box, Image.Image]) -> TextLine | None:
            box, crop = item
            if mod_id == "manga_ocr":
                text = self._recognize_manga_crop(crop, mod_dir)
                conf = 1.0
            else:
                text, conf = self._recognize_paddle_crop(crop, mod_id, mod_dir)
            return TextLine(box=box, text=text, conf=conf) if text else None

        workers = self._crop_workers()
        if len(crops) > 1 and workers > 1:
            with ThreadPoolExecutor(max_workers=min(workers, len(crops)), thread_name_prefix="onnx-crop") as pool:
                results = list(pool.map(_rec_one, crops))
        else:
            results = [_rec_one(item) for item in crops]
        return [ln for ln in results if ln is not None]
