"""Синхронизация пользовательских глоссариев, словарика и профилей тайтлов (ПК ↔ Android).

Единый формат пакета (``.atlate.json`` и HTTP ``POST /sync``):
{
  "format": "atlate-sync",
  "version": 1,
  "exported_at": 1797500000,
  "device": "desktop",
  "glossaries": { "<file>.json": { "name": ..., "source_lang": ..., "target_lang": ..., "auto": ..., "entries": [...] } },
  "vocabulary": [ { "word": ..., "translation": ..., "note": ..., "lang": ..., "tgt": ..., "context": ..., "context_tr": ..., "title": ..., "added": 1797490000 } ],
  "titles": [ { "id": ..., "name": ..., "glossary": ..., "updated": 1797498000, "history": [[orig, tr], ...], "cache": {...} } ]
}

API-ключи и платформенные координаты экрана (``Title.profile``) в пакет не включаются.
Слияние всегда двустороннее и неразрушающее: новые записи добавляются на обе стороны.
"""

from __future__ import annotations

import json
import re
import tempfile
import threading
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import titles, vocab
from .config import GLOSSARY_DIR
from .glossary import BUNDLED, Glossary, GlossaryEntry, _key as glossary_key

FORMAT = "atlate-sync"
VERSION = 1
_SYNC_LOCK = threading.Lock()
_WIN_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


@dataclass
class SyncStats:
    glossaries_added: int = 0
    glossary_entries_added: int = 0
    vocab_added: int = 0
    titles_added: int = 0
    title_lines_added: int = 0

    @property
    def total_added(self) -> int:
        return (self.glossaries_added + self.glossary_entries_added
                + self.vocab_added + self.titles_added + self.title_lines_added)

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


def _norm_ts(raw) -> int:
    try:
        v = int(float(raw or 0))
    except (TypeError, ValueError):
        return 0
    # Android хранит Title.updated в миллисекундах, ПК — в секундах
    return v // 1000 if v > 10_000_000_000 else max(0, v)


def _safe_glossary_file(name: str) -> str:
    raw = str(name or "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw:
        return ""
    base = Path(raw).name.strip()
    if base.lower().endswith(".json"):
        stem = base[:-5]
    else:
        stem = base
    stem = _WIN_BAD_CHARS.sub("_", stem).strip(" .")
    if not stem:
        return ""
    if stem.upper() in _WIN_RESERVED:
        stem = f"_{stem}"
    base = f"{stem}.json"
    if base in BUNDLED:
        return ""
    return base


def _safe_title_id(tid: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_\-]", "", str(tid or "").strip())
    return clean[:32]


def export_bundle(glossary_dir: Path | None = None, vocab_path: Path | None = None,
                  titles_dir: Path | None = None, device: str = "desktop") -> dict:
    """Собрать локальные пользовательские глоссарии, словарик и тайтлы в единый пакет."""
    g_dir = Path(glossary_dir or GLOSSARY_DIR)
    v_path = Path(vocab_path or vocab.PATH)
    t_dir = Path(titles_dir or titles.TITLES_DIR)

    glossaries: dict[str, dict] = {}
    if g_dir.is_dir():
        for p in sorted(g_dir.glob("*.json")):
            if p.name in BUNDLED:
                continue
            try:
                g = Glossary.load(p)
            except (OSError, ValueError):
                continue
            entries = []
            for e in g.entries:
                if not e.source.strip():
                    continue
                d = {"source": e.source, "target": e.target, "note": e.note}
                if e.auto:
                    d["auto"] = True
                entries.append(d)
            glossaries[p.name] = {
                "name": g.name or p.stem,
                "source_lang": g.source_lang,
                "target_lang": g.target_lang,
                "auto": bool(g.auto),
                "entries": entries,
            }

    vocabulary = [asdict(e) for e in vocab.load(v_path)]

    title_list: list[dict] = []
    if t_dir.is_dir():
        for p in sorted(t_dir.glob("*.json")):
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                t = titles.Title.from_dict(raw)
            except (OSError, ValueError, KeyError):
                continue
            title_list.append({
                "id": _safe_title_id(t.id) or p.stem,
                "name": t.name,
                "glossary": t.glossary,
                "updated": _norm_ts(t.updated),
                "history": [[o, tr_] for o, tr_ in t.history],
                "cache": dict(t.cache),
            })

    return {
        "format": FORMAT,
        "version": VERSION,
        "exported_at": int(time.time()),
        "device": device,
        "glossaries": glossaries,
        "vocabulary": vocabulary,
        "titles": title_list,
    }


def validate_bundle(data: object) -> dict:
    if not isinstance(data, dict):
        raise ValueError("Invalid sync bundle: expected JSON object")
    if data.get("format") != FORMAT:
        raise ValueError("Invalid sync bundle: unexpected format")
    ver = data.get("version")
    if not isinstance(ver, int) or ver < 1 or ver > VERSION:
        raise ValueError(f"Unsupported sync bundle version: {ver}")
    return data


def _merge_glossary_entries(local_entries: list[dict], remote_entries: list[dict]) -> tuple[list[dict], int]:
    merged: list[dict] = []
    by_key: dict[str, int] = {}

    def ingest(raw_list: list[dict], is_remote: bool) -> int:
        added = 0
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            src = str(item.get("source", "")).strip()
            if not src:
                continue
            tgt = str(item.get("target", "")).strip()
            note = str(item.get("note", "")).strip()
            auto = bool(item.get("auto", False))
            k = glossary_key(src) or src.casefold()
            if k not in by_key:
                entry = {"source": src, "target": tgt, "note": note}
                if auto:
                    entry["auto"] = True
                by_key[k] = len(merged)
                merged.append(entry)
                if is_remote:
                    added += 1
            else:
                cur = merged[by_key[k]]
                cur_auto = bool(cur.get("auto", False))
                # Ручная запись приоритетнее автоматической; пустые поля дополняются
                if cur_auto and not auto and tgt:
                    cur["source"] = src
                    cur["target"] = tgt
                    cur.pop("auto", None)
                    if note:
                        cur["note"] = note
                else:
                    if not cur.get("target") and tgt:
                        cur["target"] = tgt
                    if not cur.get("note") and note:
                        cur["note"] = note
        return added

    ingest(local_entries, is_remote=False)
    added = ingest(remote_entries, is_remote=True)
    return merged, added


def _merge_vocab(local_list: list[dict], remote_list: list[dict]) -> tuple[list[dict], int]:
    by_key: dict[tuple[str, str], dict] = {}
    order: list[tuple[str, str]] = []

    def norm_entry(d: dict) -> dict | None:
        if not isinstance(d, dict):
            return None
        word = str(d.get("word", "")).strip()
        if not word:
            return None
        return {
            "word": word,
            "translation": str(d.get("translation", "")).strip(),
            "note": str(d.get("note", "")).strip(),
            "lang": str(d.get("lang", "")).strip(),
            "tgt": str(d.get("tgt", "")).strip(),
            "context": str(d.get("context", "")).strip(),
            "context_tr": str(d.get("context_tr", "")).strip(),
            "title": str(d.get("title", "")).strip(),
            "added": _norm_ts(d.get("added")),
        }

    for raw in local_list:
        e = norm_entry(raw)
        if not e:
            continue
        k = (e["lang"].split("-")[0], e["word"].casefold())
        if k not in by_key:
            by_key[k] = e
            order.append(k)

    added = 0
    for raw in remote_list:
        e = norm_entry(raw)
        if not e:
            continue
        k = (e["lang"].split("-")[0], e["word"].casefold())
        if k not in by_key:
            by_key[k] = e
            order.append(k)
            added += 1
        else:
            cur = by_key[k]
            newer = e["added"] > cur["added"]
            for field in ("translation", "note", "context", "context_tr", "title", "tgt"):
                if not cur[field] and e[field]:
                    cur[field] = e[field]
                elif newer and e[field]:
                    cur[field] = e[field]
            if e["added"] > cur["added"]:
                cur["added"] = e["added"]

    merged = sorted((by_key[k] for k in order), key=lambda x: x["added"], reverse=True)
    return merged, added


def _merge_titles(local_list: list[dict], remote_list: list[dict]) -> tuple[list[dict], int, int]:
    merged: list[dict] = []
    by_id: dict[str, int] = {}
    by_name: dict[str, int] = {}

    def norm_title(d: dict) -> dict | None:
        if not isinstance(d, dict):
            return None
        tid = _safe_title_id(d.get("id", ""))
        name = str(d.get("name", "")).strip()
        if not tid and not name:
            return None
        if not tid:
            tid = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:16] or "title"
        hist: list[list[str]] = []
        for p in d.get("history") or []:
            if isinstance(p, (list, tuple)) and len(p) == 2:
                o, t = str(p[0]), str(p[1])
                if o or t:
                    hist.append([o, t])
        cache = {str(k): str(v) for k, v in (d.get("cache") or {}).items()} if isinstance(d.get("cache"), dict) else {}
        return {
            "id": tid,
            "name": name or tid,
            "glossary": str(d.get("glossary", "")).strip(),
            "updated": _norm_ts(d.get("updated")),
            "history": hist[-titles.MAX_HISTORY:],
            "cache": cache,
        }

    for raw in local_list:
        t = norm_title(raw)
        if not t:
            continue
        idx = len(merged)
        merged.append(t)
        by_id[t["id"]] = idx
        if t["name"]:
            by_name[t["name"].casefold()] = idx

    titles_added = 0
    lines_added = 0
    for raw in remote_list:
        t = norm_title(raw)
        if not t:
            continue
        idx = by_id.get(t["id"])
        if idx is None and t["name"]:
            idx = by_name.get(t["name"].casefold())
        if idx is None:
            idx = len(merged)
            merged.append(t)
            by_id[t["id"]] = idx
            if t["name"]:
                by_name[t["name"].casefold()] = idx
            titles_added += 1
            lines_added += len(t["history"])
        else:
            cur = merged[idx]
            newer = t["updated"] > cur["updated"]
            if (newer and t["name"]) or not cur["name"]:
                cur["name"] = t["name"]
            if (newer and t["glossary"]) or not cur["glossary"]:
                cur["glossary"] = t["glossary"]
            if t["updated"] > cur["updated"]:
                cur["updated"] = t["updated"]

            # Слияние истории реплик без дублей
            seen = {(p[0], p[1]) for p in cur["history"]}
            before = len(cur["history"])
            for pair in t["history"]:
                key = (pair[0], pair[1])
                if key not in seen:
                    cur["history"].append(pair)
                    seen.add(key)
            lines_added += max(0, len(cur["history"]) - before)
            if len(cur["history"]) > titles.MAX_HISTORY:
                cur["history"] = cur["history"][-titles.MAX_HISTORY:]

            # Слияние кэша переводов
            cache = OrderedDict(cur["cache"])
            for k, v in t["cache"].items():
                if k not in cache or newer:
                    cache[k] = v
            while len(cache) > titles.MAX_CACHE:
                cache.popitem(last=False)
            cur["cache"] = dict(cache)

    merged.sort(key=lambda x: x["updated"], reverse=True)
    return merged, titles_added, lines_added


def merge_bundles(local: dict, remote: dict) -> tuple[dict, SyncStats]:
    """Двустороннее умное слияние локального и удалённого пакетов."""
    validate_bundle(local)
    validate_bundle(remote)
    stats = SyncStats()

    # 1. Глоссарии
    merged_gloss: dict[str, dict] = {}
    local_g = local.get("glossaries") if isinstance(local.get("glossaries"), dict) else {}
    remote_g = remote.get("glossaries") if isinstance(remote.get("glossaries"), dict) else {}

    for fname, g in local_g.items():
        safe = _safe_glossary_file(fname)
        if not safe or not isinstance(g, dict):
            continue
        entries, _ = _merge_glossary_entries(g.get("entries") or [], [])
        merged_gloss[safe] = {
            "name": str(g.get("name") or Path(safe).stem),
            "source_lang": str(g.get("source_lang") or ""),
            "target_lang": str(g.get("target_lang") or ""),
            "auto": bool(g.get("auto", False)),
            "entries": entries,
        }

    for fname, g in remote_g.items():
        safe = _safe_glossary_file(fname)
        if not safe or not isinstance(g, dict):
            continue
        r_entries = g.get("entries") if isinstance(g.get("entries"), list) else []
        if safe not in merged_gloss:
            entries, _ = _merge_glossary_entries([], r_entries)
            merged_gloss[safe] = {
                "name": str(g.get("name") or Path(safe).stem),
                "source_lang": str(g.get("source_lang") or ""),
                "target_lang": str(g.get("target_lang") or ""),
                "auto": bool(g.get("auto", False)),
                "entries": entries,
            }
            stats.glossaries_added += 1
            stats.glossary_entries_added += len(entries)
        else:
            cur = merged_gloss[safe]
            entries, added = _merge_glossary_entries(cur["entries"], r_entries)
            cur["entries"] = entries
            if not cur["source_lang"] and g.get("source_lang"):
                cur["source_lang"] = str(g["source_lang"])
            if not cur["target_lang"] and g.get("target_lang"):
                cur["target_lang"] = str(g["target_lang"])
            if g.get("auto"):
                cur["auto"] = True
            stats.glossary_entries_added += added

    # 2. Словарик
    local_v = local.get("vocabulary") if isinstance(local.get("vocabulary"), list) else []
    remote_v = remote.get("vocabulary") if isinstance(remote.get("vocabulary"), list) else []
    merged_vocab, vocab_added = _merge_vocab(local_v, remote_v)
    stats.vocab_added = vocab_added

    # 3. Тайтлы
    local_t = local.get("titles") if isinstance(local.get("titles"), list) else []
    remote_t = remote.get("titles") if isinstance(remote.get("titles"), list) else []
    merged_titles, t_added, l_added = _merge_titles(local_t, remote_t)
    stats.titles_added = t_added
    stats.title_lines_added = l_added

    out = {
        "format": FORMAT,
        "version": VERSION,
        "exported_at": int(time.time()),
        "device": local.get("device", "desktop"),
        "glossaries": merged_gloss,
        "vocabulary": merged_vocab,
        "titles": merged_titles,
    }
    return out, stats


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=path.stem + ".", suffix=".tmp", delete=False,
        ) as f:
            f.write(text)
            tmp_path = Path(f.name)
        tmp_path.replace(path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def apply_bundle(remote: dict, glossary_dir: Path | None = None, vocab_path: Path | None = None,
                 titles_dir: Path | None = None) -> tuple[dict, SyncStats]:
    """Объединить входящий пакет с локальными данными и сохранить на диск. Возвращает (итоговый пакет, статистику)."""
    validate_bundle(remote)
    g_dir = Path(glossary_dir or GLOSSARY_DIR)
    v_path = Path(vocab_path or vocab.PATH)
    t_dir = Path(titles_dir or titles.TITLES_DIR)

    with _SYNC_LOCK:
        local = export_bundle(g_dir, v_path, t_dir)
        merged, stats = merge_bundles(local, remote)

        # Сохранить глоссарии
        g_dir.mkdir(parents=True, exist_ok=True)
        for fname, g in merged["glossaries"].items():
            safe = _safe_glossary_file(fname)
            if not safe:
                continue
            entries = [GlossaryEntry(e["source"], e.get("target", ""), e.get("note", ""), bool(e.get("auto", False)))
                       for e in g.get("entries", [])]
            gl = Glossary(name=g.get("name", Path(safe).stem), source_lang=g.get("source_lang", ""),
                          entries=entries, path=g_dir / safe, auto=bool(g.get("auto", False)),
                          target_lang=g.get("target_lang", ""))
            gl.save(g_dir / safe)

        # Сохранить словарик
        v_entries = [vocab.Entry(**{k: v for k, v in d.items() if k in vocab.Entry.__dataclass_fields__})
                     for d in merged["vocabulary"]]
        vocab.save(v_entries, v_path)

        # Сохранить тайтлы (бережно сохраняя локальный Title.profile с координатами экрана!)
        t_dir.mkdir(parents=True, exist_ok=True)
        with titles.LOCK:
            for td in merged["titles"]:
                tid = _safe_title_id(td["id"])
                if not tid:
                    continue
                p = t_dir / f"{tid}.json"
                local_profile = {}
                if p.exists():
                    try:
                        existing = json.loads(p.read_text(encoding="utf-8"))
                        if isinstance(existing.get("profile"), dict):
                            local_profile = existing["profile"]
                    except (OSError, ValueError):
                        pass
                t = titles.Title.from_dict(td)
                t.profile = local_profile
                _atomic_write(p, json.dumps(t.to_dict(), ensure_ascii=False))

    return merged, stats


def export_file(target: Path, glossary_dir: Path | None = None, vocab_path: Path | None = None,
                titles_dir: Path | None = None) -> dict:
    bundle = export_bundle(glossary_dir, vocab_path, titles_dir)
    _atomic_write(Path(target), json.dumps(bundle, ensure_ascii=False, indent=2))
    return bundle


def import_file(source: Path, glossary_dir: Path | None = None, vocab_path: Path | None = None,
                titles_dir: Path | None = None) -> SyncStats:
    data = json.loads(Path(source).read_text(encoding="utf-8"))
    _, stats = apply_bundle(data, glossary_dir, vocab_path, titles_dir)
    return stats


def make_sync_uri(host: str, port: int, token: str) -> str:
    return f"atlate-sync://{host}:{int(port)}?t={token}"


def parse_sync_uri(uri: str) -> tuple[str, int, str]:
    u = urlparse(uri.strip())
    if u.scheme != "atlate-sync" or not u.hostname or not u.port:
        raise ValueError("Invalid sync URI")
    token = (parse_qs(u.query).get("t") or [""])[0].strip()
    if not token:
        raise ValueError("Missing sync token")
    return u.hostname, int(u.port), token
