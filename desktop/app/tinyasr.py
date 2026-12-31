"""TinyASR (Telegram): сверхлёгкое офлайн-распознавание речи на CPU через ctypes.

* Нативная библиотека `tinyasr.dll` (Rust C API v10, Apache 2.0) лежит в `libs/` и собирается
  из зафиксированного коммита `dkaraush/tinyasr`.
* Модели скачиваются с Hugging Face (`TelegramMessenger/TinyASR`, зафиксированная ревизия)
  языковыми пакетами по ~30–37 МБ: один пакет `en-ru-uk.tzf` покрывает сразу русский, английский
  и украинский. Рядом лежат общие `silero_vad.onnx` (~2 МБ) и `tinylid.bin` (~4 МБ).
* Файлы хранятся распакованными, чтобы `tinyasr_load_file` читал тензоры потоком без лишнего
  копирования в RAM.
"""

from __future__ import annotations

import ctypes
import gzip
import json
import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np

from . import languages
from .i18n import tr

API_VERSION = 10
HF_REPO = "TelegramMessenger/TinyASR"
HF_REV = "0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239"
HF = os.environ.get("HF_ENDPOINT", "https://huggingface.co").rstrip("/")

# Общие файлы для любого языкового пакета: (удалённое имя .gz, локальное имя, примерный размер в МБ)
BASE_FILES: tuple[tuple[str, str, int], ...] = (
    ("silero_vad.onnx.gz", "silero_vad.onnx", 2),
    ("tinylid.bin.gz", "tinylid.bin", 4),
)

# Код языка ATlate (voice_languages) → (удалённый .tzf.gz, код языка внутри TinyASR, размер скачивания в МБ)
LANG_PACKS: dict[str, tuple[str, str, int]] = {
    "ru": ("en-ru-uk.tzf.gz", "ru", 33),
    "uk": ("en-ru-uk.tzf.gz", "uk", 33),
    "en": ("en-ru-uk.tzf.gz", "en", 33),
    "be": ("be.tzf.gz", "be", 35),
    "kk": ("kk-ky.tzf.gz", "kk", 36),
    "uz": ("uz.tzf.gz", "uz-Latn", 33),
    "de": ("fr-de.tzf.gz", "de", 31),
    "fr": ("fr-de.tzf.gz", "fr", 31),
    "es": ("en-es-it-pt.tzf.gz", "es", 31),
    "pt": ("en-es-it-pt.tzf.gz", "pt", 31),
    "it": ("en-es-it-pt.tzf.gz", "it", 31),
    "pl": ("pl-cs-sk.tzf.gz", "pl", 30),
    "cs": ("pl-cs-sk.tzf.gz", "cs", 30),
    "tr": ("tr-az.tzf.gz", "tr", 30),
    "id": ("id-ms.tzf.gz", "id", 30),
    "vi": ("vi.tzf.gz", "vi", 35),
    "th": ("th-lo.tzf.gz", "th", 35),
    "ar": ("ar.tzf.gz", "ar", 30),
    "ko": ("ko.tzf.gz", "ko", 36),
    "ja": ("ja.tzf.gz", "ja", 37),
    "zh": ("zh.tzf.gz", "zh-Hans", 36),
    "zh-tw": ("zh.tzf.gz", "zh-Hant", 36),
}

_LIB_LOCK = threading.Lock()
_LIB: ctypes.CDLL | None = None
_LIB_CHECKED = False


class TinyAsrError(RuntimeError):
    """Ошибка загрузки, скачивания или распознавания в TinyASR."""


def _lib_names() -> tuple[str, ...]:
    if sys.platform == "win32":
        return ("tinyasr.dll",)
    if sys.platform == "darwin":
        return ("libtinyasr.dylib",)
    return ("libtinyasr.so",)


def find_library() -> Path | None:
    """Найти нативную библиотеку tinyasr в сборке (libs/) или по переменной ATLATE_TINYASR_LIB."""
    env = os.environ.get("ATLATE_TINYASR_LIB", "").strip()
    if env:
        p = Path(env)
        if p.is_file():
            return p
    roots = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass) / "libs")
    roots.append(Path(__file__).resolve().parents[1] / "libs")
    for root in roots:
        for name in _lib_names():
            cand = root / name
            if cand.is_file():
                return cand
    return None


def _bind(lib: ctypes.CDLL) -> ctypes.CDLL:
    c_f_ptr = ctypes.POINTER(ctypes.c_float)

    lib.tinyasr_version.argtypes = []
    lib.tinyasr_version.restype = ctypes.c_uint32

    lib.tinyasr_load_file.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t]
    lib.tinyasr_load_file.restype = ctypes.c_void_p

    lib.tinyasr_free.argtypes = [ctypes.c_void_p]
    lib.tinyasr_free.restype = None

    lib.tinyasr_set_threads.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.tinyasr_set_threads.restype = None

    lib.tinyasr_file_new.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t]
    lib.tinyasr_file_new.restype = ctypes.c_void_p

    lib.tinyasr_file_set_context.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
                                             ctypes.c_float]
    lib.tinyasr_file_set_context.restype = None

    lib.tinyasr_file_push.argtypes = [ctypes.c_void_p, c_f_ptr, ctypes.c_size_t]
    lib.tinyasr_file_push.restype = None

    lib.tinyasr_file_finish.argtypes = [ctypes.c_void_p]
    lib.tinyasr_file_finish.restype = None

    lib.tinyasr_file_next.argtypes = [ctypes.c_void_p]
    lib.tinyasr_file_next.restype = ctypes.c_char_p

    lib.tinyasr_file_free.argtypes = [ctypes.c_void_p]
    lib.tinyasr_file_free.restype = None

    lib.tinylid_load.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
    lib.tinylid_load.restype = ctypes.c_void_p

    lib.tinylid_free.argtypes = [ctypes.c_void_p]
    lib.tinylid_free.restype = None

    lib.tinylid_set_vad.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
    lib.tinylid_set_vad.restype = ctypes.c_int32

    lib.tinylid_set_threads.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.tinylid_set_threads.restype = None

    lib.tinylid_detect.argtypes = [ctypes.c_void_p, c_f_ptr, ctypes.c_size_t, ctypes.c_char_p,
                                   ctypes.c_char_p, ctypes.c_size_t, c_f_ptr]
    lib.tinylid_detect.restype = ctypes.c_int32
    return lib


def load_library() -> ctypes.CDLL | None:
    """Загрузить tinyasr.dll один раз; вернуть None, если библиотеки нет или версия API не совпала."""
    global _LIB, _LIB_CHECKED
    with _LIB_LOCK:
        if _LIB_CHECKED:
            return _LIB
        _LIB_CHECKED = True
        path = find_library()
        if path is None:
            return None
        try:
            lib = _bind(ctypes.CDLL(str(path)))
            if int(lib.tinyasr_version()) != API_VERSION:
                return None
            _LIB = lib
            return _LIB
        except (OSError, AttributeError):
            return None


def available() -> bool:
    """Доступна ли нативная библиотека TinyASR в этой сборке."""
    return load_library() is not None


# ================================================================ языковые пакеты и загрузка
def pack_for_lang(code: str) -> tuple[str, str, int]:
    """Код языка ATlate → (удалённый .tzf.gz, код внутри TinyASR, размер МБ)."""
    return LANG_PACKS.get(code) or LANG_PACKS["en"]


def _local_pack_name(remote_gz: str) -> str:
    return remote_gz[:-3] if remote_gz.endswith(".gz") else remote_gz


def needed_files(langs: tuple[str, ...] | list[str]) -> list[tuple[str, str, int]]:
    """Список нужных файлов (удалённый .gz, локальное имя, размер МБ) для заданных языков, без дублей."""
    out: list[tuple[str, str, int]] = list(BASE_FILES)
    seen = {local for _, local, _ in out}
    for code in langs or ("ru", "en"):
        remote, _tcode, mb = pack_for_lang(code)
        local = _local_pack_name(remote)
        if local not in seen:
            seen.add(local)
            out.append((remote, local, mb))
    return out


def packs_ready(langs: tuple[str, ...] | list[str], models_dir: Path) -> bool:
    """Все ли файлы (VAD, tinylid и языковые пакеты) скачаны и непустые."""
    return all((models_dir / local).is_file() and (models_dir / local).stat().st_size > 0
               for _, local, _ in needed_files(langs))


def download_mb(langs: tuple[str, ...] | list[str], models_dir: Path | None = None,
                missing_only: bool = False) -> int:
    """Примерный размер загрузки (в МБ) для заданных языков (всех или только недостающих)."""
    total = 0
    for _, local, mb in needed_files(langs):
        if missing_only and models_dir is not None:
            p = models_dir / local
            if p.is_file() and p.stat().st_size > 0:
                continue
        total += mb
    return total


def download_packs(langs: tuple[str, ...] | list[str], models_dir: Path,
                   progress: Callable[[int, int], None] | None = None,
                   cancelled: Callable[[], bool] | None = None) -> None:
    """Скачать недостающие файлы TinyASR в models_dir, распаковав .gz атомарно через .part."""
    import requests

    files = [(r, l, mb) for r, l, mb in needed_files(langs)
             if not ((models_dir / l).is_file() and (models_dir / l).stat().st_size > 0)]
    if not files:
        if progress is not None:
            progress(1, 1)
        return
    models_dir.mkdir(parents=True, exist_ok=True)
    total = sum(mb * 1_000_000 for _, _, mb in files)
    done = 0
    hf_base = os.environ.get("HF_ENDPOINT", HF).rstrip("/")
    try:
        with requests.Session() as http:
            for remote, local, mb in files:
                url = f"{hf_base}/{HF_REPO}/resolve/{HF_REV}/models/{remote}"
                dest = models_dir / local
                tmp_gz = models_dir / f"{remote}.part"
                tmp_out = models_dir / f"{local}.part"
                for p in (tmp_gz, tmp_out):
                    p.unlink(missing_ok=True)
                try:
                    with http.get(url, stream=True, timeout=30) as r:
                        r.raise_for_status()
                        size = int(r.headers.get("Content-Length") or 0)
                        if size:
                            total = max(done + size, total - mb * 1_000_000 + size)
                        got = 0
                        with open(tmp_gz, "wb") as f:
                            for chunk in r.iter_content(1 << 19):
                                if cancelled is not None and cancelled():
                                    raise TinyAsrError(tr("Загрузка отменена."))
                                f.write(chunk)
                                got += len(chunk)
                                done += len(chunk)
                                if progress is not None:
                                    progress(done, max(total, done))
                        if size and got != size:
                            raise TinyAsrError(tr("Файл модели скачался не полностью — попробуйте ещё раз."))
                    with gzip.open(tmp_gz, "rb") as src_f, open(tmp_out, "wb") as dst_f:
                        while True:
                            if cancelled is not None and cancelled():
                                raise TinyAsrError(tr("Загрузка отменена."))
                            block = src_f.read(1 << 20)
                            if not block:
                                break
                            dst_f.write(block)
                    tmp_out.replace(dest)
                finally:
                    tmp_gz.unlink(missing_ok=True)
                    tmp_out.unlink(missing_ok=True)
    except TinyAsrError:
        raise
    except Exception as e:  # noqa: BLE001 — сеть, диск, битый gzip
        raise TinyAsrError(tr("Не удалось скачать модель распознавания: {0}", e)) from e


# ================================================================ распознавание
def _join_words(items: list[dict]) -> str:
    """Собрать слова из JSON TinyASR, уважая флаг join=true (китайский/японский/тайский без пробелов)."""
    parts: list[str] = []
    for w in items:
        t = w.get("text") or ""
        if not t:
            continue
        if parts and not w.get("join"):
            parts.append(" ")
        parts.append(t)
    return "".join(parts).strip()


def _context_hint(words: tuple[str, ...] | list[str]) -> str:
    """Подсказка из словаря для чата (слова от 3 символов, не длиннее 300 знаков)."""
    seen: list[str] = []
    for w in words:
        w = w.strip()
        if len(w) >= 3 and w.lower() not in (x.lower() for x in seen):
            seen.append(w)
    out = ""
    for w in seen:
        if len(out) + len(w) + 2 > 300:
            break
        out = f"{out}, {w}" if out else w
    return out


class TinyAsrEngine:
    """Кэш загруженных моделей TinyASR + tinylid (потокобезопасный, ленивый)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._dir: Path | None = None
        self._lid: int = 0
        self._models: dict[str, int] = {}

    def unload(self) -> None:
        with self._lock:
            self._unload_locked()

    def _unload_locked(self) -> None:
        lib = _LIB
        if lib is not None:
            for ptr in self._models.values():
                if ptr:
                    lib.tinyasr_free(ptr)
            if self._lid:
                lib.tinylid_free(self._lid)
        self._models.clear()
        self._lid = 0
        self._dir = None

    def _ensure_dir_locked(self, models_dir: Path) -> ctypes.CDLL:
        lib = load_library()
        if lib is None:
            raise TinyAsrError(tr("Библиотека TinyASR не найдена в этой сборке."))
        if self._dir is not None and self._dir != models_dir:
            self._unload_locked()
        self._dir = models_dir
        return lib

    def _load_lid_locked(self, lib: ctypes.CDLL, models_dir: Path, threads: int) -> int:
        if self._lid:
            return self._lid
        lid_path = models_dir / "tinylid.bin"
        vad_path = models_dir / "silero_vad.onnx"
        if not lid_path.is_file() or not vad_path.is_file():
            raise TinyAsrError(tr("Модель распознавания не скачана — скачайте её в карточке «Голос в чат»."))
        lid_bytes = lid_path.read_bytes()
        vad_bytes = vad_path.read_bytes()
        h = lib.tinylid_load(lid_bytes, len(lid_bytes))
        if not h:
            raise TinyAsrError(tr("Не удалось загрузить модель определения языка (tinylid)."))
        lib.tinylid_set_vad(h, vad_bytes, len(vad_bytes))
        lib.tinylid_set_threads(h, max(1, int(threads)))
        self._lid = h
        return h

    def _load_pack_locked(self, lib: ctypes.CDLL, pack_local: str, models_dir: Path, threads: int) -> int:
        ptr = self._models.get(pack_local)
        if ptr:
            return ptr
        asr_path = models_dir / pack_local
        vad_path = models_dir / "silero_vad.onnx"
        if not asr_path.is_file() or not vad_path.is_file():
            raise TinyAsrError(tr("Модель распознавания не скачана — скачайте её в карточке «Голос в чат»."))
        err = ctypes.create_string_buffer(512)
        m = lib.tinyasr_load_file(str(asr_path).encode("utf-8"), str(vad_path).encode("utf-8"), err, len(err))
        if not m:
            reason = err.value.decode("utf-8", "replace").strip()
            raise TinyAsrError(tr("Не удалось загрузить модель TinyASR: {0}", reason or pack_local))
        lib.tinyasr_set_threads(m, max(1, int(threads)))
        self._models[pack_local] = m
        return m

    def preload(self, langs: tuple[str, ...] | list[str], models_dir: Path, threads: int) -> None:
        with self._lock:
            if not packs_ready(langs, models_dir):
                return
            lib = self._ensure_dir_locked(models_dir)
            self._load_lid_locked(lib, models_dir, threads)
            for code in langs:
                remote, _tcode, _mb = pack_for_lang(code)
                self._load_pack_locked(lib, _local_pack_name(remote), models_dir, threads)

    def _transcribe_locked(self, lib: ctypes.CDLL, model_ptr: int, lang_code: str,
                           pcm: np.ndarray, words: tuple[str, ...] | list[str], beam: int = 4) -> str:
        err = ctypes.create_string_buffer(512)
        f = lib.tinyasr_file_new(model_ptr, lang_code.encode("utf-8"), int(beam), err, len(err))
        if not f:
            reason = err.value.decode("utf-8", "replace").strip()
            raise TinyAsrError(tr("Не удалось запустить распознавание TinyASR: {0}", reason or lang_code))
        try:
            ctx = _context_hint(words)
            if ctx:
                lib.tinyasr_file_set_context(f, ctx.encode("utf-8"), b"", b"", ctypes.c_float(0.0))
            items: list[dict] = []

            def drain() -> None:
                while True:
                    raw = lib.tinyasr_file_next(f)
                    if not raw:
                        break
                    items.extend(json.loads(raw.decode("utf-8")))

            n = len(pcm)
            c_f_ptr = ctypes.POINTER(ctypes.c_float)
            for off in range(0, n, 80000):
                chunk = np.ascontiguousarray(pcm[off:off + 80000], dtype=np.float32)
                lib.tinyasr_file_push(f, chunk.ctypes.data_as(c_f_ptr), len(chunk))
                drain()
            lib.tinyasr_file_finish(f)
            drain()
            return _join_words(items)
        finally:
            lib.tinyasr_file_free(f)

    def recognize(self, audio: np.ndarray, mine: str, chat: str, models_dir: Path,
                  threads: int, words: tuple[str, ...] | list[str] = ()) -> tuple[str, str]:
        """Распознать речь и вернуть (текст, наш код языка). На тишине и шуме — ('', mine)."""
        pcm = np.ascontiguousarray(audio, dtype=np.float32).ravel()
        if not len(pcm):
            return "", mine
        m_remote, m_tcode, _ = pack_for_lang(mine)
        c_remote, c_tcode, _ = pack_for_lang(chat)
        m_local, c_local = _local_pack_name(m_remote), _local_pack_name(c_remote)
        same_spoken = m_tcode.split("-")[0].lower() == c_tcode.split("-")[0].lower()

        with self._lock:
            lib = self._ensure_dir_locked(models_dir)
            lid = self._load_lid_locked(lib, models_dir, threads)
            c_f_ptr = ctypes.POINTER(ctypes.c_float)
            out_lang = ctypes.create_string_buffer(32)
            out_prob = ctypes.c_float(0.0)
            cands = m_tcode if same_spoken else f"{m_tcode},{c_tcode}"
            rc = lib.tinylid_detect(lid, pcm.ctypes.data_as(c_f_ptr), len(pcm), cands.encode("utf-8"),
                                    out_lang, len(out_lang), ctypes.byref(out_prob))
            if rc == 0:
                return "", mine

            detected = out_lang.value.decode("utf-8", "replace").strip() if rc == 1 else m_tcode
            if not same_spoken and detected.lower() == c_tcode.lower():
                chosen, chosen_local, chosen_tcode = chat, c_local, c_tcode
                other, other_local, other_tcode = mine, m_local, m_tcode
            else:
                chosen, chosen_local, chosen_tcode = mine, m_local, m_tcode
                other, other_local, other_tcode = chat, c_local, c_tcode

            m_ptr = self._load_pack_locked(lib, chosen_local, models_dir, threads)
            text = self._transcribe_locked(lib, m_ptr, chosen_tcode, pcm, words if chosen == mine else ())

            # Короткие выкрики («GG», «Go»): если tinylid ошибся с языком и первый проход пуст — пробуем второй
            if not text and not same_spoken and (models_dir / other_local).is_file():
                o_ptr = self._load_pack_locked(lib, other_local, models_dir, threads)
                alt = self._transcribe_locked(lib, o_ptr, other_tcode, pcm, words if other == mine else ())
                if alt:
                    return alt, other

        # Если en-ru-uk в режиме mine='ru' всё равно распознал чистую латиницу («Help!»), а чат на 'en' —
        # не гоняем это в переводчик ru→en, считаем сказанным на языке чата.
        if text and not same_spoken and chosen == mine:
            script_lang = languages.detect(text, mine)
            if script_lang == chat or (script_lang == "latin" and languages.is_latin(chat) and not languages.is_latin(mine)):
                return text, chat
        return text, chosen
