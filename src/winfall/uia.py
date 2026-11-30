# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Background mode via Windows UI Automation (UIA).

Instead of moving the user's pointer or stealing focus, background mode
observes a window's accessibility tree and acts on elements through their
UIA patterns (Invoke / Value / SetFocus). The foreground window and cursor
stay exactly where the user left them.

This needs the optional ``uiautomation`` package, Windows only::

    pip install "winfall[background]"

Everything here is import-safe on any platform with zero required
dependencies: the package is imported lazily, and the element collection /
formatting / executor logic works against duck-typed controls, so it is
fully testable with fakes off Windows.

Safety rules baked in:

- Password elements are never listed, and typing into one is refused
  outright -- credentials are never entered in background mode.
- Typing uses the UIA Value pattern only. If an element has no Value
  pattern we refuse rather than focus it and send keystrokes, because
  keystrokes would go to whatever window the user is actually using.
- Before acting, the element list is refreshed and the target's name and
  control type are re-verified, so a stale index cannot press the wrong
  control after the UI changed underneath us.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field

IS_WINDOWS = sys.platform == "win32"

_INSTALL_HINT = (
    'background mode needs the optional uiautomation package (Windows only): '
    'pip install "winfall[background]"'
)

# Control types worth listing even when they have no accessible name.
ACTIONABLE_TYPES = frozenset({
    "Button", "Edit", "CheckBox", "RadioButton", "ComboBox", "ListItem",
    "MenuItem", "TabItem", "Hyperlink", "Document",
})

_MAX_DEPTH = 64  # guard against pathological / cyclic accessibility trees


class UIAUnavailable(RuntimeError):
    """Raised when UI Automation cannot be used (platform/package/window)."""


@dataclass
class Element:
    """One observed UI element. ``rect`` is (x, y, width, height)."""

    index: int
    name: str
    control_type: str
    rect: tuple[int, int, int, int]
    enabled: bool = True
    is_password: bool = False
    native: object = field(default=None, repr=False, compare=False)


def uia_available() -> tuple[bool, str]:
    """Return (available, reason). Never raises."""
    if not IS_WINDOWS:
        return False, (
            f"UI Automation background mode needs Windows "
            f"(this platform is {sys.platform}); {_INSTALL_HINT}")
    try:
        import uiautomation  # noqa: F401
    except Exception as exc:  # ImportError, or a broken install
        return False, f"uiautomation package is not usable ({exc}); {_INSTALL_HINT}"
    return True, "uiautomation is available"


def _load_uia():
    """Import the uiautomation package or raise UIAUnavailable."""
    if not IS_WINDOWS:
        raise UIAUnavailable(
            f"UI Automation background mode needs Windows "
            f"(this platform is {sys.platform}); {_INSTALL_HINT}")
    try:
        import uiautomation
    except Exception as exc:
        raise UIAUnavailable(
            f"could not import the uiautomation package ({exc}); "
            f"{_INSTALL_HINT}") from exc
    return uiautomation


# --- duck-typed control accessors -------------------------------------------
# Real uiautomation controls expose Name / ControlTypeName /
# BoundingRectangle / IsEnabled / IsPassword properties; test doubles may
# use snake_case attributes. Values may also be zero-arg callables.

def _get(obj, *names, default=None):
    for name in names:
        try:
            value = getattr(obj, name)
        except Exception:
            continue
        if callable(value):
            try:
                value = value()
            except Exception:
                continue
        if value is not None:
            return value
    return default


def _control_type(control) -> str:
    raw = _get(control, "ControlTypeName", "control_type", "ControlType",
               default="")
    text = str(raw).strip()
    # uiautomation reports e.g. "ButtonControl"; normalise to "Button".
    if text.endswith("Control") and len(text) > len("Control"):
        text = text[: -len("Control")]
    return text or "Unknown"


def _rect(control) -> tuple[int, int, int, int]:
    """Normalise a BoundingRectangle to (x, y, width, height).

    Accepts an object with left/top/right/bottom, left/top/width/height or
    x/y/width/height attributes, or a 4-tuple read as
    (left, top, right, bottom) -- the uiautomation Rect layout.
    """
    rect = _get(control, "BoundingRectangle", "bounding_rectangle", "rect")
    if rect is None:
        return (0, 0, 0, 0)
    try:
        if isinstance(rect, (tuple, list)):
            left, top, right, bottom = (int(v) for v in rect[:4])
            return (left, top, max(0, right - left), max(0, bottom - top))
        left = _get(rect, "left", "x", default=0)
        top = _get(rect, "top", "y", default=0)
        width = _get(rect, "width")
        height = _get(rect, "height")
        if width is None and _get(rect, "right") is not None:
            width = _get(rect, "right") - left
        if height is None and _get(rect, "bottom") is not None:
            height = _get(rect, "bottom") - top
        return (int(left), int(top),
                max(0, int(width or 0)), max(0, int(height or 0)))
    except Exception:
        return (0, 0, 0, 0)


def _children(control) -> list:
    try:
        children = control.GetChildren()
    except Exception:
        children = _get(control, "children", default=[])
    return list(children or [])


def collect_elements(root, cap: int = 80) -> list[Element]:
    """Walk ``root``'s descendants and return the listable elements.

    Depth-first in walk order, 1-based indexes. Password elements (and
    their subtrees) are never listed. An element is listed when it has a
    name or an actionable control type; nameless containers are walked
    through but not listed. At most ``cap`` elements are returned.
    """
    elements: list[Element] = []
    seen: set[int] = set()

    def walk(control, depth: int) -> None:
        if len(elements) >= cap or depth > _MAX_DEPTH:
            return
        if id(control) in seen:  # cycle guard for odd trees
            return
        seen.add(id(control))
        if bool(_get(control, "IsPassword", "is_password", default=False)):
            return  # never list password fields, nor anything inside them
        name = str(_get(control, "Name", "name", default="") or "").strip()
        control_type = _control_type(control)
        if name or control_type in ACTIONABLE_TYPES:
            elements.append(Element(
                index=len(elements) + 1,
                name=name,
                control_type=control_type,
                rect=_rect(control),
                enabled=bool(_get(control, "IsEnabled", "is_enabled",
                                  "enabled", default=True)),
                is_password=False,
                native=control,
            ))
        for child in _children(control):
            if len(elements) >= cap:
                return
            walk(child, depth + 1)

    for child in _children(root):
        if len(elements) >= cap:
            break
        walk(child, 1)
    return elements


def format_element_table(elements, cap: int = 80) -> str:
    """Render elements as ``#3 Button "Save" rect=(100,200,80,30) enabled``.

    Password elements are excluded even if passed in. Indexes are the
    elements' own, so a line's ``#N`` is what press/focus/type refer to.
    """
    lines = []
    for element in elements:
        if element.is_password:
            continue
        if len(lines) >= cap:
            break
        name = element.name.replace("\n", " ").replace('"', "'")
        x, y, w, h = element.rect
        state = "enabled" if element.enabled else "disabled"
        lines.append(
            f'#{element.index} {element.control_type} "{name}" '
            f"rect=({x},{y},{w},{h}) {state}")
    return "\n".join(lines) if lines else "(no elements)"


def _window_name(control) -> str:
    return str(_get(control, "Name", "name", default="") or "")


def _is_same_control(a, b) -> bool:
    if a is b:
        return True
    try:
        runtime_a, runtime_b = a.GetRuntimeId(), b.GetRuntimeId()
    except Exception:
        return False
    return bool(runtime_a) and runtime_a == runtime_b


def list_elements(title: str | None = None,
                  cap: int = 80) -> tuple[str, list[Element]]:
    """List elements of a real window via UIA. Returns (window_title, elements).

    With ``title``, the first top-level window whose name contains it
    (case-insensitive) is used. Without, the foreground control's top-level
    window is used. Raises UIAUnavailable with a clear message when UIA is
    unavailable or no matching/foreground window exists.
    """
    auto = _load_uia()
    try:
        root = auto.GetRootControl()
    except Exception as exc:
        raise UIAUnavailable(f"could not get the UIA desktop root: {exc}") from exc

    if title is not None:
        needle = title.lower()
        window = None
        for child in _children(root):
            if needle in _window_name(child).lower():
                window = child
                break
        if window is None:
            raise UIAUnavailable(
                f"no top-level window with {title!r} in its title; "
                "open the app first, or omit the title to use the "
                "foreground window")
    else:
        try:
            control = auto.GetForegroundControl()
        except Exception as exc:
            raise UIAUnavailable(
                f"could not get the foreground control: {exc}") from exc
        if control is None or _is_same_control(control, root):
            raise UIAUnavailable(
                "no foreground window to observe; click into the target "
                "app first, or pass a window title")
        # Walk up to the top-level window (the child of the desktop root).
        for _ in range(_MAX_DEPTH):
            try:
                parent = control.GetParentControl()
            except Exception:
                parent = None
            if parent is None or _is_same_control(parent, root):
                break
            control = parent
        window = control

    return _window_name(window), collect_elements(window, cap=cap)


def _pattern(native, getter_name: str):
    """Return a UIA pattern object, or None if unsupported/unavailable."""
    getter = getattr(native, getter_name, None)
    if getter is None:
        return None
    try:
        return getter()
    except Exception:
        return None


class BackgroundExecutor:
    """Execute press/focus/type element commands through UIA patterns.

    Element verbs (parsed by commands.py)::

        press #N          -> Command("press_element", (N,))
        focus #N          -> Command("focus_element", (N,))
        type #N "text"    -> Command("type_element", (N,), text="text")

    ``elements`` may be injected (tests, or a just-observed list); when it
    is None the window is listed lazily on first use. ``refresh_fn`` may be
    injected to re-list as ``() -> (window_title, elements)``; otherwise
    refresh goes through real UIA via :func:`list_elements`.

    Before acting, when a refresh source exists (injected ``refresh_fn``
    or real UIA), the list is refreshed and the target index must still
    hold the same name + control type, otherwise the command is refused
    with "element #N changed; re-observe". With injected elements and no
    refresh source there is nothing to refresh from, so the injected list
    is acted on as-is.
    """

    def __init__(self, title: str | None = None, elements=None,
                 window_title: str = "", refresh_fn=None) -> None:
        self.title = title
        self.window_title = window_title
        self.refresh_fn = refresh_fn
        self._elements: list[Element] | None = (
            list(elements) if elements is not None else None)
        # True when refresh() can re-observe (injected fn or real UIA).
        self._can_refresh = refresh_fn is not None or elements is None
        self.scale = 1.0  # element commands are not coordinate-based

    # -- observation ---------------------------------------------------------

    def refresh(self) -> list[Element]:
        """Re-list the window's elements and return them."""
        if self.refresh_fn is not None:
            self.window_title, elements = self.refresh_fn()
        else:
            self.window_title, elements = list_elements(self.title)
        self._elements = list(elements)
        return self._elements

    def _ensure_elements(self) -> list[Element]:
        if self._elements is None:
            self.refresh()
        return self._elements

    def element_table(self) -> str:
        """The current element table, as shown to the planner/user."""
        return format_element_table(self._ensure_elements())

    # -- Agent compatibility ---------------------------------------------------
    # Same interface as the other executors. Background mode never moves
    # the cursor; these are best-effort reads (ctypes on Windows, fixed
    # fallbacks elsewhere) for code that expects them to exist.

    def screen_size(self) -> tuple[int, int]:
        if IS_WINDOWS:
            try:
                import ctypes
                user32 = ctypes.windll.user32
                return (int(user32.GetSystemMetrics(0)),
                        int(user32.GetSystemMetrics(1)))
            except Exception:
                pass
        return (1920, 1080)

    def cursor_position(self) -> tuple[int, int]:
        if IS_WINDOWS:
            try:
                import ctypes
                from ctypes import wintypes
                point = wintypes.POINT()
                ctypes.windll.user32.GetCursorPos(ctypes.byref(point))
                return (int(point.x), int(point.y))
            except Exception:
                pass
        return (0, 0)

    # -- execution -------------------------------------------------------------

    def execute(self, command) -> str:
        verb = command.verb
        if verb not in ("press_element", "focus_element", "type_element"):
            raise ValueError(
                f"BackgroundExecutor does not handle {verb!r}; it handles "
                "press_element, focus_element and type_element")
        if not command.args:
            raise ValueError(f"{verb} needs an element index, e.g. press #3")
        try:
            index = int(command.args[0])
        except (TypeError, ValueError):
            raise ValueError(
                f"{verb}: {command.args[0]!r} is not an element index") from None

        observed = {e.index: e for e in self._ensure_elements()}
        element = observed.get(index)
        if element is None:
            raise RuntimeError(
                f"unknown element #{index}; re-observe the window "
                f"({len(observed)} element(s) currently listed)")
        if verb == "type_element" and element.is_password:
            raise RuntimeError(
                f"refusing to type into password element #{index}; "
                "credentials are never entered in background mode")

        if self._can_refresh:
            fresh = {e.index: e for e in self.refresh()}
            current = fresh.get(index)
            if (current is None or current.name != element.name
                    or current.control_type != element.control_type):
                raise RuntimeError(
                    f"element #{index} changed; re-observe before acting")
            element = current
            if verb == "type_element" and element.is_password:
                raise RuntimeError(
                    f"refusing to type into password element #{index}; "
                    "credentials are never entered in background mode")

        native = element.native
        if native is None:
            raise RuntimeError(
                f"element #{index} has no native UIA control to act on")
        label = f'#{index} {element.control_type} "{element.name}"'

        if verb == "press_element":
            invoke = _pattern(native, "GetInvokePattern")
            if invoke is not None:
                invoke.Invoke()
            else:
                legacy = _pattern(native, "GetLegacyIAccessiblePattern")
                if legacy is None:
                    raise RuntimeError(
                        f"element {label} does not support press "
                        "(no Invoke or LegacyIAccessible pattern)")
                legacy.DoDefaultAction()
            return f"background: pressed {label}"

        if verb == "focus_element":
            set_focus = getattr(native, "SetFocus", None)
            if set_focus is None:
                raise RuntimeError(f"element {label} does not support focus")
            set_focus()
            return f"background: focused {label}"

        # type_element: Value pattern only, never keystrokes (see module doc).
        value = _pattern(native, "GetValuePattern")
        if value is None or bool(_get(value, "IsReadOnly", "is_read_only",
                                      default=False)):
            raise RuntimeError(
                f"element {label} does not accept value input "
                "(no writable UIA Value pattern); background mode will "
                "not send keystrokes")
        value.SetValue(command.text or "")
        return f"background: typed into {label}"
