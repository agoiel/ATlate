"""Окно синхронизации ПК ↔ Android: локальный Wi-Fi по QR-коду и экспорт/импорт .atlate.json."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
                               QMessageBox, QVBoxLayout, QWidget)

from .. import sync
from ..i18n import tr
from ..sync_server import SyncServer, local_ips
from .widgets import caption, label, pill


def qr_pixmap(text: str, scale: int = 6, border: int = 2) -> QPixmap | None:
    """Сгенерировать QR-код как QPixmap через segno (без временных файлов)."""
    try:
        import segno
    except ImportError:
        return None
    qr = segno.make(text, error="M")
    mat = qr.matrix
    size = len(mat)
    total = (size + border * 2) * scale
    img = QImage(total, total, QImage.Format.Format_RGB32)
    img.fill(0xFFFFFFFF)
    for r, row in enumerate(mat):
        y0 = (r + border) * scale
        for c, bit in enumerate(row):
            if not bit:
                continue
            x0 = (c + border) * scale
            for dy in range(scale):
                for dx in range(scale):
                    img.setPixel(x0 + dx, y0 + dy, 0xFF1A1614)
    return QPixmap.fromImage(img)


class SyncDialog(QDialog):
    """Окно двусторонней синхронизации: пока оно открыто, работает временный Wi-Fi сервер."""

    synced = Signal(object)     # SyncStats

    def __init__(self, parent=None, on_changed=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Синхронизация с Android"))
        self.resize(480, 620)
        self._on_changed = on_changed
        self._ips = local_ips()
        self.server: SyncServer | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        lay.addWidget(label(tr("Синхронизация по Wi-Fi"), "cardTitle"))
        lay.addWidget(caption(tr("Откройте на телефоне «Синхронизация с ПК» → «Сканировать QR-код». "
                                 "ПК и телефон должны быть в одной сети Wi-Fi. Глоссарии, словарик и тайтлы "
                                 "объединятся на обоих устройствах без удаления.")))

        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setMinimumHeight(210)
        lay.addWidget(self.qr_label)

        if len(self._ips) > 1:
            ip_row = QWidget()
            il = QHBoxLayout(ip_row)
            il.setContentsMargins(0, 0, 0, 0)
            il.setSpacing(8)
            il.addWidget(caption(tr("Сетевой адрес:")))
            self.ip_combo = QComboBox()
            for ip in self._ips:
                self.ip_combo.addItem(ip)
            self.ip_combo.currentTextChanged.connect(self._refresh_qr)
            il.addWidget(self.ip_combo, 1)
            lay.addWidget(ip_row)
        else:
            self.ip_combo = None

        self.manual_label = QLabel("")
        self.manual_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.manual_label.setWordWrap(True)
        lay.addWidget(self.manual_label)

        self.status_label = caption(tr("Ожидание подключения телефона…"))
        lay.addWidget(self.status_label)

        lay.addWidget(label(tr("Или через файл (.atlate.json)"), "cardTitle"))
        lay.addWidget(caption(tr("Если нет общей сети Wi-Fi, сохраните файл и перешлите его на телефон "
                                 "(например, через Telegram или USB). При импорте данные объединяются.")))

        btn_row = QWidget()
        bl = QHBoxLayout(btn_row)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(8)
        exp_btn = pill(tr("Экспорт в файл"), "tonal", "download")
        exp_btn.clicked.connect(self._export_file)
        imp_btn = pill(tr("Импорт из файла"), "tonal", "folder")
        imp_btn.clicked.connect(self._import_file)
        bl.addWidget(exp_btn)
        bl.addWidget(imp_btn)
        bl.addStretch(1)
        close_btn = pill(tr("Готово"), "primary")
        close_btn.clicked.connect(self.accept)
        bl.addWidget(close_btn)
        lay.addWidget(btn_row)

        self.synced.connect(self._on_remote_synced)
        self._start_server()

    def _start_server(self) -> None:
        try:
            self.server = SyncServer(on_synced=lambda stats: self.synced.emit(stats))
            self.server.start()
            self._refresh_qr()
        except OSError as e:
            self.status_label.setText(tr("Не удалось запустить локальный сервер: {0}", e))

    def _current_ip(self) -> str:
        if self.ip_combo is not None:
            return self.ip_combo.currentText()
        return self._ips[0]

    def _refresh_qr(self) -> None:
        if self.server is None:
            return
        ip = self._current_ip()
        uri = self.server.uri(ip)
        pm = qr_pixmap(uri, scale=6)
        if pm is not None:
            self.qr_label.setPixmap(pm)
        else:
            self.qr_label.setText(tr("QR-код недоступен — введите адрес и код вручную"))
        self.manual_label.setText(
            tr("Вручную на телефоне: {0}:{1} · код {2}", ip, self.server.port, self.server.pin)
        )

    def _format_stats(self, stats: sync.SyncStats) -> str:
        if stats.total_added == 0:
            return tr("Синхронизировано: новых записей с телефона не было, данные ПК отправлены.")
        return tr("Синхронизировано: +{0} глоссариев, +{1} терминов, +{2} слов, +{3} тайтлов",
                  stats.glossaries_added, stats.glossary_entries_added,
                  stats.vocab_added, stats.titles_added)

    def _on_remote_synced(self, stats: sync.SyncStats) -> None:
        self.status_label.setText(self._format_stats(stats))
        if self._on_changed is not None:
            self._on_changed()

    def _export_file(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, tr("Сохранить файл синхронизации"), "atlate-sync.atlate.json",
            "ATlate Sync (*.atlate.json *.json)",
        )
        if not path:
            return
        try:
            bundle = sync.export_file(Path(path))
            self.status_label.setText(
                tr("Сохранено: {0} глоссариев, {1} слов, {2} тайтлов",
                   len(bundle["glossaries"]), len(bundle["vocabulary"]), len(bundle["titles"]))
            )
        except OSError as e:
            QMessageBox.warning(self, tr("Ошибка"), str(e))

    def _import_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Открыть файл синхронизации"), "",
            "ATlate Sync (*.atlate.json *.json)",
        )
        if not path:
            return
        try:
            stats = sync.import_file(Path(path))
            self.status_label.setText(self._format_stats(stats))
            if self._on_changed is not None:
                self._on_changed()
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, tr("Ошибка"), tr("Не удалось загрузить файл синхронизации: {0}", e))

    def _stop_server(self) -> None:
        if self.server is not None:
            self.server.stop()
            self.server = None

    def closeEvent(self, e):  # noqa: N802
        self._stop_server()
        super().closeEvent(e)

    def done(self, r: int) -> None:
        self._stop_server()
        super().done(r)
