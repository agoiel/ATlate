"""Подготовка изображений для Vision-режима ИИ-переводчиков.

Два режима:
- ``context`` (Set-of-Mark): поверх уменьшенной копии страницы рисуются пронумерованные рамки
  ``[1]``, ``[2]``… от локального OCR. ИИ видит сцену (пол, кто говорит, интонацию) и может
  исправлять ошибки OCR, а координаты плашек остаются идеально точными.
- ``full`` (Полный Vision без OCR): в ИИ уходит чистая страница; модель сама находит облака
  и звуки (SFX) и возвращает нормализованные координаты ``[ymin, xmin, ymax, xmax]`` в шкале
  ``0..1000``, оригинал и перевод. Длинные вебтун-ленты режутся на вертикальные сегменты.
"""

from __future__ import annotations

import io
from typing import Sequence

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import languages
from .models import Box, Bubble, TextLine

VISION_OFF = "off"
VISION_CONTEXT = "context"
VISION_FULL = "full"
VISION_MODES = (VISION_OFF, VISION_CONTEXT, VISION_FULL)

MAX_SIDE = 1280
JPEG_QUALITY = 82
TILE_HEIGHT = 1600
TILE_OVERLAP = 160
DHASH_MAX_DIST = 4


def normalize_mode(mode: str | None) -> str:
    m = (mode or VISION_OFF).strip().lower()
    return m if m in VISION_MODES else VISION_OFF


def dhash(img: Image.Image) -> int:
    """64-битный перцептивный dHash кадра (9×8 grayscale) для кэширования Full Vision."""
    small = img.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
    px = np.asarray(small, dtype=np.int16)
    bits = 0
    bit = 1
    for y in range(8):
        row = px[y]
        for x in range(8):
            if row[x] < row[x + 1]:
                bits |= bit
            bit <<= 1
    return bits


def hamming(a: int, b: int) -> int:
    """Расстояние Хэмминга между двумя 64-битными dHash."""
    return bin((a ^ b) & 0xFFFFFFFFFFFFFFFF).count("1")


def _resize(img: Image.Image, max_side: int) -> tuple[Image.Image, float]:
    rgb = img.convert("RGB")
    w, h = rgb.size
    longest = max(w, h, 1)
    if max_side > 0 and longest > max_side:
        scale = max_side / longest
        nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        return rgb.resize((nw, nh), Image.Resampling.LANCZOS), scale
    return rgb, 1.0


def _encode_jpeg(img: Image.Image, quality: int = JPEG_QUALITY) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def prepare_full_image(img: Image.Image, max_side: int = MAX_SIDE, quality: int = JPEG_QUALITY) -> bytes:
    """Сжать чистую страницу в JPEG для режима Full Vision."""
    scaled, _ = _resize(img, max_side)
    return _encode_jpeg(scaled, quality)


def prepare_context_image(img: Image.Image, boxes: Sequence[Box],
                          max_side: int = MAX_SIDE, quality: int = JPEG_QUALITY) -> bytes:
    """Нарисовать пронумерованные рамки [1]..[N] поверх копии страницы (Set-of-Mark) и сжать в JPEG."""
    scaled, scale = _resize(img, max_side)
    if not boxes:
        return _encode_jpeg(scaled, quality)

    canvas = scaled.copy()
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()
    cw, ch = canvas.size
    line_w = max(2, int(round(min(cw, ch) / 360)))

    for idx, b in enumerate(boxes, start=1):
        x1 = max(0, min(cw - 1, int(round(b.x * scale))))
        y1 = max(0, min(ch - 1, int(round(b.y * scale))))
        x2 = max(x1 + 1, min(cw - 1, int(round(b.x2 * scale))))
        y2 = max(y1 + 1, min(ch - 1, int(round(b.y2 * scale))))
        # Двойная обводка (белая + ярко-красная) видна и на светлом, и на тёмном фоне
        draw.rectangle([x1, y1, x2, y2], outline=(255, 255, 255), width=line_w + 2)
        draw.rectangle([x1, y1, x2, y2], outline=(220, 38, 38), width=line_w)

        label = str(idx)
        tb = draw.textbbox((0, 0), label, font=font)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        pad_x, pad_y = 4, 2
        bw, bh = tw + pad_x * 2, th + pad_y * 2
        lx = max(0, min(cw - bw, x1))
        ly = y1 - bh if y1 >= bh else min(ch - bh, y1)
        draw.rectangle([lx, ly, lx + bw, ly + bh], fill=(220, 38, 38))
        draw.text((lx + pad_x - tb[0], ly + pad_y - tb[1]), label, fill=(255, 255, 255), font=font)

    return _encode_jpeg(canvas, quality)


def slice_webtoon(img: Image.Image, tile_height: int = TILE_HEIGHT,
                  overlap: int = TILE_OVERLAP) -> list[tuple[int, Image.Image]]:
    """Нарезать длинную вебтун-ленту (h > 2.5 * w) на вертикальные сегменты с перекрытием."""
    w, h = img.size
    if h <= max(int(w * 2.5), tile_height + overlap):
        return [(0, img)]
    step = max(200, tile_height - overlap)
    tiles: list[tuple[int, Image.Image]] = []
    y = 0
    while y < h:
        y2 = min(h, y + tile_height)
        tiles.append((y, img.crop((0, y, w, y2))))
        if y2 >= h:
            break
        y += step
    return tiles


def _sample_bg(arr: np.ndarray | None, box: Box, sfx: bool) -> tuple[str, tuple[int, int, int]]:
    if arr is None or arr.ndim != 3 or arr.size == 0:
        return ("free" if sfx else "bubble"), (255, 255, 255)
    h, w = arr.shape[:2]
    x1 = max(0, min(w - 1, int(box.x)))
    y1 = max(0, min(h - 1, int(box.y)))
    x2 = max(x1 + 1, min(w, int(box.x2)))
    y2 = max(y1 + 1, min(h, int(box.y2)))
    patch = arr[y1:y2, x1:x2]
    if patch.size == 0:
        return ("free" if sfx else "bubble"), (255, 255, 255)
    # Берём пиксели по краю рамки — они ближе всего к цвету фона облака
    border = np.concatenate([patch[0, :], patch[-1, :], patch[:, 0], patch[:, -1]], axis=0)
    med = np.median(border, axis=0)
    std = float(np.std(border))
    rgb = (int(med[0]), int(med[1]), int(med[2]))
    luma = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
    if sfx or std > 52.0:
        return "free", rgb
    if luma >= 195:
        return "bubble", rgb
    return "box", rgb


def parse_vision_boxes(items: Sequence[dict], width: int, height: int, y_offset: int = 0,
                       arr: np.ndarray | None = None, skip_sfx: bool = False,
                       default_lang: str = "en", screen: bool = False) -> list[Bubble]:
    """Преобразовать ответ Full Vision (координаты 0..1000) в список Bubble."""
    out: list[Bubble] = []
    if width <= 0 or height <= 0:
        return out
    for it in items:
        if not isinstance(it, dict):
            continue
        sfx = bool(it.get("sfx", False))
        if skip_sfx and sfx:
            continue
        tr_text = str(it.get("tr") or it.get("translation") or "").strip()
        orig = str(it.get("orig") or it.get("original") or it.get("text") or "").strip()
        if not tr_text and not orig:
            continue
        raw_box = it.get("box") or it.get("bbox")
        if not isinstance(raw_box, (list, tuple)) or len(raw_box) != 4:
            continue
        try:
            ymin, xmin, ymax, xmax = (float(v) for v in raw_box)
        except (TypeError, ValueError):
            continue
        # Авто-поправка перепутанных границ и привязка к [0, 1000]
        if ymin > ymax:
            ymin, ymax = ymax, ymin
        if xmin > xmax:
            xmin, xmax = xmax, xmin
        ymin = max(0.0, min(1000.0, ymin))
        ymax = max(0.0, min(1000.0, ymax))
        xmin = max(0.0, min(1000.0, xmin))
        xmax = max(0.0, min(1000.0, xmax))
        x = xmin * width / 1000.0
        y = ymin * height / 1000.0 + y_offset
        bw = (xmax - xmin) * width / 1000.0
        bh = (ymax - ymin) * height / 1000.0
        if bw < 6 or bh < 6:
            continue
        box = Box(x, y, bw, bh)
        kind, bg = _sample_bg(arr, box, sfx)
        if screen:
            kind = "screen"
        line = TextLine(box, orig or tr_text)
        b = Bubble(
            box=box,
            lines=[line],
            text=orig or tr_text,
            kind=kind,
            bg_color=bg,
            translation=tr_text,
            lang=languages.detect(orig, default_lang) if orig else default_lang,
        )
        out.append(b)
    return out


def _iou(a: Box, b: Box) -> float:
    ix1, iy1 = max(a.x, b.x), max(a.y, b.y)
    ix2, iy2 = min(a.x2, b.x2), min(a.y2, b.y2)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = (ix2 - ix1) * (iy2 - iy1)
    area = a.w * a.h + b.w * b.h - inter
    return inter / area if area > 0 else 0.0


def dedupe_bubbles(bubbles: Sequence[Bubble], iou_threshold: float = 0.45) -> list[Bubble]:
    """Убрать дубликаты облаков на стыках вертикальных тайлов вебтуна."""
    kept: list[Bubble] = []
    for b in bubbles:
        dup_idx = -1
        for i, prev in enumerate(kept):
            if _iou(b.box, prev.box) >= iou_threshold:
                dup_idx = i
                break
        if dup_idx < 0:
            kept.append(b)
        elif len(b.translation) + len(b.text) > len(kept[dup_idx].translation) + len(kept[dup_idx].text):
            kept[dup_idx] = b
    return kept
