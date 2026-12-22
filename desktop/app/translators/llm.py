"""ИИ-переводчики: Gemini и любой OpenAI-совместимый сервер.

OpenAI-совместимый вариант подходит для:
- OpenAI, OpenRouter, DeepSeek (нужен ключ);
- локальных моделей через Ollama (http://localhost:11434/v1) или LM Studio
  (http://localhost:1234/v1) — бесплатно, но нужна видеокарта.

Запрос всегда одного размера: текущая страница + немного прошлых реплик + термины
глоссария, найденные на странице. Поэтому длинная сессия чтения не дорожает.
"""

from __future__ import annotations

import base64
import dataclasses
import ipaddress
import json
import re
from urllib.parse import urlparse

from .. import languages
from ..config import GEMINI_MODEL
from ..i18n import tr
from .base import TranslateError, TranslateRequest, Translator

SYSTEM_PROMPT = """You are an experienced translator of webtoons, manhwa, manga and manhua.
Translate speech bubbles from {src} into {tgt}.

Rules:
- Write natural, lively spoken {tgt}, the way a good scanlation team would. Keep each character's tone (rude, polite, childish, archaic).
- The bubbles are consecutive lines of the same scene, in reading order. Use them and the previous context to resolve who speaks, gender, and formal/informal address.
- The text comes from OCR and may contain recognition errors or broken line wraps. Silently fix obvious errors.
- Always use the glossary translations for names and terms; inflect them according to {tgt} grammar.
- Sound effects: translate briefly and expressively (e.g. "Бах!", "Шорх").
- Do not add notes, explanations or quotes. Do not merge or split bubbles.
{extra}- Answer ONLY with JSON: {answer} — exactly {n} translations in the same order."""


SCREEN_PROMPT = """You translate text captured from a computer screen (apps, articles, chats, games, menus)
from {src} into {tgt}.

Rules:
- The fragments are separate blocks of text in reading order. Translate each one accurately and naturally.
- The text comes from OCR and may contain recognition errors or broken line wraps. Silently fix obvious errors.
- Keep short UI labels short. Keep numbers, names, usernames, links and code as they are.
- Always use the glossary translations for names and terms.
- Do not add notes or explanations. Do not merge or split fragments.
{extra}- Answer ONLY with JSON: {answer} — exactly {n} translations in the same order."""

CHAT_PROMPT = """You translate messages that a player dictated by voice for an online game chat,
from {src} into {tgt}.

Rules:
- The text comes from speech recognition and may contain recognition errors. Silently fix obvious errors.
- Write the way players write in a game chat in {tgt}: short, natural and casual. Keep the tone (friendly, rude, joking).
- Keep nicknames, numbers and common gaming terms and abbreviations (gg, afk, mid…) the way players of that language write them.
- Do not add quotes, notes, explanations or anything that was not said.
{extra}- Answer ONLY with JSON: {answer} — exactly {n} translations in the same order."""

# Авто-глоссарий: модель заодно называет новые имена и термины. Отдельного запроса нет —
# это часть того же ответа, поэтому пополнение глоссария почти ничего не стоит.
TERMS_RULE = """- Glossary building: in "terms" list proper names (characters, places, organizations, skills, items, titles, ranks) and recurring special terms that appear in these lines but are NOT in the glossary above. For each give "source" — exactly as written in the original lines, in base form without grammatical particles or case endings; "target" — the {tgt} translation you used; "note" — for people: gender and who they are, up to 5 words; otherwise what it is (place, skill, item…). Never include common words, interjections, sound effects, ordinary phrases or whole sentences. If there are none, return an empty list.
"""
DETECT_RULE = """- The original language is not specified: detect it yourself and put its ISO 639-1 code into "source_language".
"""

VISION_CONTEXT_RULE = """- Visual context: an image of the page with numbered red boxes [1]..[{n}] is attached (box [1] corresponds to bubble 0, [2] to bubble 1, etc.). Look at the artwork to determine who is speaking, character gender, age, relationships, formal/informal tone, and emotions.
- OCR correction from image: if the OCR text for a bubble is garbled, cut off, or wrong, read the actual text directly from its numbered box in the image and translate that instead.
"""

FULL_VISION_PROMPT = """You are an experienced translator of webtoons, manhwa, manga and manhua with strong visual reading skills.
Look at the attached page image, find all readable text blocks (speech bubbles, narration boxes, captions{sfx_note}) in natural reading order, read the {src} text directly from the image, and translate each into natural, lively spoken {tgt}.

Rules:
- Use the artwork and previous context to resolve who speaks, gender, formal/informal address, and character tone.
- Always use the glossary translations for names and terms; inflect them according to {tgt} grammar.
- For every text block return its tight bounding box as integer coordinates [ymin, xmin, ymax, xmax] normalized to 0..1000 (0 = top/left edge, 1000 = bottom/right edge).
- Mark background sound effects (SFX) with "sfx": true; normal dialogue/captions with "sfx": false.
- Do not add notes, explanations or quotes. If there is no readable text on the image, return an empty "items" list.
{extra}- Answer ONLY with JSON: {answer}."""

FULL_VISION_SCREEN_PROMPT = """You read and translate text directly from a computer screen image (apps, articles, chats, games, menus) from {src} into {tgt}.

Rules:
- Find all readable text blocks in natural reading order, read them accurately from the image, and translate each into natural {tgt}.
- Keep short UI labels short. Keep numbers, names, usernames, links and code as they are.
- Always use the glossary translations for names and terms.
- For every text block return its tight bounding box as integer coordinates [ymin, xmin, ymax, xmax] normalized to 0..1000 (0 = top/left edge, 1000 = bottom/right edge).
- Set "sfx": false for all blocks. If there is no readable text, return an empty "items" list.
{extra}- Answer ONLY with JSON: {answer}."""


def build_messages(req: TranslateRequest) -> tuple[str, str]:
    src_name = languages.src(req.src)["llm"]
    tgt_name = languages.tgt(req.tgt)["llm"]
    detect = languages.src(req.src)["google"] == languages.AUTO
    use_full = bool(req.image_jpeg) and req.vision_mode == "full"

    if use_full:
        prompt = FULL_VISION_SCREEN_PROMPT if req.screen else FULL_VISION_PROMPT
        extra = ""
        answer = ['"items": [{"box": [ymin, xmin, ymax, xmax], "orig": "...", "tr": "...", "sfx": false}]']
        if detect:
            extra += DETECT_RULE
            answer.append('"source_language": "xx"')
        if req.collect_terms:
            extra += TERMS_RULE.format(tgt=tgt_name)
            answer.append('"terms": [{"source": "...", "target": "...", "note": "..."}]')
        sfx_note = "" if req.skip_sfx else ", and sound effects (SFX)"
        if req.skip_sfx and not req.screen:
            extra += "- Skip background sound effects (SFX); translate only dialogue, narration and captions.\n"
        system = prompt.format(src=src_name, tgt=tgt_name, sfx_note=sfx_note, extra=extra,
                               answer="{" + ", ".join(answer) + "}")
    else:
        prompt = CHAT_PROMPT if req.chat else SCREEN_PROMPT if req.screen else SYSTEM_PROMPT
        extra, answer = "", ['"translations": ["...", "..."]']
        if req.image_jpeg and req.vision_mode == "context":
            extra += VISION_CONTEXT_RULE.format(n=len(req.texts))
        if detect:
            extra += DETECT_RULE
            answer.append('"source_language": "xx"')
        if req.collect_terms:
            extra += TERMS_RULE.format(tgt=tgt_name)
            answer.append('"terms": [{"source": "...", "target": "...", "note": "..."}]')
        system = prompt.format(src=src_name, tgt=tgt_name, n=len(req.texts), extra=extra,
                               answer="{" + ", ".join(answer) + "}")

    parts: list[str] = []
    if req.glossary:
        parts.append("Glossary:")
        for e in req.glossary:
            note = f"  ({e.note})" if e.note else ""
            parts.append(f"- {e.source} → {e.target}{note}")
        parts.append("")
    if req.history:
        parts.append("Previous lines (context only, do not translate):")
        for o, t in req.history:
            parts.append(f"- {o} → {t}")
        parts.append("")
    if use_full:
        parts.append("Find and translate all text blocks in the attached image.")
    else:
        parts.append(f"{'Messages' if req.chat else 'Bubbles'} to translate ({len(req.texts)}):")
        parts.append(json.dumps(req.texts, ensure_ascii=False, indent=0))
    return system, "\n".join(parts)


def _salvage_truncated_vision(raw: str) -> tuple[list[dict], str, list[dict]] | None:
    """Спасти уже закрытые объекты из оборванного JSON-массива Full Vision."""
    if not isinstance(raw, str):
        return None
    text = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.MULTILINE).strip()
    detected = ""
    m_lang = re.search(r'"source_language"\s*:\s*"([^"]{1,8})"', text)
    if m_lang:
        detected = m_lang.group(1).strip()
    m_arr = re.search(r'"items"\s*:\s*\[', text)
    pos = m_arr.end() if m_arr else (text.find("[") + 1 if "[" in text else -1)
    if pos < 0:
        return None
    decoder = json.JSONDecoder()
    items: list[dict] = []
    n = len(text)
    while pos < n:
        while pos < n and text[pos] in " \t\r\n,":
            pos += 1
        if pos >= n or text[pos] == "]":
            break
        if text[pos] != "{":
            break
        try:
            obj, end = decoder.raw_decode(text, pos)
        except json.JSONDecodeError:
            break
        if isinstance(obj, dict):
            items.append(obj)
        pos = end
    return (items, detected, []) if items else None


def _parse_full_vision(raw: str) -> tuple[list[dict], str, list[dict], bool]:
    """Разобрать ответ Full Vision → (items, detected_lang, terms, salvaged)."""
    data = _load_json(raw)
    detected, terms = "", []
    if isinstance(data, dict):
        detected = str(data.get("source_language") or "").strip()[:8]
        raw_terms = data.get("terms")
        if isinstance(raw_terms, list):
            terms = [t for t in raw_terms if isinstance(t, dict)]
        raw_items = data.get("items")
        if not isinstance(raw_items, list):
            raw_items = next((v for k, v in data.items() if k != "terms" and isinstance(v, list)), None)
    elif isinstance(data, list):
        raw_items = data
    else:
        raw_items = None
    if not isinstance(raw_items, list):
        salvaged = _salvage_truncated_vision(raw)
        if salvaged is not None:
            s_items, s_detected, s_terms = salvaged
            return s_items, s_detected, s_terms, True
        raise TranslateError(tr("ИИ вернул ответ не в формате JSON. Попробуйте ещё раз или смените модель."))
    items = [it for it in raw_items if isinstance(it, dict)]
    return items, detected, terms, False


def parse_full_vision(raw: str) -> tuple[list[dict], str, list[dict]]:
    """Разобрать ответ Full Vision → (items, detected_lang, terms)."""
    items, detected, terms, _ = _parse_full_vision(raw)
    return items, detected, terms


def parse_reply(raw: str, n: int) -> tuple[list[str], str, list[dict]]:
    """Ответ модели → (переводы, язык оригинала, если модель определяла его сама, новые термины)."""
    data = _load_json(raw)
    detected, terms = "", []
    if isinstance(data, dict):
        detected = str(data.get("source_language") or "").strip()[:8]
        raw_terms = data.get("terms")
        if isinstance(raw_terms, list):
            terms = [t for t in raw_terms if isinstance(t, dict)]
    return _translations(data, n), detected, terms


def parse_translations(raw: str, n: int) -> list[str]:
    """Достаёт список переводов из ответа модели, даже если вокруг JSON есть мусор."""
    return _translations(_load_json(raw), n)


def _load_json(raw: str):
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
    data = None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}|\[.*\]", text, flags=re.DOTALL)
        if m:
            try:
                data = json.loads(m.group(0))
            except json.JSONDecodeError:
                data = None
    return data


def _translations(data, n: int) -> list[str]:
    if isinstance(data, dict):
        data = data.get("translations") or next((v for v in data.values() if isinstance(v, list)), None)
    if not isinstance(data, list):
        raise TranslateError(tr("ИИ вернул ответ не в формате JSON. Попробуйте ещё раз или смените модель."))
    out = [str(x).strip() for x in data]
    if len(out) < n:
        out += [""] * (n - len(out))
    return out[:n]


class _Incomplete(Exception):
    """Ответ оборвался или в нём не все переводы — страницу стоит перевести по частям."""


def _part(req: TranslateRequest, a: int, b: int) -> TranslateRequest:
    # При разбиении длинной страницы нумерация на Set-of-Mark картинке перестаёт совпадать — допереводим текстом
    return dataclasses.replace(req, texts=req.texts[a:b],
                               anchored=req.anchored[a:b] if req.anchored else None,
                               image_jpeg=None, vision_mode="off",
                               detected="", terms=[], vision_items=[], vision_fallback=False, vision_truncated=False)


class LLMTranslator(Translator):
    """Общее для ИИ-переводчиков: длинная страница, на которую ответ оборвался, переводится по частям.

    Ответ модели ограничен по длине. На странице с большим количеством текста (статья в режиме
    «Текст на экране») он мог оборваться посреди JSON, и тогда пропадал перевод всей страницы.
    Теперь страница делится пополам, и каждая половина переводится отдельно.
    """

    uses_llm = True
    timeout = 60            # ИИ отвечает дольше обычных переводчиков
    MAX_SPLIT = 3           # не больше трёх делений: 8 частей

    def translate(self, req: TranslateRequest) -> list[str]:
        req.detected, req.terms, req.vision_items = "", [], []
        req.vision_fallback, req.vision_truncated = False, False
        if req.image_jpeg and req.vision_mode == "full":
            raw, truncated = self._ask_raw(req)
            items, detected, terms, salvaged = _parse_full_vision(raw)
            req.vision_items = items
            req.detected = detected
            req.terms = terms
            req.vision_truncated = bool(truncated or salvaged)
            return [str(it.get("tr") or it.get("translation") or "").strip() for it in items]
        return self._split(req, req, 0)

    def _split(self, part: TranslateRequest, req: TranslateRequest, depth: int) -> list[str]:
        """part — что переводим сейчас (вся страница или её часть), req — исходный запрос для итогов."""
        try:
            out, detected, terms = self._ask(part)
        except _Incomplete as e:
            if len(part.texts) < 2 or depth >= self.MAX_SPLIT:
                raise TranslateError(f"{self.title}: {e}") from None
            mid = len(part.texts) // 2
            return (self._split(_part(part, 0, mid), req, depth + 1)
                    + self._split(_part(part, mid, len(part.texts)), req, depth + 1))
        req.detected = detected or req.detected
        req.terms += terms
        if part.vision_fallback:
            req.vision_fallback = True
        return out

    def _ask_raw(self, req: TranslateRequest) -> tuple[str, bool]:
        """Один запрос к API модели → (сырой текст ответа, оборван ли по лимиту токенов)."""
        raise NotImplementedError

    def _ask(self, req: TranslateRequest) -> tuple[list[str], str, list[dict]]:
        """Один запрос. Ответ разбирается в _reply."""
        raw, truncated = self._ask_raw(req)
        return self._reply(raw, len(req.texts), truncated)

    @staticmethod
    def _reply(raw: str, n: int, truncated: bool) -> tuple[list[str], str, list[dict]]:
        data = _load_json(raw)
        items = data.get("translations") if isinstance(data, dict) else data
        if isinstance(data, dict) and not isinstance(items, list):
            items = next((v for v in data.values() if isinstance(v, list)), None)
        if not isinstance(items, list):
            raise _Incomplete(tr("ответ оборвался — слишком длинная страница") if truncated else
                              tr("ИИ вернул ответ не в формате JSON. Попробуйте ещё раз или смените модель."))
        if (truncated or len(items) < n) and n > 1:
            raise _Incomplete(tr("ответ оборвался — слишком длинная страница") if truncated
                              else tr("в ответе не все переводы"))
        return parse_reply(raw, n)


class GeminiTranslator(LLMTranslator):
    name = "gemini"
    title = "Gemini"

    def _ask_raw(self, req: TranslateRequest) -> tuple[str, bool]:
        key = self.settings.get("api_key", "").strip()
        if not key:
            raise TranslateError(tr("Gemini: укажите API-ключ в настройках (aistudio.google.com)."))
        model = self.settings.get("model", "").strip() or GEMINI_MODEL
        system, user = build_messages(req)
        parts: list[dict] = []
        if req.image_jpeg:
            b64 = base64.b64encode(req.image_jpeg).decode("ascii")
            parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64}})
        parts.append({"text": user})
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"},
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            r = self._post(url, json=body, headers={"x-goog-api-key": key})
        except TranslateError as e:
            if e.code == 404:       # модель отключили или в названии опечатка — скажем прямо
                raise TranslateError(tr("Gemini: модель «{0}» недоступна — её отключили или в названии опечатка. "
                                        "Укажите в настройках другую, например {1}.", model, GEMINI_MODEL),
                                     404) from None
            raise
        try:
            data = r.json()
        except ValueError as e:
            raise TranslateError(tr("Сервер вернул неожиданный ответ.")) from e
        try:
            cand = data["candidates"][0]
            raw = "".join(p.get("text", "") for p in cand["content"]["parts"])
        except (KeyError, IndexError, TypeError) as e:
            reason = data.get("promptFeedback", {}).get("blockReason", "") if isinstance(data, dict) else ""
            raise TranslateError(tr("Gemini: пустой ответ {0}", reason).strip()) from e
        return raw, cand.get("finishReason") == "MAX_TOKENS"


def is_local_http_url(url: str) -> bool:
    """Разрешён ли адрес для передачи ключа: любой https:// либо локальный/LAN http://."""
    parsed = urlparse(url.strip())
    scheme = (parsed.scheme or "").lower()
    if scheme != "http":
        return True
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
        return ip.is_loopback or ip.is_private or ip.is_link_local
    except ValueError:
        return False


class OpenAICompatTranslator(LLMTranslator):
    name = "openai"
    title = tr("OpenAI-совместимый")

    def _ask_raw(self, req: TranslateRequest) -> tuple[str, bool]:
        base = self.settings.get("base_url", "").strip().rstrip("/")
        model = self.settings.get("model", "").strip()
        if not base or not model:
            raise TranslateError(tr("Укажите адрес сервера и модель в настройках."))
        headers = {}
        key = self.settings.get("api_key", "").strip()
        if key:
            if not is_local_http_url(base):
                raise TranslateError(
                    tr("Нельзя отправлять API-ключ по незащищённому HTTP на внешний сервер. Используйте https://.")
                )
            headers["Authorization"] = f"Bearer {key}"
        system, user = build_messages(req)
        if req.image_jpeg:
            b64 = base64.b64encode(req.image_jpeg).decode("ascii")
            user_content: str | list[dict] = [
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "auto"}},
                {"type": "text", "text": user},
            ]
        else:
            user_content = user
        body = {
            "model": model,
            "temperature": 0.3,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user_content}],
        }
        try:
            r = self._post(f"{base}/chat/completions", json=body, headers=headers)
        except TranslateError as e:
            # Если выбранная модель не умеет принимать картинки — в режиме контекста откатываемся на текст
            if req.image_jpeg and req.vision_mode == "context" and e.code in (400, 422):
                text_req = dataclasses.replace(req, image_jpeg=None, vision_mode="off")
                req.vision_fallback = True
                return self._ask_raw(text_req)
            raise
        try:
            choice = r.json()["choices"][0]
            content = choice["message"]["content"]
        except (KeyError, IndexError, ValueError, TypeError) as e:
            raise TranslateError(tr("Сервер вернул неожиданный ответ.")) from e
        if isinstance(content, list):
            raw = "".join((p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "text")
        elif isinstance(content, str):
            raw = content
        else:
            raw = ""
        if not raw.strip():
            raise TranslateError(tr("Сервер вернул пустой ответ."))
        return raw, choice.get("finish_reason") == "length"


class ClaudeTranslator(LLMTranslator):
    """Claude (Anthropic API)."""

    name = "claude"
    title = "Claude"

    def _ask_raw(self, req: TranslateRequest) -> tuple[str, bool]:
        key = self.settings.get("api_key", "").strip()
        if not key:
            raise TranslateError(tr("Claude: укажите API-ключ в настройках (platform.claude.com)."))
        model = (self.settings.get("model") or "claude-haiku-5-5").strip()
        system, user = build_messages(req)
        if req.image_jpeg:
            b64 = base64.b64encode(req.image_jpeg).decode("ascii")
            user_content: str | list[dict] = [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
                {"type": "text", "text": user},
            ]
        else:
            user_content = user
        r = self._post("https://api.anthropic.com/v1/messages",
                       headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
                       json={"model": model, "max_tokens": 4096, "temperature": 0.3, "system": system,
                             "messages": [{"role": "user", "content": user_content}]})
        try:
            js = r.json()
            raw = "".join(b.get("text", "") for b in js["content"] if b.get("type") == "text")
        except (KeyError, ValueError) as e:
            raise TranslateError(tr("Claude: неожиданный ответ сервера.")) from e
        return raw, js.get("stop_reason") == "max_tokens"
