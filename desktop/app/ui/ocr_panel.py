"""Панель управления опциональными ONNX-моделями спец-OCR для манги."""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QHBoxLayout, QProgressBar, QVBoxLayout, QWidget

from ..i18n import tr
from ..ocr import models as ocr_models
from .widgets import caption, label, pill


class _OcrDownload(QObject):
    progress = Signal(int, int)
    done = Signal(str, str)     # module_id, error (пусто — успех)

    def __init__(self, module_id: str, parent=None):
        super().__init__(parent)
        self.module_id = module_id
        self._cancel = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"ocr-dl-{module_id}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def cancel(self) -> None:
        self._cancel.set()

    def _run(self) -> None:
        err = ""
        try:
            ocr_models.download_model(
                self.module_id,
                progress=lambda d, t: self.progress.emit(d, t) if not self._cancel.is_set() else None,
                cancelled=self._cancel.is_set,
            )
        except Exception as e:  # noqa: BLE001
            err = str(e)
        if not self._cancel.is_set():
            self.done.emit(self.module_id, err)


def _module_title(mod_id: str) -> str:
    return {
        "manga_ocr": tr("Японская манга (manga-ocr)"),
        "paddle_ko": tr("Корейский (PP-OCRv5)"),
        "paddle_zh": tr("Китайский (PP-OCRv5)"),
        "paddle_latin": tr("Латиница / Английский (PP-OCRv5)"),
    }.get(mod_id, mod_id)


class OcrModelsPanel(QWidget):
    """Список скачиваемых ONNX-модулей (manga-ocr, PP-OCRv5) с прогрессом и удалением."""

    def __init__(self, parent=None, on_changed=None):
        super().__init__(parent)
        self._on_changed = on_changed
        self._dl: _OcrDownload | None = None
        self._rows: dict[str, tuple[QWidget, QWidget, QWidget]] = {}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 6, 0, 4)
        lay.setSpacing(6)

        lay.addWidget(caption(tr("Спец-OCR для манги работает на встроенном ONNX (без PyTorch). "
                                 "Скачайте нужные языки — для нескачанных сработает Windows OCR.")))

        for mod_id in ocr_models.USER_MODULES:
            row = QWidget()
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 2, 0, 2)
            rl.setSpacing(8)
            col = QVBoxLayout()
            col.setSpacing(0)
            col.addWidget(label(_module_title(mod_id)))
            st = caption("")
            col.addWidget(st)
            rl.addLayout(col, 1)
            dl_btn = pill(tr("Скачать"), "tonal", "download")
            dl_btn.clicked.connect(lambda _=False, m=mod_id: self._start_download(m))
            del_btn = pill(tr("Удалить"), "outline")
            del_btn.clicked.connect(lambda _=False, m=mod_id: self._delete(m))
            rl.addWidget(dl_btn)
            rl.addWidget(del_btn)
            lay.addWidget(row)
            self._rows[mod_id] = (st, dl_btn, del_btn)

        self._bar = QProgressBar()
        self._bar.setRange(0, 100)
        self._bar.hide()
        lay.addWidget(self._bar)

        self._dl_status = caption("")
        self._dl_status.hide()
        lay.addWidget(self._dl_status)

        self._cancel_btn = pill(tr("Отменить загрузку"), "outline")
        self._cancel_btn.clicked.connect(self._cancel_download)
        self._cancel_btn.hide()
        lay.addWidget(self._cancel_btn)

        self.refresh()

    def refresh(self) -> None:
        busy = self._dl is not None
        for mod_id, (st, dl_btn, del_btn) in self._rows.items():
            info = ocr_models.OCR_MODULES[mod_id]
            ready = ocr_models.model_ready(mod_id)
            st.setText(tr("Скачано · готово к работе") if ready else tr("Не скачано · ~{0} МБ", info.mb))
            dl_btn.setVisible(not ready)
            dl_btn.setEnabled(not busy)
            del_btn.setVisible(ready)
            del_btn.setEnabled(not busy)

    def _start_download(self, mod_id: str) -> None:
        if self._dl is not None:
            return
        self._dl = _OcrDownload(mod_id, self)
        self._dl.progress.connect(self._on_progress)
        self._dl.done.connect(self._on_done)
        self._bar.setValue(0)
        self._bar.show()
        self._dl_status.setText(tr("Скачиваю модель OCR…"))
        self._dl_status.show()
        self._cancel_btn.show()
        self.refresh()
        self._dl.start()

    def _on_progress(self, done: int, total: int) -> None:
        pct = int(min(100, done * 100 / max(1, total)))
        self._bar.setValue(pct)
        self._dl_status.setText(tr("Скачано {0:.1f} из {1:.1f} МБ ({2}%)",
                                   done / 1_000_000, total / 1_000_000, pct))

    def _on_done(self, _mod_id: str, err: str) -> None:
        self._dl = None
        self._bar.hide()
        self._cancel_btn.hide()
        if err:
            self._dl_status.setText(err)
            self._dl_status.show()
        else:
            self._dl_status.setText(tr("Модель OCR скачана и проверена (SHA-256)."))
            self._dl_status.show()
            if self._on_changed is not None:
                self._on_changed()
        self.refresh()

    def _cancel_download(self) -> None:
        if self._dl is not None:
            self._dl.cancel()
            self._dl = None
        self._bar.hide()
        self._cancel_btn.hide()
        self._dl_status.setText(tr("Загрузка модели OCR отменена."))
        self._dl_status.show()
        self.refresh()

    def _delete(self, mod_id: str) -> None:
        ocr_models.delete_model(mod_id)
        if self._on_changed is not None:
            self._on_changed()
        self.refresh()

    def shutdown(self) -> None:
        if self._dl is not None:
            self._dl.cancel()
            self._dl = None
