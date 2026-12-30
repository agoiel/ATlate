"""Настройки программы. Хранятся в config.json рядом с программой (или в папке пользователя)."""

from __future__ import annotations

import base64
import copy
import json
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path

# Где лежит сама программа (в собранном exe — папка с ATlate.exe): встроенные глоссарии и шрифты
if getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parent.parent


def _writable(folder: Path) -> bool:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".atlate-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def data_root(root: Path, writable=_writable) -> Path:
    """Где хранить настройки, глоссарии, тайтлы и журналы.

    Рядом с программой, если туда можно писать — как раньше, программа остаётся «переносной».
    Если нельзя (например, её положили в Program Files), — в папке пользователя
    (%APPDATA%\\ATlate); при первом таком запуске туда переносится то, что уже лежит рядом
    с программой. Раньше в этом случае настройки не сохранялись, а программа падала.
    """
    if writable(root):
        return root
    base = Path(os.environ.get("APPDATA") or (Path.home() / ".config"))
    data = base / "ATlate"
    data.mkdir(parents=True, exist_ok=True)
    if (root / "config.json").exists() and not (data / "config.json").exists():
        shutil.copy2(root / "config.json", data / "config.json")
    for folder in ("glossaries", "titles"):
        src = root / folder
        if src.is_dir():
            (data / folder).mkdir(exist_ok=True)
            for f in src.iterdir():
                # своих файлов пользователя не трогаем — копируем только недостающие
                if f.is_file() and not (data / folder / f.name).exists():
                    shutil.copy2(f, data / folder / f.name)
    return data


DATA_ROOT = data_root(ROOT)
CONFIG_PATH = DATA_ROOT / "config.json"
GLOSSARY_DIR = DATA_ROOT / "glossaries"

# Модель Gemini по умолчанию. «-latest» — постоянное имя, которое Google сам переводит на новую
# Flash-Lite, поэтому отключение старой модели не ломает перевод.
GEMINI_MODEL = "gemini-flash-lite-latest"
# Модель, которая стояла по умолчанию в прошлых версиях и уже отключена Google: при загрузке
# настроек она заменяется на GEMINI_MODEL (иначе каждый запрос получал ошибку 404).
# Модель, выбранную вручную, не трогаем — при ошибке 404 программа подскажет сменить её.
RETIRED_GEMINI = {"gemini-2.5-flash-lite"}

DEFAULTS: dict = {
    "source_lang": "ko",
    "auto_lang": False,               # экранный переводчик сам определяет язык оригинала (source_lang — последний найденный)
    "target_lang": "ru",

    # --- Распознавание ---
    "ocr_engine": "windows",          # windows | easyocr
    "ocr_mode": "thorough",           # fast | thorough | max — сколько проходов распознавания
    "ocr_upscale": 1.5,               # увеличение картинки перед OCR (мелкий текст читается лучше)
    "ocr_min_conf": 0.3,              # строки с меньшей уверенностью отбрасываются (только EasyOCR)
    "easyocr_gpu": False,
    "fix_caps_ocr": False,            # исправлять артефакты КАПС-шрифтов в латинице (THIg lg → THIS IS)

    # --- Сборка облаков ---
    "bubble_gap": 1.1,                # макс. зазор между строками одного облака (в высотах строки)
    "bubble_row_gap": 1.5,            # макс. зазор между словами в одной строке (в высотах строки)
    "bubble_border_check": True,      # не склеивать строки, если между ними контур облака
    "skip_free_text": False,          # пропускать текст поверх рисунка (звуки и т.п.)
    "skip_cut_bubbles": True,         # пропускать текст, обрезанный краем области
    "keep_tilt": True,                # перевод под тем же углом, что и наклонённый оригинал

    # --- Перевод ---
    "translator": "google_free",      # google_free | yandex | duckduckgo | lingva | deepl | microsoft |
                                      # papago | gemini | claude | openai
    "context_size": 12,               # сколько прошлых реплик передавать как контекст
    "request_interval": 1.0,          # мин. пауза между запросами к переводчику, секунды
    "free_fallback": True,            # бесплатный переводчик не ответил — пробовать другие бесплатные
    "glossary": "",                   # имя файла глоссария в папке glossaries (пусто — без глоссария)
    "active_title": "",               # активный тайтл (его контекст хранится в папке titles)
    "content_mode": "manhwa",         # manhwa — облака манхвы | screen — обычный текст на экране
    "full_width_select": False,       # выделять область по всей ширине экрана
    "theme": "system",                # system | light | dark
    "ui_lang": "system",              # язык интерфейса: system — как в системе | ru | en
    "update_check": True,             # раз в день узнавать на GitHub, не вышла ли новая версия
    "update_checked_at": 0,           # когда проверяли в последний раз (время Unix)
    "update_skip": "",                # версия, о которой попросили не напоминать («Позже»)
    "update_found": None,             # последняя найденная версия [номер, ссылка]
    "translate_mode": "shot",         # shot — перевод по кнопке | live — сам, когда страница остановилась
    "always_on_top": False,           # главное окно поверх всех окон
    "window_size": None,              # размер главного окна (запоминается)
    "dev_mode": False,                # режим разработчика: время этапов, проходы, журнал
    "parallel_ocr": True,             # проходы распознавания идут одновременно
    "vision_mode": "off",             # off | context (Set-of-Mark) | full (ИИ вместо OCR)
    "vision_max_side": 1280,          # макс. размер стороны JPEG для Vision (экономия токенов)
    "vision_in_live": False,          # использовать Vision в режиме Live (по умолчанию выкл ради экономии токенов)
    "studio_load": "normal",          # нагрузка на ПК при переводе главы в Студии: low | normal | high
    "debug_boxes": True,              # в режиме разработчика — рамки распознанных строк
    "translators": {
        "yandex": {"api_key": "", "folder_id": ""},
        "lingva": {"base_url": "https://lingva.ml"},
        "papago": {"client_id": "", "client_secret": ""},
        "claude": {"api_key": "", "model": "claude-haiku-5-5"},
        "deepl": {"api_key": ""},
        "microsoft": {"api_key": "", "region": "global"},
        "gemini": {"api_key": "", "model": GEMINI_MODEL},
        "openai": {
            # Подходит для OpenAI, OpenRouter, DeepSeek и локальных моделей (Ollama, LM Studio)
            "base_url": "http://localhost:11434/v1",
            "api_key": "",
            "model": "qwen2.5:7b",
        },
    },

    # --- Отображение ---
    "display_mode": "overlay",        # overlay — поверх облаков | list — окно со списком
    "overlay_font": "Segoe UI",
    "overlay_max_font_size": 20,
    "overlay_opacity": 0.95,
    "auto_interval_ms": 700,          # как часто проверять область в режиме «Авто»
    "word_hover": True,               # «Слова на экране»: мышь на слове → «Копировать» и «В словарик»

    # --- Компактный режим: маленькая панель поверх экрана вместо большого окна ---
    "mini_mode": False,               # программа запускается сразу в компактном режиме
    "mini_pos": None,                 # где стоит панель (запоминается)
    "mini_collapse_delay": 5,         # через сколько секунд после ухода мыши панель сворачивается

    # --- Голос в чат: фраза в микрофон → перевод в буфер обмена (см. app/voice.py) ---
    "voice_enabled": False,
    "voice_my_lang": "",              # на каком языке говорю (пусто — язык интерфейса)
    "voice_chat_lang": "en",          # на какой язык переводить для чата игры
    "voice_model": "tinyasr",         # tinyasr (Telegram) | base (Whisper) | small (Whisper)
    "voice_mic": "",                  # микрофон по имени (пусто — как в системе)
    "voice_sounds": True,             # звуковые сигналы «слушаю» и «готово»
    "voice_glossary": "game_ru_en.json",   # словарь для чата: файл в папке glossaries (пусто — без словаря)
    "ui_page": "screen",              # какая вкладка открыта: screen — экранный переводчик | voice — голос в чат

    # --- Горячие клавиши (формат pynput) ---
    "hotkeys": {
        "select": "<alt>+q",
        "translate": "<alt>+w",
        "toggle": "<alt>+e",
        "auto": "<alt>+r",
        "mini": "",                   # компактный режим вкл/выкл (по умолчанию без клавиши)
        "copy": "<alt>+c",            # скопировать перевод страницы, которая сейчас показана
        "voice": "<alt>+v",           # «Голос в чат» (работает, только когда функция включена)
    },

    # Последняя выделенная область (заполняется автоматически)
    "last_region": None,
}


def _migrate(cfg: dict) -> None:
    """Поправить устаревшие настройки из прошлых версий."""
    gemini = cfg.get("translators", {}).get("gemini")
    if isinstance(gemini, dict) and str(gemini.get("model", "")).strip() in RETIRED_GEMINI:
        gemini["model"] = GEMINI_MODEL


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


_SECRET_FIELDS = ("api_key", "client_secret")
_DPAPI_PREFIX = "dpapi:"


def _dpapi_encrypt(plain: str) -> str:
    """Зашифровать API-ключ через Windows DPAPI (привязано к текущему пользователю Windows)."""
    if not plain or plain.startswith(_DPAPI_PREFIX) or sys.platform != "win32":
        return plain
    try:
        import ctypes
        from ctypes import wintypes

        class _DataBlob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob),
        ]
        crypt32.CryptProtectData.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        raw = plain.encode("utf-8")
        buf = ctypes.create_string_buffer(raw, len(raw))
        in_blob = _DataBlob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = _DataBlob()
        # CRYPTPROTECT_UI_FORBIDDEN = 0x1
        if not crypt32.CryptProtectData(ctypes.byref(in_blob), "ATlate", None, None, None, 0x1, ctypes.byref(out_blob)):
            return plain
        try:
            cipher = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)
        return _DPAPI_PREFIX + base64.b64encode(cipher).decode("ascii")
    except Exception:  # noqa: BLE001
        return plain


def _dpapi_decrypt(stored: str) -> str | None:
    """Расшифровать API-ключ из формата dpapi:<base64>.

    Возвращает None при сбое расшифровки (например, конфиг перенесли на другой ПК/пользователя),
    чтобы Config.save() не затёр исходный шифротекст пустой строкой.
    """
    if not isinstance(stored, str):
        return ""
    if not stored.startswith(_DPAPI_PREFIX):
        return stored
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _DataBlob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_DataBlob), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DataBlob),
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob),
        ]
        crypt32.CryptUnprotectData.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        raw = base64.b64decode(stored[len(_DPAPI_PREFIX):])
        buf = ctypes.create_string_buffer(raw, len(raw))
        in_blob = _DataBlob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = _DataBlob()
        if not crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0x1, ctypes.byref(out_blob)):
            return None
        try:
            plain = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)
        return plain.decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return None


def _decrypt_secrets(cfg: dict, undecrypted: dict[tuple[str, str], str]) -> bool:
    """Расшифровать ключи в памяти; возвращает True, если на диске были старые открытые ключи.

    Если ключ не удалось расшифровать, в память кладётся пустая строка, а исходный шифротекст
    сохраняется в undecrypted, чтобы не потерять его при последующих Config.save().
    """
    had_plain = False
    undecrypted.clear()
    tors = cfg.get("translators")
    if not isinstance(tors, dict):
        return False
    for tor_name, entry in tors.items():
        if not isinstance(entry, dict):
            continue
        for key in _SECRET_FIELDS:
            val = entry.get(key)
            if not isinstance(val, str) or not val:
                continue
            if val.startswith(_DPAPI_PREFIX):
                plain = _dpapi_decrypt(val)
                if plain is None:
                    undecrypted[(tor_name, key)] = val
                    entry[key] = ""
                else:
                    entry[key] = plain
            else:
                had_plain = True
    return had_plain


def _encrypt_secrets_copy(cfg: dict, undecrypted: dict[tuple[str, str], str]) -> dict:
    """Вернуть копию настроек с зашифрованными API-ключами для записи на диск."""
    out = copy.deepcopy(cfg)
    tors = out.get("translators")
    if isinstance(tors, dict):
        for tor_name, entry in tors.items():
            if not isinstance(entry, dict):
                continue
            for key in _SECRET_FIELDS:
                val = entry.get(key)
                if isinstance(val, str) and val:
                    entry[key] = _dpapi_encrypt(val)
                    undecrypted.pop((tor_name, key), None)
                elif (tor_name, key) in undecrypted:
                    # Пользователь не вводил новый ключ — сохраняем исходный шифротекст на диск
                    entry[key] = undecrypted[(tor_name, key)]
    return out


class Config(dict):
    """Словарь настроек с загрузкой/сохранением."""

    def __init__(self, path: Path = CONFIG_PATH):
        super().__init__()
        self.path = path
        self._save_lock = threading.Lock()
        self._undecrypted: dict[tuple[str, str], str] = {}
        self.save_error = ""
        self.on_save_error = None
        self.load()

    def load(self) -> None:
        data = {}
        existed = self.path.exists()
        if existed:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = {}
        self.clear()
        self.update(_merge(DEFAULTS, data))
        _migrate(self)
        had_plain = _decrypt_secrets(self, self._undecrypted)
        if existed and had_plain and sys.platform == "win32":
            self.save()

    save_error = ""            # почему не удалось сохранить в последний раз (пусто — сохранилось)
    on_save_error = None       # кому сообщить, что сохранить не удалось (окно показывает это в строке состояния)

    def save(self) -> None:
        """Сохранить через временный файл: если программу закроют посреди записи, настройки
        и ключи не пропадут. Ошибка записи не роняет программу — она запоминается в save_error."""
        tmp_path: Path | None = None
        try:
            with self._save_lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                payload = json.dumps(_encrypt_secrets_copy(dict(self), self._undecrypted), ensure_ascii=False, indent=2)
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.path.parent,
                    prefix=self.path.stem + ".", suffix=".tmp", delete=False,
                ) as f:
                    f.write(payload)
                    tmp_path = Path(f.name)
                tmp_path.replace(self.path)
                tmp_path = None
                self.save_error = ""
        except OSError as e:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            self.save_error = str(e)
            if self.on_save_error is not None:
                self.on_save_error(self.save_error)

    def translator_settings(self, name: str) -> dict:
        return self["translators"].get(name, {})
