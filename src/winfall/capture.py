# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Screen capture with a frame-change gate (unchanged frames are not resent)."""
from __future__ import annotations

import base64
import hashlib
import io
from dataclasses import dataclass


class CaptureUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class Frame:
    jpeg: bytes
    width: int           # screenshot pixels (what planner coordinates use)
    height: int
    screen_width: int    # real screen pixels
    screen_height: int

    @property
    def base64(self) -> str:
        return base64.b64encode(self.jpeg).decode("ascii")

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.jpeg).hexdigest()

    @property
    def scale(self) -> float:
        return self.screen_width / self.width if self.width else 1.0


class ChangeGate:
    """True only when the frame differs from the last one sent."""

    def __init__(self) -> None:
        self._last_digest: str | None = None

    def should_send(self, frame: Frame) -> bool:
        if frame.digest == self._last_digest:
            return False
        self._last_digest = frame.digest
        return True

    def reset(self) -> None:
        self._last_digest = None


def capture_screen(max_width: int = 1280, quality: int = 70) -> Frame:
    """Grab the primary screen as downscaled JPEG. Needs Pillow (extra: capture)."""
    try:
        from PIL import ImageGrab
    except ImportError:
        raise CaptureUnavailable(
            "Screen capture needs Pillow: pip install \"winfall[capture]\"") from None
    image = ImageGrab.grab()
    screen_width, screen_height = image.size
    if image.width > max_width:
        ratio = max_width / image.width
        image = image.resize((max_width, round(image.height * ratio)))
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=quality)
    return Frame(buffer.getvalue(), image.width, image.height,
                 screen_width, screen_height)


def fake_frame(width: int = 1280, height: int = 720, marker: bytes = b"demo") -> Frame:
    """Placeholder frame for demo/tests — never sent anywhere."""
    return Frame(b"\xff\xd8fake-" + marker, width, height, width, height)


# --- Private one-app capture + multi-monitor / DPI -------------------------
# Private mode captures only the target window's rectangle (crop of the
# virtual screen, or PrintWindow on Windows) so nothing else on the
# desktop reaches the model. Broker/executor windows are refused by the
# caller (safety gate / MCP) before capture is ever attempted.

from dataclasses import dataclass as _dataclass


@_dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    def clamp(self, bounds: "Rect") -> "Rect":
        return Rect(max(self.left, bounds.left), max(self.top, bounds.top),
                    min(self.right, bounds.right),
                    min(self.bottom, bounds.bottom))

    def is_empty(self) -> bool:
        return self.width <= 0 or self.height <= 0


@_dataclass(frozen=True)
class Monitor:
    rect: Rect
    scale: float = 1.0        # DPI scale (1.0 = 96 dpi, 1.5 = 144 dpi)
    primary: bool = False
    name: str = ""


def virtual_screen_rect(monitors) -> Rect:
    monitors = list(monitors)
    if not monitors:
        raise ValueError("no monitors")
    return Rect(min(m.rect.left for m in monitors),
                min(m.rect.top for m in monitors),
                max(m.rect.right for m in monitors),
                max(m.rect.bottom for m in monitors))


def screenshot_to_screen(x: float, y: float, frame: Frame,
                         origin: tuple = (0, 0)) -> tuple:
    """Planner screenshot px -> real screen px (origin = capture offset)."""
    return (origin[0] + x * frame.scale, origin[1] + y * frame.scale)


def screen_to_screenshot(x: float, y: float, frame: Frame,
                         origin: tuple = (0, 0)) -> tuple:
    scale = frame.scale or 1.0
    return ((x - origin[0]) / scale, (y - origin[1]) / scale)


def monitor_at(monitors, x: int, y: int):
    for monitor in monitors:
        r = monitor.rect
        if r.left <= x < r.right and r.top <= y < r.bottom:
            return monitor
    return None


def list_monitors(metrics_fn=None) -> list:
    """Monitors with DPI scales. ``metrics_fn`` injectable for tests;
    on Windows the default enumerates via EnumDisplayMonitors/GetDpiForMonitor,
    elsewhere a single 1920x1080 fallback is returned."""
    if metrics_fn is not None:
        return list(metrics_fn())
    import sys
    if sys.platform != "win32":
        return [Monitor(Rect(0, 0, 1920, 1080), 1.0, True, "fallback")]
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2
    except Exception:
        pass
    monitors: list = []

    class _Info(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    callback_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
        ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def _collect(hmonitor, _hdc, _rect, _data):
        info = _Info()
        info.cbSize = ctypes.sizeof(_Info)
        if user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            r = info.rcMonitor
            scale = 1.0
            try:
                dpi_x, dpi_y = wintypes.UINT(), wintypes.UINT()
                if ctypes.windll.shcore.GetDpiForMonitor(
                        hmonitor, 0, ctypes.byref(dpi_x),
                        ctypes.byref(dpi_y)) == 0 and dpi_x.value:
                    scale = dpi_x.value / 96.0
            except Exception:
                pass
            monitors.append(Monitor(
                Rect(r.left, r.top, r.right, r.bottom), scale,
                bool(info.dwFlags & 1)))
        return True

    user32.EnumDisplayMonitors(None, None, callback_type(_collect), 0)
    return monitors or [Monitor(Rect(0, 0, 1920, 1080), 1.0, True, "fallback")]


def window_rect(title_substring: str, rect_fn=None):
    """(title, Rect) of the first visible window matching the substring."""
    if rect_fn is not None:
        return rect_fn(title_substring)
    import sys
    if sys.platform != "win32":
        raise CaptureUnavailable(
            "private window capture needs Windows window enumeration")
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    found: list = []
    callback_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _collect(hwnd, _data):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        title = buffer.value
        if title_substring.lower() in title.lower():
            rect = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                found.append((title, Rect(rect.left, rect.top,
                                          rect.right, rect.bottom)))
                return False
        return True

    user32.EnumWindows(callback_type(_collect), 0)
    if not found:
        raise CaptureUnavailable(
            f"no visible window matching {title_substring!r}")
    return found[0]


def _encode(image, max_width: int, quality: int,
            screen_size: tuple) -> Frame:
    if image.width > max_width:
        ratio = max_width / image.width
        image = image.resize((max_width, round(image.height * ratio)))
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=quality)
    return Frame(buffer.getvalue(), image.width, image.height,
                 screen_size[0], screen_size[1])


def capture_window(title_substring: str, max_width: int = 1280,
                   quality: int = 70, rect_fn=None, grab_fn=None,
                   monitors=None) -> Frame:
    """Private capture: only the target window's pixels.

    Crops the virtual-screen grab to the window rect (clamped to the
    virtual screen). ``grab_fn(rect) -> PIL image`` and ``rect_fn`` are
    injectable for tests. The returned Frame's screen size is the window
    size, so planner coordinates map inside the window.
    """
    _title, rect = window_rect(title_substring, rect_fn=rect_fn)
    bounds = virtual_screen_rect(monitors or list_monitors())
    rect = rect.clamp(bounds)
    if rect.is_empty():
        raise CaptureUnavailable(
            f"window matching {title_substring!r} has no visible area")
    if grab_fn is not None:
        image = grab_fn(rect)
    else:
        try:
            from PIL import ImageGrab
        except ImportError:
            raise CaptureUnavailable(
                'Screen capture needs Pillow: pip install '
                '"winfall[capture]"') from None
        image = ImageGrab.grab(
            bbox=(rect.left, rect.top, rect.right, rect.bottom),
            all_screens=True)
    return _encode(image, max_width, quality, (rect.width, rect.height))


def capture_all_monitors(max_width: int = 1920, quality: int = 70,
                         grab_fn=None, monitors=None) -> Frame:
    """Whole virtual screen across every monitor."""
    bounds = virtual_screen_rect(monitors or list_monitors())
    if grab_fn is not None:
        image = grab_fn(bounds)
    else:
        try:
            from PIL import ImageGrab
        except ImportError:
            raise CaptureUnavailable(
                'Screen capture needs Pillow: pip install '
                '"winfall[capture]"') from None
        image = ImageGrab.grab(
            bbox=(bounds.left, bounds.top, bounds.right, bounds.bottom),
            all_screens=True)
    return _encode(image, max_width, quality, (bounds.width, bounds.height))
