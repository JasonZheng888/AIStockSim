"""A single cancellable Qt job, with all public callbacks on the GUI thread.

Cancellation is cooperative: an in-flight transport call finishes or times out.
Call ``shutdown`` and await ``finished`` before destroying the parent/application.
Never terminate a QThread while requests or a report computation is running.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import threading
from typing import Any, Callable

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal, Slot


class TaskCancelled(Exception):
    pass


@dataclass(frozen=True)
class TaskFailure:
    message: str
    details: dict[str, Any] = field(default_factory=dict)


class TaskContext:
    def __init__(self, cancelled: threading.Event, progress: Callable[[str], None]):
        self._cancelled = cancelled
        self._progress = progress

    def check_cancelled(self) -> None:
        if self._cancelled.is_set():
            raise TaskCancelled()

    def progress(self, message: str) -> None:
        self.check_cancelled()
        self._progress(str(message))


class _TaskThread(QThread):
    progressed = Signal(str)
    succeeded = Signal(object)
    failed = Signal(object)

    def __init__(self, operation, cancel_event):
        # No QObject parent: the runner retains this until finished, independently
        # of widgets, and never destroys a running thread on a Cancel click.
        super().__init__()
        self._operation = operation
        self._cancel_event = cancel_event

    def run(self):
        context = TaskContext(self._cancel_event, self.progressed.emit)
        try:
            context.check_cancelled()
            result = self._operation(context)
            context.check_cancelled()
            self.succeeded.emit(result)
        except TaskCancelled:
            pass
        except Exception as exc:
            if not self._cancel_event.is_set():
                self.failed.emit(TaskFailure(str(exc), getattr(exc, "details", {})))
        finally:
            # Drop the input snapshot (including any in-memory credentials) as
            # soon as transport/computation ends, not on a later user action.
            self._operation = None


class TaskRunner(QObject):
    """One job at a time, including the pending GUI delivery/cleanup interval."""
    progress = Signal(str)
    result = Signal(object)
    failed = Signal(object)
    cancelled = Signal()
    finished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread = None
        self._cancel_event = None
        self._closing = False

    @property
    def is_running(self) -> bool:
        return self._thread is not None

    def start(self, operation: Callable[[TaskContext], Any]) -> bool:
        if self._closing or self.is_running:
            return False
        self._cancel_event = threading.Event()
        thread = _TaskThread(operation, self._cancel_event)
        self._thread = thread
        thread.progressed.connect(self._on_progress, Qt.ConnectionType.QueuedConnection)
        thread.succeeded.connect(self._on_result, Qt.ConnectionType.QueuedConnection)
        thread.failed.connect(self._on_failure, Qt.ConnectionType.QueuedConnection)
        thread.finished.connect(self._on_finished, Qt.ConnectionType.QueuedConnection)
        thread.start()
        return True

    def cancel(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
        if self._thread is not None:
            self._thread.requestInterruption()

    def shutdown(self) -> bool:
        self._closing = True
        self.cancel()
        return not self.is_running

    def _can_deliver(self) -> bool:
        return (not self._closing and self._cancel_event is not None
                and not self._cancel_event.is_set())

    @Slot(str)
    def _on_progress(self, message):
        if self._can_deliver():
            self.progress.emit(message)

    @Slot(object)
    def _on_result(self, result):
        if self._can_deliver():
            self.result.emit(result)

    @Slot(object)
    def _on_failure(self, failure):
        if self._can_deliver():
            self.failed.emit(failure)

    @Slot()
    def _on_finished(self):
        thread = self._thread
        if thread is not None and not thread.wait(0):
            # Qt may announce finished before thread-local cleanup completes.
            # Poll without blocking the GUI; shutdown stays False until joined.
            QTimer.singleShot(10, self._on_finished)
            return
        was_cancelled = self._cancel_event is not None and self._cancel_event.is_set()
        self._thread = None
        self._cancel_event = None
        if thread is not None:
            thread.deleteLater()
        if was_cancelled and not self._closing:
            self.cancelled.emit()
        self.finished.emit()
