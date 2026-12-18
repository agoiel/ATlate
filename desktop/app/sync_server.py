"""Временный локальный Wi-Fi HTTP-сервер для синхронизации ПК ↔ Android.

Запускается только пока открыто окно «Синхронизация». Доступ защищён одноразовым
случайным токеном (передаётся в QR-коде) или 6-значным PIN-кодом (для ручного ввода).
"""

from __future__ import annotations

import hmac
import json
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

from . import sync

MAX_BODY_BYTES = 15 * 1024 * 1024   # 15 МБ — достаточно для сотен глоссариев и тысяч слов
MAX_PIN_ATTEMPTS = 5                # после 5 неверных PIN ручной ввод блокируется до перезапуска окна
PIN_FAIL_DELAY = 1.0                # пауза после неверного PIN, секунды


def local_ips() -> list[str]:
    """Список локальных IPv4-адресов ПК (основной LAN-адрес — первым)."""
    found: list[str] = []

    def add(ip: str) -> None:
        if ip and not ip.startswith("127.") and ip != "0.0.0.0" and ip not in found:
            found.append(ip)

    # Основной маршрут без реальной отправки пакетов
    for target in (("10.255.255.255", 1), ("192.168.1.1", 80), ("8.8.8.8", 80)):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(target)
            add(s.getsockname()[0])
            break
        except OSError:
            continue
        finally:
            s.close()

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(info[4][0])
    except OSError:
        pass
    return found or ["127.0.0.1"]


class SyncServer:
    """Локальный HTTP-сервер синхронизации (GET /ping, POST /sync)."""

    def __init__(self, glossary_dir: Path | None = None, vocab_path: Path | None = None,
                 titles_dir: Path | None = None, host: str = "0.0.0.0", port: int = 0,
                 on_synced: Callable[[sync.SyncStats], None] | None = None,
                 pin_delay: float = PIN_FAIL_DELAY):
        self.glossary_dir = glossary_dir
        self.vocab_path = vocab_path
        self.titles_dir = titles_dir
        self.token = secrets.token_urlsafe(18)
        self.pin = f"{secrets.randbelow(1_000_000):06d}"
        self.on_synced = on_synced
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._bind_host = host
        self._bind_port = port
        self.port: int = 0
        self._auth_lock = threading.Lock()
        self._pin_failures = 0
        self._pin_delay = max(0.0, float(pin_delay))

    def _check_auth(self, headers) -> tuple[bool, int]:
        """Проверить токен (QR) или 6-значный PIN с защитой от перебора (HTTP 429 после 5 ошибок)."""
        auth = (headers.get("Authorization") or "").strip()
        if auth.startswith("Bearer "):
            if hmac.compare_digest(auth[7:].strip(), self.token):
                return True, 200
        pin = (headers.get("X-Sync-Pin") or "").strip()
        if pin:
            with self._auth_lock:
                if self._pin_failures >= MAX_PIN_ATTEMPTS:
                    return False, 429
                if hmac.compare_digest(pin, self.pin):
                    self._pin_failures = 0
                    return True, 200
                self._pin_failures += 1
            if self._pin_delay > 0:
                time.sleep(self._pin_delay)
            return False, 401
        return False, 401

    def _authorized(self, headers) -> bool:
        ok, _ = self._check_auth(headers)
        return ok

    def start(self) -> int:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def _send_json(self, code: int, payload: dict) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):  # noqa: N802
                if self.path != "/ping":
                    self._send_json(404, {"error": "not found"})
                    return
                ok, code = parent._check_auth(self.headers)
                if not ok:
                    self._send_json(code, {"error": "too many pin attempts" if code == 429 else "unauthorized"})
                    return
                self._send_json(200, {"ok": True, "app": "ATlate", "version": sync.VERSION})

            def do_POST(self):  # noqa: N802
                if self.path != "/sync":
                    self._send_json(404, {"error": "not found"})
                    return
                ok, code = parent._check_auth(self.headers)
                if not ok:
                    self._send_json(code, {"error": "too many pin attempts" if code == 429 else "unauthorized"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(400, {"error": "invalid content-length"})
                    return
                if length <= 0 or length > MAX_BODY_BYTES:
                    self._send_json(413, {"error": "payload too large or empty"})
                    return
                raw = self.rfile.read(length)
                try:
                    incoming = json.loads(raw.decode("utf-8"))
                    merged, stats = sync.apply_bundle(
                        incoming, parent.glossary_dir, parent.vocab_path, parent.titles_dir,
                    )
                except (ValueError, UnicodeDecodeError) as e:
                    self._send_json(400, {"error": str(e)})
                    return
                except OSError as e:
                    self._send_json(500, {"error": str(e)})
                    return
                self._send_json(200, {"ok": True, "bundle": merged, "stats": stats.to_dict()})
                if parent.on_synced is not None:
                    try:
                        parent.on_synced(stats)
                    except Exception:  # noqa: BLE001
                        pass

        self._httpd = ThreadingHTTPServer((self._bind_host, self._bind_port), Handler)
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="atlate-sync-http", daemon=True)
        self._thread.start()
        return self.port

    def uri(self, ip: str | None = None) -> str:
        host = ip or local_ips()[0]
        return sync.make_sync_uri(host, self.port, self.token)

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except OSError:
                pass
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
