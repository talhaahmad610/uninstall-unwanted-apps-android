"""Qt threads that keep long ADB calls off the GUI event loop."""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QThread, Signal


class TaskWorker(QThread):
    """Runs one callable and reports each progress line.

    The callable receives a `say(str)` callback. Any exception is delivered as
    `failed` instead of killing the thread, so the UI can recover.
    """

    message = Signal(str)
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, task: Callable[[Callable[[str], None]], Any], parent=None) -> None:
        super().__init__(parent)
        self._task = task

    def run(self) -> None:  # pragma: no cover - requires a Qt event loop
        try:
            result = self._task(self.message.emit)
            self.succeeded.emit(result)
        except Exception as exc:  # noqa: BLE001 - surface every failure in the UI
            self.failed.emit(f"{type(exc).__name__}: {exc}")
