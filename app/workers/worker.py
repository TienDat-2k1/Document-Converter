"""Single-flight Qt worker for conversion, OCR and export."""
from threading import Event

from PySide6.QtCore import QObject, Signal, Slot

from app.core.models import Cancelled, DocumentError
from app.engines.pdf import pdf_access


class Worker(QObject):
    progress = Signal(int, int)
    notice = Signal(int, str)
    file_progress = Signal(int, int, int)
    result = Signal(object)
    failed = Signal(str)
    cancelled = Signal()
    finished = Signal()

    def __init__(self, operation):
        super().__init__()
        self.operation = operation
        self.stop = Event()
        self.paused = Event()

    @Slot()
    def run(self):
        try:
            with pdf_access:
                self.checkpoint()
                result = self.operation(self)
            self.result.emit(result)
        except Cancelled:
            self.cancelled.emit()
        except DocumentError as error:
            self.failed.emit(str(error))
        except Exception as error:
            self.failed.emit(f"{type(error).__name__}: {error}")
        finally:
            self.finished.emit()

    def checkpoint(self):
        while self.paused.is_set():
            if self.stop.wait(.15):
                raise Cancelled
        if self.stop.is_set():
            raise Cancelled

    def update(self, current: int, total: int):
        self.progress.emit(current, total)
        self.checkpoint()
