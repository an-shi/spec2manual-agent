"""Cooperative pause/resume control for a running workflow."""

from __future__ import annotations

import threading
import time


class RunControl:
    """A small event-based control object checked at workflow checkpoints."""

    def __init__(self) -> None:
        self._paused = threading.Event()

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    def pause(self) -> None:
        self._paused.set()

    def resume(self) -> None:
        self._paused.clear()

    def wait_if_paused(self) -> None:
        while self._paused.is_set():
            time.sleep(0.15)


__all__ = ["RunControl"]
