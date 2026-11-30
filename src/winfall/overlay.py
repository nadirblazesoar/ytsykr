# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""On-screen overlays: guide-mode marker and the companion pill.

``show_point`` draws a transparent topmost circle + label that
auto-dismisses. ``Companion`` is a small always-on-top status pill
(idle / listening / thinking / working / paused / done / error) shown
while Winfall is talking or working in the background.

Import-safe anywhere; both return False when no GUI is available so the
caller can fall back to printing instead.
"""
from __future__ import annotations


def show_point(x: int, y: int, label: str, duration_ms: int = 2500) -> bool:
    try:
        import tkinter as tk
    except ImportError:
        return False
    try:
        root = tk.Tk()
    except Exception:  # headless / no display
        return False
    try:
        size = 90
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        try:
            root.attributes("-transparentcolor", "magenta")
            background = "magenta"
        except tk.TclError:  # transparency unsupported on this platform
            background = "black"
        root.geometry(f"{size}x{size + 30}+{max(0, x - size // 2)}+{max(0, y - size // 2)}")
        canvas = tk.Canvas(root, width=size, height=size + 30,
                           bg=background, highlightthickness=0)
        canvas.pack()
        canvas.create_oval(5, 5, size - 5, size - 5, outline="#ff3355", width=4)
        canvas.create_oval(size // 2 - 4, size // 2 - 4, size // 2 + 4,
                           size // 2 + 4, fill="#ff3355", outline="")
        if label:
            canvas.create_text(size // 2, size + 14, text=label, fill="#ff3355",
                               font=("Segoe UI", 10, "bold"))
        root.after(duration_ms, root.destroy)
        root.mainloop()
        return True
    except Exception:
        try:
            root.destroy()
        except Exception:
            pass
        return False


COMPANION_STATES = ("idle", "listening", "thinking", "working",
                    "paused", "done", "error")

# state -> (background, foreground) for the pill
_COMPANION_COLORS = {
    "idle": ("#6b7280", "#ffffff"),
    "listening": ("#16a34a", "#ffffff"),
    "thinking": ("#eab308", "#111827"),
    "working": ("#2563eb", "#ffffff"),
    "paused": ("#ea580c", "#ffffff"),
    "done": ("#15803d", "#ffffff"),
    "error": ("#dc2626", "#ffffff"),
}


class Companion:
    """A small always-on-top status pill, headless-safe.

    Constructing a Companion and calling :meth:`set_state` always works:
    state and history are tracked in memory, and tkinter is imported
    lazily only when the pill is first shown. Any GUI failure (no
    tkinter, no display, ...) sets ``available`` to False and makes
    ``set_state`` a no-op returning False -- it never raises for GUI
    reasons. With ``enabled=False`` the pill is never shown at all.

    Threading: tkinter is not thread-safe, so GUI updates are
    best-effort. In real use, create and drive the Companion from the
    talk loop's own thread; other threads should hand state changes to
    that loop rather than calling ``set_state`` directly.
    """

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self.state = "idle"
        self.label = ""
        self.history: list[tuple[str, str]] = []
        self.available = False
        self._root = None
        self._widget = None
        self._gui_failed = False

    def set_state(self, state: str, label: str = "") -> bool:
        """Record a state transition and update the pill if possible.

        Returns True when the pill is shown, False when headless or
        disabled. Raises ValueError for an unknown state.
        """
        if state not in COMPANION_STATES:
            raise ValueError(
                f"unknown companion state {state!r}; "
                f"expected one of {COMPANION_STATES}")
        self.state = state
        self.label = label
        self.history.append((state, label))
        if not self.enabled or self._gui_failed:
            return False
        return self._show()

    def _show(self) -> bool:
        try:
            if self._root is None:
                import tkinter as tk

                root = tk.Tk()
                root.overrideredirect(True)  # borderless
                root.attributes("-topmost", True)
                widget = tk.Label(root, font=("Segoe UI", 11, "bold"),
                                  padx=14, pady=6)
                widget.pack()
                self._root, self._widget = root, widget
            background, foreground = _COMPANION_COLORS[self.state]
            text = self.state if not self.label else f"{self.state}: {self.label}"
            self._widget.configure(text=text, bg=background, fg=foreground)
            self._root.configure(bg=background)
            # Bottom-center-ish: centred horizontally, clear of the taskbar.
            self._root.update_idletasks()
            width = self._root.winfo_reqwidth()
            height = self._root.winfo_reqheight()
            x = max(0, (self._root.winfo_screenwidth() - width) // 2)
            y = max(0, self._root.winfo_screenheight() - height - 64)
            self._root.geometry(f"+{x}+{y}")
            self._root.deiconify()
            self._root.lift()
            self._root.update()  # paint without entering mainloop
            self.available = True
            return True
        except Exception:  # no tkinter / no display / window gone
            self.available = False
            self._gui_failed = True
            self._destroy()
            return False

    def _destroy(self) -> None:
        root, self._root, self._widget = self._root, None, None
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass

    def close(self) -> None:
        """Destroy the pill window if one exists. Safe to call anytime."""
        self._destroy()
        self.available = False


# --- Annotations (Skydive-style drawings) ---------------------------------
# circle / arrow / box / note commands draw on a transparent topmost
# canvas in the configured colour. State is tracked in memory first so
# headless callers and tests can verify what would be drawn.

from dataclasses import dataclass, field as _field


@dataclass
class Annotation:
    kind: str                      # circle | arrow | box | note | point
    coords: tuple
    text: str = ""
    color: str = "#ff3355"


@dataclass
class AnnotationState:
    color: str = "#ff3355"
    annotations: list = _field(default_factory=list)
    text_reply: str = ""

    def add(self, annotation: Annotation) -> Annotation:
        self.annotations.append(annotation)
        return annotation

    def clear(self) -> None:
        self.annotations.clear()
        self.text_reply = ""


def annotation_from_command(command, color: str = "#ff3355") -> Annotation:
    if command.verb not in ("circle", "arrow", "box", "note", "point"):
        raise ValueError(f"{command.verb} is not an annotation command")
    return Annotation(command.verb, tuple(command.args),
                      command.text or "", color)


def show_annotation(annotation: Annotation, duration_ms: int = 3500,
                    state: AnnotationState | None = None) -> bool:
    """Draw one annotation; records into ``state`` even when headless."""
    if state is not None:
        state.add(annotation)
    try:
        import tkinter as tk
    except ImportError:
        return False
    try:
        root = tk.Tk()
    except Exception:
        return False
    try:
        width, height = root.winfo_screenwidth(), root.winfo_screenheight()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        try:
            root.attributes("-transparentcolor", "magenta")
            background = "magenta"
        except tk.TclError:
            background = "black"
        root.geometry(f"{width}x{height}+0+0")
        canvas = tk.Canvas(root, width=width, height=height,
                           bg=background, highlightthickness=0)
        canvas.pack()
        c, a = annotation.color, annotation.coords
        if annotation.kind == "circle":
            x, y, r = a
            canvas.create_oval(x - r, y - r, x + r, y + r, outline=c, width=4)
        elif annotation.kind == "arrow":
            canvas.create_line(*a, fill=c, width=4, arrow=tk.LAST,
                               arrowshape=(18, 22, 8))
        elif annotation.kind == "box":
            canvas.create_rectangle(*a, outline=c, width=4)
        elif annotation.kind in ("note", "point"):
            x, y = a
            canvas.create_oval(x - 6, y - 6, x + 6, y + 6, fill=c, outline="")
            if annotation.text:
                canvas.create_text(x + 14, y, text=annotation.text,
                                   anchor="w", fill=c,
                                   font=("Segoe UI", 13, "bold"))
        root.after(duration_ms, root.destroy)
        root.mainloop()
        return True
    except Exception:
        try:
            root.destroy()
        except Exception:
            pass
        return False


def show_text_reply(text: str, duration_ms: int = 5000,
                    color: str = "#2563eb",
                    state: AnnotationState | None = None) -> bool:
    """On-screen reply bubble (alternative to spoken replies)."""
    if state is not None:
        state.text_reply = text
    try:
        import tkinter as tk
    except ImportError:
        return False
    try:
        root = tk.Tk()
    except Exception:
        return False
    try:
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        label = tk.Label(root, text=text, bg=color, fg="#ffffff",
                         font=("Segoe UI", 12, "bold"), padx=16, pady=10,
                         wraplength=520, justify="left")
        label.pack()
        root.update_idletasks()
        x = max(0, (root.winfo_screenwidth() - root.winfo_reqwidth()) // 2)
        y = max(0, root.winfo_screenheight() - root.winfo_reqheight() - 110)
        root.geometry(f"+{x}+{y}")
        root.after(duration_ms, root.destroy)
        root.mainloop()
        return True
    except Exception:
        try:
            root.destroy()
        except Exception:
            pass
        return False


class Orb:
    """Floating companion orb: click to talk, right-click for the menu.

    Headless-safe like Companion: state/click logic works without a
    display; ``on_click`` is invoked on orb clicks (and by tests).
    ``menu_builder(root) -> tk.Menu`` supplies the right-click menu
    (Settings / Mode / Quit in the app); without it, right-click stops
    the session. ``master`` parents the orb window to an existing
    tkinter root (the app shell) instead of creating a second root.
    ``marshal(fn)`` schedules GUI work on the main thread when state
    changes arrive from worker threads. Dragging moves the orb; a
    press without movement is a click.
    """

    def __init__(self, on_click=None, on_stop=None, color: str = "#2563eb",
                 enabled: bool = True, master=None, menu_builder=None,
                 marshal=None) -> None:
        self.on_click = on_click
        self.on_stop = on_stop
        self.color = color
        self.enabled = enabled
        self.master = master
        self.menu_builder = menu_builder
        self.marshal = marshal
        self.state = "idle"
        self.label = ""
        self.available = False
        self._root = None
        self._canvas = None
        self._gui_failed = False
        self._drag_origin = None
        self._dragged = False

    def click(self) -> None:
        """Orb click toggles talk/stop via the host callback."""
        if self.on_click is not None:
            self.on_click()

    def stop(self) -> None:
        if self.on_stop is not None:
            self.on_stop()
        self.set_state("paused", "stopped")

    def set_state(self, state: str, label: str = "") -> bool:
        if state not in COMPANION_STATES:
            raise ValueError(f"unknown companion state {state!r}")
        self.state, self.label = state, label
        if not self.enabled or self._gui_failed:
            return False
        if self.marshal is not None:
            self.marshal(self._show)
            return True
        return self._show()

    def _show(self) -> bool:
        try:
            import tkinter as tk
            if self._root is None:
                if self.master is not None:
                    root = tk.Toplevel(self.master)
                else:
                    root = tk.Tk()
                root.overrideredirect(True)
                root.attributes("-topmost", True)
                try:
                    root.attributes("-transparentcolor", "magenta")
                    background = "magenta"
                except tk.TclError:
                    background = "black"
                canvas = tk.Canvas(root, width=72, height=72, bg=background,
                                   highlightthickness=0)
                canvas.pack()
                canvas.bind("<ButtonPress-1>", self._press)
                canvas.bind("<B1-Motion>", self._drag)
                canvas.bind("<ButtonRelease-1>", self._release)
                canvas.bind("<Button-3>", self._right_click)
                x = root.winfo_screenwidth() - 110
                y = root.winfo_screenheight() - 170
                root.geometry(f"72x72+{max(0, x)}+{max(0, y)}")
                self._root, self._canvas = root, canvas
            background, _fg = _COMPANION_COLORS[self.state]
            fill = self.color if self.state == "idle" else background
            self._canvas.delete("all")
            self._canvas.create_oval(6, 6, 66, 66, fill=fill, outline="")
            self._canvas.create_text(36, 36, text="W", fill="#ffffff",
                                     font=("Segoe UI", 20, "bold"))
            self._root.deiconify()
            self._root.lift()
            self._root.update_idletasks()
            self.available = True
            return True
        except Exception:
            self.available = False
            self._gui_failed = True
            self.close()
            return False

    # -- pointer handling (main thread only) --------------------------------
    def _press(self, event) -> None:
        self._drag_origin = (event.x_root, event.y_root,
                             self._root.winfo_x(), self._root.winfo_y())
        self._dragged = False

    def _drag(self, event) -> None:
        if self._drag_origin is None or self._root is None:
            return
        ox, oy, wx, wy = self._drag_origin
        dx, dy = event.x_root - ox, event.y_root - oy
        if abs(dx) + abs(dy) > 6:
            self._dragged = True
            self._root.geometry(f"+{wx + dx}+{wy + dy}")

    def _release(self, _event) -> None:
        was_drag = self._dragged
        self._drag_origin = None
        self._dragged = False
        if not was_drag:
            self.click()

    def _right_click(self, event) -> None:
        if self.menu_builder is not None and self._root is not None:
            try:
                menu = self.menu_builder(self._root)
                menu.tk_popup(event.x_root, event.y_root)
                return
            except Exception:
                pass
        self.stop()

    def close(self) -> None:
        root, self._root, self._canvas = self._root, None, None
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass
        self.available = False
