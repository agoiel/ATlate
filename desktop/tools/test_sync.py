"""Проверка синхронизации ПК ↔ Android: слияние, .atlate.json, локальный HTTP-сервер и QR-код.

    python tools/test_sync.py out/

Код возврата 1 при ошибках.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("ATLATE_NO_UPDATE_CHECK", "1")
os.environ.setdefault("ATLATE_UI_LANG", "ru")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

out = Path(sys.argv[1] if len(sys.argv) > 1 else "out")
out.mkdir(parents=True, exist_ok=True)

from app import sync, titles, vocab  # noqa: E402
from app.glossary import Glossary, GlossaryEntry  # noqa: E402
from app.sync_server import SyncServer  # noqa: E402

rows: list[tuple[bool, str]] = []


def check(name: str, ok: bool, details: str = "") -> None:
    rows.append((bool(ok), name))
    print(f"{'OK  ' if ok else 'FAIL'} {name:66} {details}", flush=True)


def test_merge_rules() -> None:
    local = {
        "format": sync.FORMAT,
        "version": sync.VERSION,
        "exported_at": 1700000100,
        "device": "desktop",
        "glossaries": {
            "solo.json": {
                "name": "Solo", "source_lang": "ko", "target_lang": "ru", "auto": True,
                "entries": [
                    {"source": "강진우", "target": "Кан Чину", "note": "", "auto": True},
                    {"source": "헌터", "target": "охотник", "note": "класс"},
                ],
            },
        },
        "vocabulary": [
            {"word": "hunter", "translation": "охотник", "note": "", "lang": "en", "tgt": "ru",
             "context": "I am a hunter.", "context_tr": "Я охотник.", "title": "Solo", "added": 1000},
        ],
        "titles": [
            {"id": "t1", "name": "Solo", "glossary": "solo.json", "updated": 1_700_000_100,
             "history": [["안녕", "Привет"]], "cache": {"k1": "v1"}},
        ],
    }
    remote = {
        "format": sync.FORMAT,
        "version": sync.VERSION,
        "exported_at": 1700000200,
        "device": "android",
        "glossaries": {
            "solo.json": {
                "name": "Solo", "source_lang": "ko", "target_lang": "ru", "auto": True,
                "entries": [
                    {"source": "강진우", "target": "Кан Джину", "note": "ГГ, м"},
                    {"source": "던전", "target": "подземелье", "note": ""},
                ],
            },
            "universal_ko.json": {"name": "Universal", "entries": [{"source": "x", "target": "y"}]},
            "../evil.json": {"name": "Evil", "entries": [{"source": "x", "target": "y"}]},
            "new_manga.json": {"name": "New Manga", "source_lang": "ja", "target_lang": "ru",
                               "entries": [{"source": "魔王", "target": "Владыка демонов", "note": ""}]},
        },
        "vocabulary": [
            {"word": "Hunter", "translation": "охотник", "note": "[ˈhʌntə]", "lang": "en", "tgt": "ru",
             "context": "", "context_tr": "", "title": "", "added": 2000},
            {"word": "gate", "translation": "врата", "note": "", "lang": "en", "tgt": "ru",
             "context": "", "context_tr": "", "title": "Solo", "added": 1500},
        ],
        "titles": [
            {"id": "t_android", "name": "solo", "glossary": "solo.json", "updated": 1_700_000_200_000,
             "history": [["안녕", "Привет"], ["가자", "Пошли"]], "cache": {"k2": "v2"}},
        ],
    }

    merged, stats = sync.merge_bundles(local, remote)
    solo_entries = {e["source"]: e for e in merged["glossaries"]["solo.json"]["entries"]}
    check("merge: ручная запись глоссария побеждает auto и добавляет новые термины",
          solo_entries["강진우"]["target"] == "Кан Джину"
          and not solo_entries["강진우"].get("auto")
          and solo_entries["강진우"]["note"] == "ГГ, м"
          and "던전" in solo_entries
          and "new_manga.json" in merged["glossaries"],
          str(solo_entries))
    check("merge: встроенные и path-traversal глоссарии отброшены",
          "universal_ko.json" not in merged["glossaries"] and "evil.json" not in merged["glossaries"])

    vmap = {e["word"].lower(): e for e in merged["vocabulary"]}
    check("merge: словарик объединяет поля и не теряет контекст/заметку",
          len(merged["vocabulary"]) == 2
          and vmap["hunter"]["note"] == "[ˈhʌntə]"
          and vmap["hunter"]["context"] == "I am a hunter."
          and "gate" in vmap,
          str(vmap))

    t0 = merged["titles"][0]
    check("merge: тайтл сопоставлен по имени, история без дублей, ms→s нормализовано",
          len(merged["titles"]) == 1 and len(t0["history"]) == 2
          and t0["updated"] == 1_700_000_200 and set(t0["cache"].keys()) == {"k1", "k2"}
          and stats.glossaries_added == 1 and stats.vocab_added == 1 and stats.title_lines_added == 1,
          str((t0, stats)))


def test_file_and_wifi_server() -> None:
    tmp = Path(tempfile.mkdtemp())
    g_dir, v_path, t_dir = tmp / "glossaries", tmp / "vocabulary.json", tmp / "titles"
    g_dir.mkdir()
    t_dir.mkdir()

    # Локальные данные ПК (включая встроенный глоссарий и локальный profile тайтла)
    Glossary("Universal", "ko", [GlossaryEntry("형", "хён")], target_lang="ru").save(g_dir / "universal_ko.json")
    Glossary("MyTitle", "ko", [GlossaryEntry("길드", "гильдия")], target_lang="ru").save(g_dir / "my.json")
    vocab.save([vocab.Entry("guild", "гильдия", lang="en", tgt="ru", added=100)], v_path)
    t_local = titles.Title("abc12345", "MyTitle", "my.json", updated=100, profile={"last_region": [10, 20, 300, 400]})
    t_local.history.append(("안녕", "Привет"))
    (t_dir / "abc12345.json").write_text(json.dumps(t_local.to_dict(), ensure_ascii=False), encoding="utf-8")

    # Файловый экспорт и проверка исключения universal_ko.json
    exp_path = tmp / "export.atlate.json"
    exported = sync.export_file(exp_path, g_dir, v_path, t_dir)
    check("export_file: включает пользовательский глоссарий и исключает встроенный",
          "my.json" in exported["glossaries"] and "universal_ko.json" not in exported["glossaries"]
          and len(exported["vocabulary"]) == 1 and len(exported["titles"]) == 1)

    # Локальный Wi-Fi HTTP-сервер + QR URI
    seen_stats: list[sync.SyncStats] = []
    srv = SyncServer(g_dir, v_path, t_dir, host="127.0.0.1", port=0, on_synced=seen_stats.append, pin_delay=0.0)
    port = srv.start()
    try:
        uri = srv.uri("127.0.0.1")
        h, p, tok = sync.parse_sync_uri(uri)
        check("parse_sync_uri: разбирает atlate-sync:// URI", h == "127.0.0.1" and p == port and tok == srv.token)

        r_unauth = requests.get(f"http://127.0.0.1:{port}/ping", timeout=5)
        r_ok = requests.get(f"http://127.0.0.1:{port}/ping", headers={"Authorization": f"Bearer {tok}"}, timeout=5)
        r_pin = requests.get(f"http://127.0.0.1:{port}/ping", headers={"X-Sync-Pin": srv.pin}, timeout=5)
        check("SyncServer /ping: 401 без токена, 200 с Bearer и с PIN",
              r_unauth.status_code == 401 and r_ok.status_code == 200 and r_pin.status_code == 200)

        phone_bundle = {
            "format": sync.FORMAT, "version": sync.VERSION, "exported_at": 200, "device": "android",
            "glossaries": {"my.json": {"name": "MyTitle", "source_lang": "ko", "target_lang": "ru",
                                       "entries": [{"source": "마법", "target": "магия", "note": ""}]}},
            "vocabulary": [{"word": "magic", "translation": "магия", "note": "", "lang": "en", "tgt": "ru", "added": 200}],
            "titles": [{"id": "abc12345", "name": "MyTitle", "glossary": "my.json", "updated": 200,
                        "history": [["마법", "Магия"]], "cache": {}}],
        }
        r_sync = requests.post(f"http://127.0.0.1:{port}/sync",
                               headers={"Authorization": f"Bearer {tok}"}, json=phone_bundle, timeout=5)
        js = r_sync.json()
        # Проверяем, что локальный profile (last_region) у тайтла НЕ затёрся!
        saved_title = json.loads((t_dir / "abc12345.json").read_text(encoding="utf-8"))
        check("SyncServer POST /sync: двустороннее слияние и сохранение локального Title.profile",
              r_sync.status_code == 200 and js.get("ok") is True
              and len(js["bundle"]["vocabulary"]) == 2
              and len(seen_stats) == 1 and seen_stats[0].vocab_added == 1
              and saved_title.get("profile", {}).get("last_region") == [10, 20, 300, 400],
              str(saved_title.get("profile")))
    finally:
        srv.stop()

    # Проверка генерации QR через segno (если установлен)
    try:
        import segno
        qr = segno.make(f"atlate-sync://192.168.1.5:54321?t=abc123", error="M")
        check("segno: строит матрицу QR-кода", len(qr.matrix) >= 21)
    except ImportError:
        check("segno: установлен в окружении", False, "segno not installed")


def test_pin_rate_limit() -> None:
    tmp = Path(tempfile.mkdtemp())
    srv = SyncServer(tmp / "g", tmp / "v.json", tmp / "t", host="127.0.0.1", port=0, pin_delay=0.0)
    port = srv.start()
    try:
        wrong_pin = "000000" if srv.pin != "000000" else "999999"
        codes = [
            requests.get(f"http://127.0.0.1:{port}/ping", headers={"X-Sync-Pin": wrong_pin}, timeout=5).status_code
            for _ in range(5)
        ]
        r_locked = requests.get(f"http://127.0.0.1:{port}/ping", headers={"X-Sync-Pin": srv.pin}, timeout=5)
        r_qr = requests.get(f"http://127.0.0.1:{port}/ping", headers={"Authorization": f"Bearer {srv.token}"}, timeout=5)
        check("SyncServer: после 5 неверных PIN возвращает 429, но QR-токен работает",
              codes == [401] * 5 and r_locked.status_code == 429 and r_qr.status_code == 200,
              f"codes={codes}, locked={r_locked.status_code}, qr={r_qr.status_code}")
    finally:
        srv.stop()


def test_windows_safe_names_and_archive_extract() -> None:
    import zipfile
    from app.studio.project import extract_archive

    check("_safe_glossary_file: санитизирует запрещённые символы и резервные имена Windows",
          sync._safe_glossary_file("a:b?c*.json") == "a_b_c_.json"
          and sync._safe_glossary_file("CON.json") == "_CON.json"
          and sync._safe_glossary_file("nul") == "_nul.json",
          f"got={(sync._safe_glossary_file('a:b?c*.json'), sync._safe_glossary_file('CON.json'), sync._safe_glossary_file('nul'))}")

    tmp = Path(tempfile.mkdtemp())
    cbz = tmp / "chapter.cbz"
    with zipfile.ZipFile(cbz, "w") as z:
        z.writestr("ch1/001.png", b"img1")
        z.writestr("ch2/001.png", b"img2")
        z.writestr("ch1_001.png", b"img3")
    extracted = extract_archive(cbz)
    files = sorted(p.name for p in extracted.iterdir())
    contents = sorted(p.read_bytes() for p in extracted.iterdir())
    check("extract_archive: не перезаписывает одноимённые файлы из разных подпапок архива",
          len(files) == 3 and contents == [b"img1", b"img2", b"img3"],
          f"files={files}")


def main() -> int:
    test_merge_rules()
    test_file_and_wifi_server()
    test_pin_rate_limit()
    test_windows_safe_names_and_archive_extract()
    failed = [r for r in rows if not r[0]]
    print(f"failed: {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
