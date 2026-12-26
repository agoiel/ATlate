"""Обработка страниц Студии: распознавание (в том числе длинных лент), перевод, клин, тайп."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from .. import angle, languages, sysload, vision
from ..bubbles import group_lines
from ..models import Box, TextLine
from ..ocr import enhance
from ..pipeline import Pipeline
from .clean import clean_page
from .project import Block, Page, Project
from .typeset import Layout, typeset_page

# Длинная лента режется на куски такой высоты с перекрытием — иначе мелкий текст не прочитать
TILE = 2000
OVERLAP = 320


def load_image(path: Path) -> np.ndarray:
    with Image.open(path) as im:
        return np.asarray(im.convert("RGB"))


def _nothing() -> None:
    pass


def recognize_tiled(pipeline: Pipeline, arr: np.ndarray, lang: str, mode: str,
                    checkpoint=None) -> list[TextLine]:
    """Распознать страницу; высокие ленты — кусками с перекрытием.

    checkpoint — вызывается перед каждым куском и проходом: там работа встаёт на паузу
    или прерывается.
    """
    check = checkpoint or _nothing
    h = arr.shape[0]
    parallel = bool(pipeline.cfg.get("parallel_ocr", True))
    threads = sysload.ocr_threads(pipeline.cfg.get("studio_load", sysload.DEFAULT_LOAD))
    kw = {"max_threads": threads, "checkpoint": checkpoint}
    check()
    if h <= TILE + OVERLAP:
        return pipeline.recognize(Image.fromarray(arr), lang, mode, parallel, **kw)[0]
    passes: list[list[TextLine]] = []
    y = 0
    while y < h:
        check()
        y2 = min(h, y + TILE + OVERLAP)
        lines = pipeline.recognize(Image.fromarray(arr[y:y2]), lang, mode, parallel, **kw)[0]
        for ln in lines:
            ln.box.y += y
        passes.append(lines)
        if y2 >= h:
            break
        y += TILE
    # строки из зоны перекрытия встречаются дважды — объединение оставит одну
    return enhance.merge(passes)


def detect(pipeline: Pipeline, arr: np.ndarray, checkpoint=None) -> list[Block]:
    cfg = pipeline.cfg
    lang = cfg["source_lang"]
    info = languages.src(lang)
    lines = recognize_tiled(pipeline, arr, lang, cfg.get("ocr_mode", "thorough"), checkpoint)
    if checkpoint is not None:
        checkpoint()
    bubbles = group_lines(lines, arr, joiner=info["joiner"], direction=info["direction"],
                          gap=float(cfg["bubble_gap"]), row_gap=float(cfg["bubble_row_gap"]),
                          border_check=bool(cfg["bubble_border_check"]),
                          skip_free_text=False, skip_cut=False)
    blocks = []
    for b in bubbles:
        blk = Block.new(b.box, lines=[ln.box for ln in b.lines], source=b.text, kind=b.kind,
                        bg=tuple(b.bg_color), lang=languages.detect(b.text, lang))
        find_angle(arr, blk, b.lines, info["joiner"], lang)
        if cfg.get("fix_caps_ocr") and languages.is_latin(blk.lang or lang):
            blk.source = enhance.fix_caps_artifacts(blk.source)
        # «...», «?!» и прочее без букв не трогаем
        blk.enabled = b.translatable
        blocks.append(blk)
    return blocks


def find_angle(arr: np.ndarray, blk: Block, lines: list[TextLine], joiner: str, lang: str) -> None:
    """Наклон оригинала: перевод встанет под тем же углом. Заодно правит порядок наклонённых строк."""
    tilt = angle.find(arr, blk.box, blk.lines, blk.kind, blk.bg, [ln.angle for ln in lines])
    blk.angle = blk.src_angle = tilt.angle
    blk.line_h = tilt.line_h if tilt.angle else 0.0
    blk.kind, blk.bg = tilt.kind, tilt.bg
    if blk.angle and len(lines) > 1:
        text = angle.join(lines, blk.angle, blk.line_h, joiner)
        if text:
            blk.source = text
            blk.lang = languages.detect(text, lang)


class _Item:
    """Обёртка для переводчика конвейера: ему нужны поля text, box и translation."""

    def __init__(self, block: Block):
        self.block = block
        self.box = block.box
        self.text = block.source
        self.translation = ""


def translate(pipeline: Pipeline, blocks: list[Block], force: bool = False,
              image: Image.Image | None = None) -> str:
    """Перевести блоки (с глоссарием и контекстом тайтла). Возвращает текст ошибки или пусто."""
    from ..translators.base import TranslateError

    pipeline._sync_title()
    lang = pipeline.cfg["source_lang"]
    todo: list[_Item] = []
    for b in blocks:
        if not b.enabled or not b.source.strip() or (b.translation and not force):
            continue
        hit = None if force else pipeline.cache.get(pipeline._cache_key(b.source))
        if hit is not None:
            b.translation = hit
        else:
            todo.append(_Item(b))
    if not todo:
        return ""
    groups: dict[str, list[_Item]] = {}
    for it in todo:
        groups.setdefault(it.block.lang or lang, []).append(it)
    error = ""
    try:
        for code, group in groups.items():
            pipeline._translate(group, code, image=image, force=force)
    except TranslateError as e:
        error = str(e)
    for it in todo:
        if it.translation:
            it.block.translation = it.translation
    pipeline._persist_title()
    return error


@dataclass
class Rendered:
    original: np.ndarray
    clean: np.ndarray
    result: Image.Image
    layouts: dict[str, Layout]


def clean_key(blocks: list[Block]) -> tuple:
    """Всё, от чего зависит клин страницы. Совпал ключ — стирать заново не нужно
    (например, поменяли только текст перевода или шрифт)."""
    def box(b: Box) -> tuple:
        return round(b.x, 1), round(b.y, 1), round(b.w, 1), round(b.h, 1)
    return tuple((b.id, b.enabled, b.clean_mode(), b.kind, tuple(b.bg), box(b.box), tuple(box(l) for l in b.lines),
                  b.src_angle, b.line_h)
                 for b in blocks)


def render(project: Project, page: Page, original: np.ndarray | None = None,
           clean: np.ndarray | None = None, lang: str = "") -> Rendered:
    """Стереть оригинал и вписать перевод. clean — уже готовый клин этой страницы, если есть."""
    arr = original if original is not None else load_image(project.image_path(page))
    if clean is None:
        clean = clean_page(arr, page.blocks)
    result, layouts = typeset_page(clean, page.blocks, project.style, lang)
    return Rendered(arr, clean, result, layouts)


def _box_iou(a: Box, b: Box) -> float:
    ix1, iy1 = max(a.x, b.x), max(a.y, b.y)
    ix2, iy2 = min(a.x2, b.x2), min(a.y2, b.y2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    union = max(1e-6, a.w * a.h + b.w * b.h - inter)
    return inter / union


def _box_overlap(a: Box, b: Box) -> float:
    """Доля пересечения относительно меньшей рамки (устойчиво к сдвигу/масштабу рамки)."""
    ix1, iy1 = max(a.x, b.x), max(a.y, b.y)
    ix2, iy2 = min(a.x2, b.x2), min(a.y2, b.y2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    small = max(1e-6, min(a.w * a.h, b.w * b.h))
    return inter / small


def _merge_manual_edits(old_blocks: list[Block], new_blocks: list[Block]) -> list[Block]:
    """Перенести ручные правки и блоки со старой частичной страницы на новый набор блоков.

    - Ручной блок поверх облака заменяет совпавшее авто-облако, чтобы блоки не ложились друг на друга.
    - При совпадении рамки или текста переносит правки оригинала, перевода, стиля и угла.
    - Старые блоки, не найденные в новом проходе (и ручные блоки), не теряются.
    """
    suppressed: set[int] = set()
    used: set[int] = set()
    extras: list[Block] = []
    for old in old_blocks:
        if not old.manual:
            continue
        extras.append(old)
        for i, blk in enumerate(new_blocks):
            if _box_iou(old.box, blk.box) >= 0.3 or _box_overlap(old.box, blk.box) >= 0.5:
                suppressed.add(i)
    for old in old_blocks:
        if old.manual:
            continue
        best_idx = -1
        best_score = 0.0
        old_src = old.source.strip()
        for i, blk in enumerate(new_blocks):
            if i in used or i in suppressed:
                continue
            iou = _box_iou(old.box, blk.box)
            ov = _box_overlap(old.box, blk.box)
            same_src = bool(old_src and old_src == blk.source.strip())
            score = max(iou, ov * 0.8) + (0.5 if same_src else 0.0)
            if (iou >= 0.3 or ov >= 0.5 or same_src) and score > best_score:
                best_score = score
                best_idx = i
        if best_idx >= 0:
            used.add(best_idx)
            dst = new_blocks[best_idx]
            dst.id = old.id
            if old_src:
                dst.source = old.source
                if old.lang:
                    dst.lang = old.lang
            if old.translation:
                dst.translation = old.translation
            dst.enabled = old.enabled
            dst.size = old.size
            dst.color = old.color
            dst.outline = old.outline
            dst.font = old.font
            dst.clean = old.clean
            dst.area = old.area
            if old.angle != old.src_angle:
                dst.angle = old.angle
        else:
            has_edits = bool(
                old_src or old.translation.strip() or not old.enabled
                or old.size or old.color or old.outline != "auto"
                or old.font or old.clean != "auto" or old.area is not None
                or old.angle != old.src_angle
            )
            if has_edits:
                extras.append(old)
    return [b for i, b in enumerate(new_blocks) if i not in suppressed] + extras


def prepare_page(pipeline: Pipeline, project: Project, page: Page, retranslate: bool = False,
                 reset: bool = False, checkpoint=None) -> None:
    """Найти текст на странице (если ещё не искали) и перевести. Картинку не рисует.

    reset — забыть прежний перевод (ручные правки) и взять перевод заново.
    checkpoint — пауза и остановка: прерванная страница остаётся такой, какой была.
    """
    check = checkpoint or _nothing
    vmode = pipeline._vision_mode()
    pil_img: Image.Image | None = None
    if vmode == vision.VISION_FULL and (page.status == "new" or not page.blocks or page.partial or retranslate or reset):
        check()
        arr = load_image(project.image_path(page))
        res = pipeline.process(Image.fromarray(arr), translate=True, screen=False,
                               force=retranslate or reset or page.partial)
        del arr
        check()
        if res.error and page.blocks:
            page.error, page.status = res.error, "error"
            if res.truncated:
                page.partial = True
            return
        blocks = []
        for b in res.bubbles:
            blk = Block.new(b.box, lines=[ln.box for ln in b.lines], source=b.text,
                            kind=b.kind, bg=tuple(b.bg_color), lang=b.lang)
            blk.translation = b.translation
            blk.enabled = bool(b.translation or b.text.strip())
            blocks.append(blk)
        if page.partial and page.blocks and not reset:
            blocks = _merge_manual_edits(page.blocks, blocks)
        page.blocks = blocks
        page.error = res.error
        page.partial = bool(res.truncated)
        page.status = "error" if (page.error or page.partial) else "done"
        return
    if page.status == "new" or not page.blocks or page.partial:
        check()
        arr = load_image(project.image_path(page))
        blocks = detect(pipeline, arr, checkpoint)
        if vmode == vision.VISION_CONTEXT:
            pil_img = Image.fromarray(arr)
        del arr
        check()
        if page.partial and page.blocks and not reset:
            blocks = _merge_manual_edits(page.blocks, blocks)
        page.blocks = blocks
    elif vmode == vision.VISION_CONTEXT:
        pil_img = Image.fromarray(load_image(project.image_path(page)))
    check()
    if reset:
        for b in page.blocks:
            b.translation = ""
    page.error = translate(pipeline, page.blocks, force=retranslate or reset, image=pil_img)
    if not page.error:
        page.partial = False
    page.status = "error" if (page.error or page.partial) else "done"


def process_page(pipeline: Pipeline, project: Project, page: Page, retranslate: bool = False,
                 lang: str = "") -> Rendered:
    """Полный цикл для страницы: найти текст (если ещё не искали), перевести, стереть, вписать.
    lang — язык перевода (словарь переносов); по умолчанию — из настроек конвейера."""
    prepare_page(pipeline, project, page, retranslate)
    return render(project, page, lang=lang or pipeline.cfg.get("target_lang", ""))


def export_page(project: Project, page: Page, rendered: Rendered | None = None, lang: str = "") -> Path:
    r = rendered or render(project, page, lang=lang)
    out = project.out_path(page)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.suffix.lower() in (".jpg", ".jpeg"):
        r.result.save(out, quality=95, subsampling=0)
    else:
        r.result.save(out)
    return out
