# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Takeover detection: the human grabbing mouse/keyboard stops Winfall.

During drive mode the executor reports where it last put the cursor;
if the real cursor is suddenly somewhere else (beyond a threshold), or
any key goes down that Winfall did not press, the user has taken over
and the current command/run stops. Input state is injectable so the
logic is fully testable headless; the Windows default reads
GetCursorPos/GetAsyncKeyState via ctypes.
"""
from __future__ import annotations

import sys
import threading
import time


class TakeoverDetected(RuntimeError):
    pass


def _windows_cursor() -> tuple:
    import ctypes
    from ctypes import wintypes
    point = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(point))
    return (point.x, point.y)


def _windows_any_key_down() -> bool:
    import ctypes
    get_state = ctypes.windll.user32.GetAsyncKeyState
    # Letters, digits, space, enter, arrows: enough to notice typing.
    keys = list(range(0x30, 0x5B)) + [0x20, 0x0D, 0x25, 0x26, 0x27, 0x28]
    return any(get_state(vk) & 0x8000 for vk in keys)


class TakeoverMonitor:
    """Poll-based takeover check.

    ``cursor_fn() -> (x, y)`` and ``key_down_fn() -> bool`` are the
    injectable input sources. Call :meth:`expect_cursor` whenever
    Winfall itself moves the pointer, then :meth:`check` before/after
    each command (or run :meth:`watch` in a thread with a stop event).
    """

    def __init__(self, cursor_fn=None, key_down_fn=None,
                 threshold_px: int = 40, poll_interval: float = 0.05,
                 sleep=time.sleep) -> None:
        if cursor_fn is None and sys.platform == "win32":
            cursor_fn = _windows_cursor
        if key_down_fn is None and sys.platform == "win32":
            key_down_fn = _windows_any_key_down
        self.cursor_fn = cursor_fn
        self.key_down_fn = key_down_fn
        self.threshold_px = threshold_px
        self.poll_interval = poll_interval
        self._sleep = sleep
        self._expected: tuple | None = None
        self.triggered: str | None = None

    @property
    def available(self) -> bool:
        return self.cursor_fn is not None or self.key_down_fn is not None

    def expect_cursor(self, x: float, y: float) -> None:
        self._expected = (x, y)

    def check(self) -> str | None:
        """Return a takeover reason, or None if the human is hands-off."""
        if self.triggered:
            return self.triggered
        if self.key_down_fn is not None:
            try:
                if self.key_down_fn():
                    self.triggered = "user pressed a key (takeover)"
                    return self.triggered
            except Exception:
                pass
        if self.cursor_fn is not None and self._expected is not None:
            try:
                x, y = self.cursor_fn()
            except Exception:
                return None
            dx, dy = x - self._expected[0], y - self._expected[1]
            if (dx * dx + dy * dy) ** 0.5 > self.threshold_px:
                self.triggered = (
                    f"user moved the mouse to ({x}, {y}) (takeover)")
                return self.triggered
        return None

    def check_or_raise(self) -> None:
        reason = self.check()
        if reason:
            raise TakeoverDetected(reason)

    def watch(self, stop_event: threading.Event, on_takeover) -> None:
        """Thread body: poll until takeover or stop; calls on_takeover."""
        while not stop_event.is_set():
            reason = self.check()
            if reason:
                on_takeover(reason)
                return
            self._sleep(self.poll_interval)
