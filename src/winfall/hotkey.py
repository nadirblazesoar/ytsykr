# free signals: https://194-242-56-10.sslip.io/m/gh
"""Push-to-talk hotkey: hold Ctrl+Space to talk.

The talk loop is edge-driven::

    ptt = PushToTalk()
    while True:
        if not ptt.wait_for_press(stop_event=stop):
            break
        start_recording()
        ptt.wait_for_release(stop_event=stop)
        stop_recording_and_transcribe()

On Windows the key state comes from ``GetAsyncKeyState`` (ctypes, no
dependency), so it works while another app has focus and never swallows
the keypress. Off Windows the default key source raises
:class:`HotkeyUnavailable` when polled; pass ``key_state_fn`` to supply
your own source (also how tests drive it). ``clock`` and ``sleep`` are
injectable for the same reason.
"""
from __future__ import annotations

import sys
import time

IS_WINDOWS = sys.platform == "win32"

_VK_CONTROL = 0x11
_VK_SPACE = 0x20
_KEY_DOWN_BIT = 0x8000  # GetAsyncKeyState high bit: key is currently down


class HotkeyUnavailable(RuntimeError):
    """Raised when no push-to-talk key source is available on this platform."""


class PushToTalk:
    """Edge detector for "Ctrl+Space held", with blocking wait helpers.

    ``key_state_fn()`` returns True while the chord is held. ``poll_once``
    reports each press/release edge exactly once; the wait helpers poll it
    every ``poll_interval`` seconds, honouring an optional timeout and a
    ``threading.Event``-style stop event (anything with ``is_set()``).
    """

    def __init__(self, key_state_fn=None, poll_interval: float = 0.03,
                 clock=time.monotonic, sleep=time.sleep) -> None:
        self._key_state_fn = key_state_fn
        self.poll_interval = poll_interval
        self._clock = clock
        self._sleep = sleep
        self._user32 = None  # loaded lazily on first Windows poll
        self._was_down = False
        self._press_time: float | None = None
        self._held_seconds = 0.0

    # -- key source ------------------------------------------------------------

    def _default_key_state(self) -> bool:
        if not IS_WINDOWS:
            raise HotkeyUnavailable(
                "push-to-talk (Ctrl+Space) needs Windows GetAsyncKeyState; "
                f"this platform is {sys.platform}. Pass key_state_fn to "
                "PushToTalk to supply another key source.")
        if self._user32 is None:
            import ctypes
            self._user32 = ctypes.windll.user32
        get_state = self._user32.GetAsyncKeyState
        return bool(get_state(_VK_CONTROL) & _KEY_DOWN_BIT
                    and get_state(_VK_SPACE) & _KEY_DOWN_BIT)

    def is_down(self) -> bool:
        """True while Ctrl+Space is currently held."""
        if self._key_state_fn is not None:
            return bool(self._key_state_fn())
        return self._default_key_state()

    # -- edge detection ----------------------------------------------------------

    @property
    def is_held(self) -> bool:
        """True after a press edge until the matching release edge."""
        return self._was_down

    @property
    def held_seconds(self) -> float:
        """Duration of the current hold, or of the last completed one."""
        if self._was_down and self._press_time is not None:
            return max(0.0, self._clock() - self._press_time)
        return self._held_seconds

    def poll_once(self) -> str | None:
        """Poll once: return "pressed", "released", or None (no edge)."""
        down = self.is_down()
        if down and not self._was_down:
            self._was_down = True
            self._press_time = self._clock()
            return "pressed"
        if not down and self._was_down:
            self._was_down = False
            if self._press_time is not None:
                self._held_seconds = max(0.0, self._clock() - self._press_time)
            self._press_time = None
            return "released"
        return None

    # -- blocking waits ------------------------------------------------------------

    def _wait_for_edge(self, edge: str, timeout, stop_event) -> bool:
        deadline = None if timeout is None else self._clock() + timeout
        while True:
            if stop_event is not None and stop_event.is_set():
                return False
            if self.poll_once() == edge:
                return True
            if deadline is not None and self._clock() >= deadline:
                return False
            self._sleep(self.poll_interval)

    def wait_for_press(self, timeout: float | None = None,
                       stop_event=None) -> bool:
        """Block until Ctrl+Space is pressed. False on timeout/stop.

        Edge-based: if the chord is already held and its press edge was
        already reported, this waits for a release and a fresh press.
        """
        return self._wait_for_edge("pressed", timeout, stop_event)

    def wait_for_release(self, timeout: float | None = None,
                         stop_event=None) -> bool:
        """Block until Ctrl+Space is released. False on timeout/stop.

        Pair with :meth:`wait_for_press`, which records the press edge, so
        a release that happens before this is called is still reported on
        the first poll. Called with the key up and no press observed, it
        waits for the next press-and-release.
        """
        return self._wait_for_edge("released", timeout, stop_event)
