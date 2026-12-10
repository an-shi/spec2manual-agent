from __future__ import annotations

import threading
import time

from spec2manual.workflow.control import RunControl


def test_pause_blocks_until_resume() -> None:
    control = RunControl()
    control.pause()
    done = threading.Event()

    def worker() -> None:
        control.wait_if_paused()
        done.set()

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    time.sleep(0.2)
    assert not done.is_set()
    control.resume()
    thread.join(timeout=2)
    assert done.is_set()
    assert control.paused is False
