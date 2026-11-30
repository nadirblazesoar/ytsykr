# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Instant commands: common requests matched locally, no model call, no key.

Returns None for anything it does not recognise so the planner handles it.
"""
from __future__ import annotations

import re
from urllib.parse import quote_plus

from .commands import Command

_KEY_ALIASES = {
    "cmd": "win", "command": "win", "windows": "win", "control": "ctrl",
    "return": "enter", "esc": "escape", "del": "delete", "pgup": "pageup",
    "pgdn": "pagedown", "spacebar": "space",
}


def _normalise_keys(text: str) -> str:
    text = text.strip().lower().replace(" and ", "+").replace(" ", "+")
    return "+".join(_KEY_ALIASES.get(k, k) for k in text.split("+") if k)


class InstantMatcher:
    """Stateful only for 'again' (repeat the last scroll)."""

    def __init__(self) -> None:
        self._last_scroll: Command | None = None

    def peek(self, text: str) -> Command | None:
        """match() without consuming state (routing checks)."""
        saved = self._last_scroll
        try:
            return self.match(text)
        finally:
            self._last_scroll = saved

    def match(self, text: str) -> Command | None:
        original = text.strip()
        low = re.sub(r"[.!?]+$", "", original.lower()).strip()
        if not low:
            return None

        m = re.fullmatch(r"scroll (up|down)(?: (\d+|a bit|a little))?", low)
        if m:
            amount = m.group(2)
            notches = 3 if amount in (None, "a bit", "a little") else max(1, int(amount))
            dy = notches if m.group(1) == "up" else -notches
            # x=y=-1 means "at the cursor" for the executor.
            cmd = Command("scroll", (-1, -1, 0, dy), raw=f"scroll (instant) dy={dy}")
            self._last_scroll = cmd
            return cmd

        if low in ("again", "a little more", "more") and self._last_scroll:
            x, y, dx, dy = self._last_scroll.args
            if low == "a little more":
                dy = (abs(dy) // 2 or 1) * (1 if dy > 0 else -1)
            cmd = Command("scroll", (x, y, dx, dy), raw=f"scroll (again) dy={dy}")
            self._last_scroll = cmd
            return cmd

        simple = {
            "next tab": Command("press", ("ctrl+tab",), raw="press ctrl+tab"),
            "previous tab": Command("press", ("ctrl+shift+tab",), raw="press ctrl+shift+tab"),
            "prev tab": Command("press", ("ctrl+shift+tab",), raw="press ctrl+shift+tab"),
            "zoom in": Command("press", ("ctrl+plus",), raw="press ctrl+plus"),
            "zoom out": Command("press", ("ctrl+minus",), raw="press ctrl+minus"),
            "click": Command("click_at_cursor", ("left",), raw="click_at_cursor left"),
            "double click": Command("double_at_cursor", ("left",), raw="double_at_cursor left"),
            "right click": Command("click_at_cursor", ("right",), raw="click_at_cursor right"),
            "middle click": Command("click_at_cursor", ("middle",), raw="click_at_cursor middle"),
        }
        if low in simple:
            return simple[low]

        m = re.fullmatch(r"press (.+)", low)
        if m:
            combo = _normalise_keys(m.group(1))
            return Command("press", (combo,), raw=f"press {combo}")

        m = re.match(r"type (.+)", original, flags=re.IGNORECASE | re.DOTALL)
        if m:
            typed = m.group(1).strip().strip('"')
            return Command("type", (), text=typed, raw=f'type "{typed}"')

        m = re.match(r"open (?:the )?(.+)", original, flags=re.IGNORECASE)
        if m:
            app = m.group(1).strip().strip('"')
            # "open chrome and search github" is a compound task for the
            # planner, not an app literally named that.
            if re.search(r"\band\b|\bthen\b", app, flags=re.IGNORECASE):
                return None
            app = re.sub(r"\s+(app|application|folder)$", "", app, flags=re.IGNORECASE)
            return Command("open", (), text=app, raw=f'open "{app}"')

        m = re.fullmatch(r"search (?:for )?(.+)", low)
        if m and not re.search(
                r"\b(file|files|folder|computer|pc|email|inbox|drive)\b",
                m.group(1)):
            url = "https://www.google.com/search?q=" + quote_plus(m.group(1))
            return Command("open", (), text=url, raw=f'open "{url}"')

        return None
