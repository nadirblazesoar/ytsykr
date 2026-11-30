# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Executors: DryRunExecutor (records) and WindowsExecutor (real input).

WindowsExecutor uses ctypes SendInput — no third-party dependency. This module
imports safely on any platform; the Windows executor raises a clear error only
when constructed/used off Windows.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time

from .commands import Command

IS_WINDOWS = sys.platform == "win32"


class DryRunExecutor:
    """Records commands instead of performing them. Used by dry-run/guide/tests."""

    def __init__(self, screen_size=(1920, 1080), cursor=(960, 540),
                 cursor_speed: str = "default") -> None:
        self.commands: list[Command] = []
        self._screen_size = screen_size
        self._cursor = cursor
        self.scale = 1.0
        self.cursor_speed = cursor_speed
        self.annotations: list = []

    def screen_size(self):
        return self._screen_size

    def cursor_position(self):
        return self._cursor

    def execute(self, command: Command) -> str:
        self.commands.append(command)
        if command.verb in ("circle", "arrow", "box", "note", "point"):
            from .overlay import annotation_from_command
            self.annotations.append(annotation_from_command(command))
        if command.verb in ("move", "click", "double"):
            self._cursor = (command.args[0], command.args[1])
        return f"dry-run: would {command}"


def cursor_path(start, end, px_per_second, fps: int = 60):
    """Intermediate cursor points for a smooth move at a set speed.

    Returns [] for instant movement (px_per_second None/<=0) or a
    zero-length move. Ease-in-out so the pointer accelerates gently,
    like a hand. Pure function: unit-tested without a display.
    """
    if not px_per_second or px_per_second <= 0:
        return []
    dx, dy = end[0] - start[0], end[1] - start[1]
    distance = (dx * dx + dy * dy) ** 0.5
    if distance < 2:
        return []
    steps = max(2, min(240, round(distance / px_per_second * fps)))
    points = []
    for i in range(1, steps):
        t = i / steps
        eased = t * t * (3 - 2 * t)  # smoothstep
        points.append((start[0] + dx * eased, start[1] + dy * eased))
    return points


# --- Windows implementation -------------------------------------------------

_VK = {
    "enter": 0x0D, "escape": 0x1B, "tab": 0x09, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "insert": 0x2D, "home": 0x24,
    "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28,
    "left": 0x25, "right": 0x27, "ctrl": 0x11, "shift": 0x10, "alt": 0x12,
    "win": 0x5B, "plus": 0xBB, "minus": 0xBD, "capslock": 0x14,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}
_MOUSE_FLAGS = {  # (down, up)
    "left": (0x0002, 0x0004), "right": (0x0008, 0x0010),
    "middle": (0x0020, 0x0040),
}
_WHEEL = 0x0800
_KEYUP = 0x0002
_UNICODE = 0x0004


class WindowsExecutor:
    """Real mouse/keyboard input via SendInput. Windows only."""

    def __init__(self, cursor_speed: str = "default",
                 takeover=None, sleep=time.sleep) -> None:
        self.cursor_speed = cursor_speed
        self.takeover = takeover  # TakeoverMonitor or None
        self._sleep = sleep
        if not IS_WINDOWS:
            raise RuntimeError(
                "WindowsExecutor needs Windows; on this platform use "
                "dry-run or guide mode.")
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

        class _Union(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("u", _Union)]

        self._MOUSEINPUT, self._KEYBDINPUT, self._INPUT = MOUSEINPUT, KEYBDINPUT, INPUT
        self._user32 = ctypes.windll.user32
        self.scale = 1.0  # screenshot px -> screen px, set by the agent

    # -- primitives --
    def _send(self, inp) -> None:
        sent = self._user32.SendInput(1, self._ctypes.byref(inp),
                                      self._ctypes.sizeof(inp))
        if sent != 1:
            raise OSError("SendInput failed (blocked by Windows integrity level?)")

    def _mouse(self, flags, data=0):
        inp = self._INPUT(type=0)
        inp.u.mi = self._MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, None)
        self._send(inp)

    def _key(self, vk=0, scan=0, flags=0):
        inp = self._INPUT(type=1)
        inp.u.ki = self._KEYBDINPUT(vk, scan, flags, 0, None)
        self._send(inp)

    def _move(self, x, y):
        from .settings import CURSOR_SPEED_PX_S
        target = (x * self.scale, y * self.scale)
        speed = CURSOR_SPEED_PX_S.get(self.cursor_speed)
        if speed:
            start = self.cursor_position()
            for px, py in cursor_path(start, target, speed):
                if self.takeover is not None:
                    self.takeover.check_or_raise()
                self._user32.SetCursorPos(int(px), int(py))
                if self.takeover is not None:
                    self.takeover.expect_cursor(px, py)
                self._sleep(1 / 60)
        self._user32.SetCursorPos(int(target[0]), int(target[1]))
        if self.takeover is not None:
            self.takeover.expect_cursor(*target)

    def screen_size(self):
        return (self._user32.GetSystemMetrics(0), self._user32.GetSystemMetrics(1))

    def cursor_position(self):
        from ctypes import wintypes
        point = wintypes.POINT()
        self._user32.GetCursorPos(self._ctypes.byref(point))
        return (point.x, point.y)

    def _click(self, button):
        down, up = _MOUSE_FLAGS[button]
        self._mouse(down)
        time.sleep(0.03)
        self._mouse(up)

    def _press_combo(self, combo: str):
        vks = []
        for key in combo.split("+"):
            if len(key) == 1 and key.isalnum():
                vks.append(ord(key.upper()))
            elif key in _VK:
                vks.append(_VK[key])
            else:
                raise ValueError(f"unknown key: {key!r}")
        for vk in vks:
            self._key(vk=vk)
        for vk in reversed(vks):
            self._key(vk=vk, flags=_KEYUP)

    def _type_text(self, text: str):
        for char in text:
            if char == "\n":
                self._press_combo("enter")
                continue
            self._key(scan=ord(char), flags=_UNICODE)
            self._key(scan=ord(char), flags=_UNICODE | _KEYUP)

    # -- command dispatch --
    def execute(self, command: Command) -> str:
        verb, args = command.verb, command.args
        if self.takeover is not None and verb not in (
                "say", "point", "done", "circle", "arrow", "box", "note",
                "wait"):
            self.takeover.check_or_raise()
        if verb == "move":
            self._move(*args)
        elif verb == "click":
            self._move(args[0], args[1])
            self._click(args[2])
        elif verb == "double":
            self._move(*args)
            self._click("left")
            time.sleep(0.08)
            self._click("left")
        elif verb in ("click_at_cursor", "double_at_cursor"):
            self._click(args[0])
            if verb == "double_at_cursor":
                time.sleep(0.08)
                self._click(args[0])
        elif verb == "drag":
            x1, y1, x2, y2 = args
            self._move(x1, y1)
            self._mouse(_MOUSE_FLAGS["left"][0])
            for step in range(1, 21):
                self._move(x1 + (x2 - x1) * step / 20, y1 + (y2 - y1) * step / 20)
                time.sleep(0.01)
            self._mouse(_MOUSE_FLAGS["left"][1])
        elif verb == "scroll":
            x, y, dx, dy = args
            if x >= 0 and y >= 0:
                self._move(x, y)
            if dy:
                self._mouse(_WHEEL, data=dy * 120)
            if dx:  # horizontal wheel
                self._mouse(0x1000, data=dx * 120)
        elif verb == "type":
            self._type_text(command.text or "")
        elif verb == "press":
            self._press_combo(args[0])
        elif verb == "wait":
            time.sleep(args[0] / 1000)
        elif verb == "open":
            self._open(command.text or "")
        elif verb in ("press_element", "focus_element", "type_element"):
            raise ValueError(
                f"{verb} needs background mode (UI Automation); "
                "drive mode uses pixel coordinates")
        elif verb in ("say", "point", "done", "circle", "arrow", "box",
                      "note"):
            return f"{verb}: {command.text or command.args}"
        else:  # pragma: no cover - parser prevents this
            raise ValueError(f"executor does not know verb {verb!r}")
        return f"did {command}"

    # Friendly names -> what Windows can actually launch.
    _OPEN_ALIASES = {
        "chrome": "chrome", "google chrome": "chrome",
        "edge": "msedge", "microsoft edge": "msedge",
        "firefox": "firefox", "notepad": "notepad",
        "calculator": "calc", "explorer": "explorer",
        "file explorer": "explorer", "paint": "mspaint",
        "browser": "https://www.google.com",
        "web browser": "https://www.google.com",
    }
    _URL_RE = re.compile(r"^https?://[^\s]+$", re.IGNORECASE)
    _DOMAIN_RE = re.compile(
        r"^(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+"
        r"(?:/[^\s]*)?$", re.IGNORECASE)
    _SHELL_META_RE = re.compile(r'[&|^%<>";:]')

    @classmethod
    def _open(cls, app: str) -> None:
        app = (app or "").strip().strip('"')
        if not app:
            raise ValueError("open: nothing to open")
        target = cls._OPEN_ALIASES.get(app.lower(), app)
        if cls._URL_RE.match(target):
            # http/https only: arbitrary protocol handlers (file:, ms-*,
            # app protocols) are not launched from planner output.
            os.startfile(target)  # noqa: S606 - user asked to open it
            return
        if cls._DOMAIN_RE.match(target) and " " not in target:
            os.startfile("https://" + target)
            return
        if os.path.exists(target):
            os.startfile(target)
            return
        exe = shutil.which(target) or shutil.which(target + ".exe")
        if exe:
            subprocess.Popen([exe], shell=False)
            return
        if cls._SHELL_META_RE.search(target):
            raise ValueError(f"open: refusing unsafe app name {app!r}")
        # Let Windows resolve Start-menu app names.
        subprocess.Popen(["cmd", "/c", "start", "", target], shell=False)
