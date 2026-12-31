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
from collections import deque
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


def frame_thumb(img: Image.Image, size: int = 32) -> np.ndarray:
    """Компактный grayscale-отпечаток кадра (32×32) для перепроверки кандидатов dHash-кэша."""
    return np.asarray(img.convert("L").resize((size, size), Image.Resampling.BILINEAR), dtype=np.uint8)


def _gray_patch(gray: np.ndarray, box: Box, size: int = 16) -> np.ndarray | None:
    h, w = gray.shape[:2]
    x1 = max(0, min(w - 1, int(box.x)))
    y1 = max(0, min(h - 1, int(box.y)))
    x2 = max(x1 + 1, min(w, int(box.x2)))
    y2 = max(y1 + 1, min(h, int(box.y2)))
    crop = gray[y1:y2, x1:x2]
    if crop.size == 0:
        return None
    return np.asarray(Image.fromarray(crop, mode="L").resize((size, size), Image.Resampling.BILINEAR), dtype=np.uint8)


def bubble_patches(img: Image.Image, boxes: Sequence[Box], size: int = 16) -> list[np.ndarray | None]:
    """Локальные grayscale-отпечатки (16×16) областей облаков — ловят смену текста на том же фоне."""
    if not boxes:
        return []
    gray = np.asarray(img.convert("L"), dtype=np.uint8)
    return [_gray_patch(gray, b, size) for b in boxes]


def frames_match(old_thumb: np.ndarray, new_thumb: np.ndarray,
                 old_patches: Sequence[np.ndarray | None],
                 new_img: Image.Image, boxes: Sequence[Box]) -> bool:
    """Проверить, что кандидат из dHash-кэша действительно совпадает по кадру и тексту в облаках."""
    if old_thumb.shape != new_thumb.shape:
        return False
    diff = np.abs(old_thumb.astype(np.int16) - new_thumb.astype(np.int16))
    if float(diff.mean()) > 6.0 or float((diff > 24).mean()) > 0.025:
        return False
    if boxes and old_patches:
        gray = np.asarray(new_img.convert("L"), dtype=np.uint8)
        for box, old_p in zip(boxes, old_patches):
            if old_p is None:
                continue
            new_p = _gray_patch(gray, box, old_p.shape[0])
            if new_p is None or new_p.shape != old_p.shape:
                return False
            pdiff = np.abs(old_p.astype(np.int16) - new_p.astype(np.int16))
            if float(pdiff.mean()) > 6.0 or float((pdiff > 25).mean()) > 0.05:
                return False
    return True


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
    # Считаем std поканально (по пикселям внутри R, G, B), чтобы однородные цветные плашки не считались «free»
    std = float(np.std(border.astype(np.float32), axis=0).mean())
    rgb = (int(med[0]), int(med[1]), int(med[2]))
    luma = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
    if sfx or std > 52.0:
        return "free", rgb
    if luma >= 195:
        return "bubble", rgb
    return "box", rgb


def snap_to_bubble(arr: np.ndarray | None, box: Box, bg_rgb: tuple[int, int, int],
                   tol: int = 75) -> Box:
    """Подтянуть приблизительную рамку Full Vision к реальному контуру облака по пикселям.

    Выполняет ограниченный flood-fill по цвету фона облака внутри расширенного окна вокруг
    рамки. Если фон «утекает» за границы окна (белый лист без контура) или площадь/IoU
    сильно расходятся с исходной рамкой, безопасно возвращает исходный ``box``.
    """
    if arr is None or arr.ndim != 3 or arr.size == 0 or box.w < 16 or box.h < 16:
        return box
    h, w = arr.shape[:2]
    pad_x = min(80, max(16, int(box.w * 0.4)))
    pad_y = min(80, max(16, int(box.h * 0.4)))
    wx1 = max(0, int(box.x) - pad_x)
    wy1 = max(0, int(box.y) - pad_y)
    wx2 = min(w, int(box.x2) + pad_x)
    wy2 = min(h, int(box.y2) + pad_y)
    ww, wh = wx2 - wx1, wy2 - wy1
    if ww < 8 or wh < 8:
        return box

    step = max(1, max(ww, wh) // 160)
    sub = arr[wy1:wy2:step, wx1:wx2:step, :3].astype(np.int16)
    gh, gw = sub.shape[:2]
    if gh < 4 or gw < 4:
        return box

    bg = np.array(bg_rgb, dtype=np.int16)
    mask = np.abs(sub - bg).sum(axis=2) <= tol

    bx1 = max(0, min(gw - 1, int((box.x - wx1) / step)))
    by1 = max(0, min(gh - 1, int((box.y - wy1) / step)))
    bx2 = max(bx1 + 1, min(gw, int((box.x2 - wx1 + step - 1) / step)))
    by2 = max(by1 + 1, min(gh, int((box.y2 - wy1 + step - 1) / step)))
    box_cells = (bx2 - bx1) * (by2 - by1)
    if box_cells <= 0 or int(mask[by1:by2, bx1:bx2].sum()) < max(4, int(box_cells * 0.15)):
        return box

    visited = np.zeros((gh, gw), dtype=np.bool_)
    best: tuple[int, int, int, int, int, int] | None = None   # (in_box, min_x, min_y, max_x, max_y, touches)

    for sy in range(by1, by2):
        for sx in range(bx1, bx2):
            if visited[sy, sx] or not mask[sy, sx]:
                continue
            q: deque[tuple[int, int]] = deque([(sy, sx)])
            visited[sy, sx] = True
            in_box = 0
            min_x = max_x = sx
            min_y = max_y = sy
            t_top = t_bot = t_left = t_right = False
            while q:
                cy, cx = q.popleft()
                if bx1 <= cx < bx2 and by1 <= cy < by2:
                    in_box += 1
                if cx < min_x:
                    min_x = cx
                if cx > max_x:
                    max_x = cx
                if cy < min_y:
                    min_y = cy
                if cy > max_y:
                    max_y = cy
                if cy == 0:
                    t_top = True
                if cy == gh - 1:
                    t_bot = True
                if cx == 0:
                    t_left = True
                if cx == gw - 1:
                    t_right = True
                for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                    if 0 <= ny < gh and 0 <= nx < gw and not visited[ny, nx] and mask[ny, nx]:
                        visited[ny, nx] = True
                        q.append((ny, nx))
            touches = int(t_top) + int(t_bot) + int(t_left) + int(t_right)
            if best is None or in_box > best[0]:
                best = (in_box, min_x, min_y, max_x, max_y, touches)

    if best is None or best[5] >= 3:
        return box

    _, min_x, min_y, max_x, max_y, _ = best
    sx1 = float(wx1 + min_x * step)
    sy1 = float(wy1 + min_y * step)
    sx2 = float(min(wx2, wx1 + (max_x + 1) * step))
    sy2 = float(min(wy2, wy1 + (max_y + 1) * step))
    sw, sh = sx2 - sx1, sy2 - sy1
    inset = min(4.0, min(sw, sh) * 0.04)
    if sw > inset * 2 + 6 and sh > inset * 2 + 6:
        sx1 += inset
        sy1 += inset
        sw -= inset * 2
        sh -= inset * 2
    snapped = Box(sx1, sy1, sw, sh)
    orig_area = box.w * box.h
    snap_area = snapped.w * snapped.h
    if snap_area < orig_area * 0.35 or snap_area > orig_area * 1.85:
        return box
    if _iou(box, snapped) < 0.35:
        return box
    return snapped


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
        if not screen and not sfx and kind in ("bubble", "box") and arr is not None:
            box = snap_to_bubble(arr, box, bg)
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


def _text_similarity(a: str, b: str) -> float:
    sa = "".join(a.lower().split())
    sb = "".join(b.lower().split())
    if not sa or not sb:
        return 0.0
    if sa == sb:
        return 1.0
    if sa in sb or sb in sa:
        return min(len(sa), len(sb)) / max(len(sa), len(sb))
    if len(sa) < 2 or len(sb) < 2:
        return 0.0
    ga = {sa[i:i + 2] for i in range(len(sa) - 1)}
    gb = {sb[i:i + 2] for i in range(len(sb) - 1)}
    union = len(ga | gb)
    return len(ga & gb) / union if union else 0.0


def tile_seam_margin(box: Box, tile_y1: int, tile_y2: int, img_height: int) -> float:
    """Расстояние от блока до ближайшего внутреннего стыка тайла (бесконечность, если стыков нет)."""
    margin = float("inf")
    if tile_y1 > 0:
        margin = min(margin, max(0.0, box.y - tile_y1))
    if tile_y2 < img_height:
        margin = min(margin, max(0.0, tile_y2 - box.y2))
    return margin


def dedupe_bubbles(bubbles: Sequence[Bubble], iou_threshold: float = 0.45,
                   tile_meta: Sequence[tuple[int, float]] | None = None) -> list[Bubble]:
    """Убрать дубликаты облаков на стыках вертикальных тайлов вебтуна.

    tile_meta — опциональные пары ``(tile_index, seam_margin)``:
    - внутри одного тайла склеиваются только почти совпадающие рамки (IoU >= 0.75) или похожий текст;
    - на стыке соседних тайлов блок вдали от линии разреза имеет приоритет над обрезанным у края.
    """
    kept: list[Bubble] = []
    kept_meta: list[tuple[int, float]] = []
    for idx, b in enumerate(bubbles):
        meta = tile_meta[idx] if tile_meta is not None and idx < len(tile_meta) else (-1, float("inf"))
        dup_idx = -1
        for i, prev in enumerate(kept):
            iou = _iou(b.box, prev.box)
            if iou < iou_threshold:
                continue
            same_tile = tile_meta is not None and meta[0] >= 0 and meta[0] == kept_meta[i][0]
            if same_tile and iou < 0.75:
                sim = max(_text_similarity(b.text, prev.text), _text_similarity(b.translation, prev.translation))
                if sim < 0.4:
                    continue
            dup_idx = i
            break
        if dup_idx < 0:
            kept.append(b)
            kept_meta.append(meta)
        else:
            prev = kept[dup_idx]
            prev_cut = kept_meta[dup_idx][1] < 12.0
            cur_cut = meta[1] < 12.0
            cur_rank = (not cur_cut, len(b.translation) + len(b.text))
            prev_rank = (not prev_cut, len(prev.translation) + len(prev.text))
            if cur_rank > prev_rank:
                kept[dup_idx] = b
                kept_meta[dup_idx] = meta
    return kept
