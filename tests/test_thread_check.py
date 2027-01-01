"""The check in ``conftest.py`` for threads a test leaves behind."""

from __future__ import annotations

import _thread
import threading


def test_a_dummy_thread_is_no_leak() -> None:
    """Python keeps one for a thread it did not start; joining it raises.

    The check itself runs after this test and would fail it.
    """
    done = threading.Event()
    names: list[str] = []

    def work() -> None:
        names.append(threading.current_thread().name)
        done.set()

    _thread.start_new_thread(work, ())
    assert done.wait(5) and names[0].startswith("Dummy-")
