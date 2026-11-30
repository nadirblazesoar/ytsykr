# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""The Winfall app: floating orb + Settings — the end product.

``winfall app`` (or double-clicking Winfall.vbs) shows the orb and
nothing else: hold Ctrl+Space (or click the orb), talk, and Winfall
acts — instant commands locally, planner tasks through the configured
model — and speaks its replies. Right-click the orb for Settings,
Mode (dry-run / guide / background / drive) and Quit. A tray icon is
added when the optional ``pystray`` extra is installed.

First run (no API key configured for the chosen provider) opens
Settings: provider dropdown (NVIDIA default), model, masked API-key
field, optional env-file path. The key is stored only in the app
``.env`` next to settings.toml — never in settings.toml, never logged
(see :mod:`winfall.keystore`). Drive needs the Settings drive toggle
(off by default, with a warning) plus mode=drive; there is no typed
DRIVE confirmation in the app, but risky actions still confirm via
dialog and credential/order refusals are unconditional. The CLI keeps
its typed confirmations.

All decisions live in :class:`AppController` (headless-testable);
tkinter/pystray are lazy shells in :class:`_AppShell`.
"""
from __future__ import annotations

import logging
import queue
import re
import sys
import threading
import time
from pathlib import Path

from . import keystore
from .instant import InstantMatcher
from .overlay import AnnotationState, Orb, show_annotation, show_text_reply
from .safety import Mode, SafetyGate
from .settings import (PROVIDERS, Settings, app_data_dir,
                       default_settings_path, load_settings, save_settings)

log = logging.getLogger("winfall.app")

MODE_LABELS = ((Mode.DRY_RUN, "Dry-run"), (Mode.GUIDE, "Guide"),
               (Mode.BACKGROUND, "Background"), (Mode.DRIVE, "Drive"))
# Planner failures that mean "open Settings": bad/unauthorised key,
# unknown or retired model.
_SETTINGS_HTTP_CODES = (401, 403, 404, 410)


class ConfirmBridge:
    """Risky-action confirmation from a worker thread to the GUI thread.

    The worker calls :meth:`request` and blocks; the GUI polls
    :meth:`poll` and answers with :meth:`resolve`. Headless-testable.
    """

    def __init__(self) -> None:
        self._queue: queue.Queue = queue.Queue()
        self._pending = None  # (prompt, event, result dict)

    def request(self, prompt: str, timeout: float = 120.0) -> bool:
        event = threading.Event()
        result: dict = {"allowed": False}
        self._queue.put((prompt, event, result))
        event.wait(timeout)
        return bool(result["allowed"])

    def poll(self):
        """Next pending prompt, or None. GUI thread only."""
        if self._pending is not None:
            return None
        try:
            self._pending = self._queue.get_nowait()
        except queue.Empty:
            return None
        return self._pending[0]

    def resolve(self, allowed: bool) -> None:
        if self._pending is None:
            return
        _prompt, event, result = self._pending
        result["allowed"] = bool(allowed)
        self._pending = None
        event.set()


class AppController:
    """Session state machine + talk routing behind the orb app."""

    def __init__(self, settings: Settings | None = None,
                 settings_path=None, run_task_fn=None,
                 orb: Orb | None = None, env=None, speak_fn=None,
                 transcribe_fn=None, confirm_fn=None,
                 provider_factory=None, executor_factory=None,
                 capture_fn=None, log_fn=None, bubble_fn=None,
                 annotation_sink=None, on_settings_needed=None,
                 synchronous: bool = False, log_dir="__default__") -> None:
        self.settings_path = (Path(settings_path) if settings_path
                              else default_settings_path(env))
        self.settings = settings or load_settings(self.settings_path)
        self.env = env
        self.run_task_fn = run_task_fn
        self.speak_fn = speak_fn
        self.transcribe_fn = transcribe_fn
        self.confirm_fn = confirm_fn
        self.confirm_bridge = ConfirmBridge()
        self.provider_factory = provider_factory
        self.executor_factory = executor_factory
        self.capture_fn = capture_fn
        self.log_fn = log_fn or (lambda message: log.info("%s", message))
        self.bubble_fn = bubble_fn
        self.annotation_sink = annotation_sink
        self.on_settings_needed = on_settings_needed
        self.synchronous = synchronous
        self.log_dir = (app_data_dir(self.settings_path) / "runs"
                        if log_dir == "__default__" else log_dir)
        self.orb = orb or Orb(on_click=self.toggle_talk,
                              on_stop=self.stop_session,
                              color=self.settings.companion_color)
        self.annotations = AnnotationState(color=self.settings.overlay_color)
        self.instant = InstantMatcher()
        self.state = "idle"
        self.session_running = False
        self.busy = False
        self._stop = threading.Event()
        self._esc_presses: list[float] = []
        self._agent = None
        self._listen_generation = 0  # bumped on stop: late transcripts die
        self._recording: dict | None = None
        self._record_thread: threading.Thread | None = None

    # -- settings / keys ----------------------------------------------------
    def update_settings(self, **changes) -> Settings:
        extra = self.settings.extra
        data = {**self.settings.to_dict(), **changes}
        self.settings = Settings.from_dict(data)  # validates; raises cleanly
        self.settings.extra = extra
        self.orb.color = self.settings.companion_color
        self.annotations.color = self.settings.overlay_color
        save_settings(self.settings, self.settings_path)
        return self.settings

    def apply_settings_form(self, values: dict, api_key: str = ""):
        """Settings window Save: persist fields + optional masked key.

        Returns the resulting KeyStatus (source name only, never value).
        A blank key field keeps any previously saved key.
        """
        self.update_settings(**values)
        if api_key and api_key.strip():
            self.save_api_key(api_key.strip())
        status = self.key_status()
        self.log_fn(f"settings saved: {status.describe()}; "
                    f"mode={self.settings.mode} "
                    f"effective={self.effective_mode().value}")
        return status

    def key_status(self) -> keystore.KeyStatus:
        return keystore.key_status(self.settings, self.settings_path, self.env)

    def needs_first_run(self) -> bool:
        return keystore.needs_first_run(
            self.settings, self.settings_path, self.env)

    def save_api_key(self, value: str) -> bool:
        """Store the key in the app .env only. Never logged/returned."""
        name = keystore.key_env_name(self.settings)
        if name is None or not value:
            return False
        keystore.save_app_key(name, value, self.settings_path, self.env)
        self.log_fn(f"API key saved to app .env ({name}; value not logged)")
        return True

    def effective_mode(self) -> Mode:
        return self.settings.effective_mode()

    def set_mode(self, mode: str) -> Mode:
        self.update_settings(mode=Mode(mode).value)
        effective = self.effective_mode()
        if Mode(mode) is Mode.DRIVE and effective is not Mode.DRIVE:
            self._notify("Drive mode is selected but drive is turned off "
                         "in Settings, so I will only plan, not act.")
        self.log_fn(f"mode={mode} effective={effective.value}")
        return effective

    def make_gate(self, confirm=None, foreground_title_fn=None) -> SafetyGate:
        return SafetyGate(
            self.effective_mode(), confirm=confirm,
            profile=self.settings.profile,
            foreground_title_fn=foreground_title_fn,
            target_title=self.settings.private_target,
            confirm_risky=self.settings.confirm_risky)

    def menu_items(self):
        """Right-click / tray menu structure (headless-testable)."""
        return [
            ("Talk / stop", "talk"),
            ("Settings", "settings"),
            ("Mode", [(label, mode.value, self.settings.mode == mode.value)
                      for mode, label in MODE_LABELS]),
            ("Stop session", "stop"),
            ("Quit", "quit"),
        ]

    # -- state / replies ------------------------------------------------------
    def set_state(self, state: str, label: str = "") -> None:
        self.state = state
        self.orb.set_state(state, label)

    def _notify(self, text: str) -> None:
        """Speak (or bubble) a short message, per settings."""
        self.log_fn(text)
        if self.settings.text_replies:
            self.annotations.text_reply = text
            if self.bubble_fn is not None:
                self.bubble_fn(text)
            return
        if self.settings.spoken_replies and self.speak_fn is not None:
            try:
                self.speak_fn(text)
            except Exception:
                pass  # speech is best-effort; the log has the text

    def reply(self, text: str, speak_fn=None) -> str:
        """Text bubble or spoken reply, per settings. Returns channel."""
        if self.settings.text_replies:
            if self.bubble_fn is not None:
                self.annotations.text_reply = text
                self.bubble_fn(text)
            else:
                show_text_reply(text, color=self.settings.companion_color,
                                state=self.annotations)
            return "text"
        fn = speak_fn or self.speak_fn
        if self.settings.spoken_replies and fn is not None:
            fn(text)
            return "voice"
        return "silent"

    def annotate(self, command) -> bool:
        from .overlay import annotation_from_command
        annotation = annotation_from_command(
            command, self.settings.overlay_color)
        if self.annotation_sink is not None:
            self.annotations.add(annotation)
            self.annotation_sink(annotation)
            return True
        return show_annotation(annotation, state=self.annotations)

    # -- session ------------------------------------------------------------
    def start_session(self) -> Mode:
        self._stop.clear()
        self.session_running = True
        self.set_state("idle", "hold Ctrl+Space or click the orb")
        return self.effective_mode()

    def stop_session(self) -> None:
        self._stop.set()
        self._listen_generation += 1
        self.session_running = False
        if self._agent is not None:
            self._agent.stop()
        self.set_state("paused", "stopped")

    def escape_pressed(self, now: float) -> bool:
        """Esc-twice stop. Returns True when the session was stopped."""
        self._esc_presses = [t for t in self._esc_presses
                             if now - t <= 1.0] + [now]
        if len(self._esc_presses) >= 2:
            self._esc_presses.clear()
            self.stop_session()
            return True
        return False

    # -- talking --------------------------------------------------------------
    def toggle_talk(self) -> None:
        """Orb click: listen once, or stop what is running."""
        if self.busy or self.state in ("listening", "thinking", "working"):
            self.stop_session()
            return
        if not self.session_running:
            self.start_session()
        if self.transcribe_fn is None:
            self.set_state("listening", "listening…")
            return
        if self.synchronous:
            self.listen_once()
        else:
            threading.Thread(target=self.listen_once, daemon=True,
                             name="winfall-listen").start()

    def listen_once(self):
        """Record one utterance and route it. Returns handle_text result."""
        generation = self._listen_generation
        self.set_state("listening", "listening…")
        try:
            text = (self.transcribe_fn() or "").strip()
        except Exception as exc:
            self.set_state("error", str(exc))
            self._notify(f"I could not hear that: {exc}")
            return {"status": "voice-error", "summary": str(exc)}
        if generation != self._listen_generation:
            return {"status": "stopped", "summary": ""}
        if not text:
            self.set_state("error", "nothing heard")
            self._notify("I did not hear anything. Hold Ctrl+Space and "
                         "speak, or click the orb.")
            return {"status": "nothing-heard", "summary": ""}
        self.log_fn(f"heard: {text!r}")
        return self.handle_text(text)

    def hotkey_pressed(self) -> None:
        """Ctrl+Space down: start recording (transcribe in a thread)."""
        if self.busy or self._recording is not None:
            return
        if not self.session_running:
            self.start_session()
        self.set_state("listening", "listening…")
        self._recording = {}
        if self.transcribe_fn is None or self.synchronous:
            return

        def record():
            try:
                self._recording["text"] = self.transcribe_fn()
            except Exception as exc:
                self._recording["error"] = str(exc)

        self._record_thread = threading.Thread(
            target=record, daemon=True, name="winfall-record")
        self._record_thread.start()

    def hotkey_released(self):
        """Ctrl+Space up: finish transcription and route the task."""
        recording, self._recording = self._recording, None
        if recording is None:
            return None
        generation = self._listen_generation
        self.set_state("thinking", "transcribing…")
        if self.synchronous and self.transcribe_fn is not None:
            try:
                recording["text"] = self.transcribe_fn()
            except Exception as exc:
                recording["error"] = str(exc)
        elif self._record_thread is not None:
            self._record_thread.join(timeout=30)
            self._record_thread = None
        if generation != self._listen_generation:
            return {"status": "stopped", "summary": ""}
        if recording.get("error") or not (recording.get("text") or "").strip():
            message = recording.get("error", "nothing heard")
            self.set_state("error", message)
            self._notify(f"I could not hear that: {message}")
            return {"status": "voice-error", "summary": message}
        text = recording["text"].strip()
        self.log_fn(f"heard: {text!r}")
        return self.handle_text(text)

    # -- task routing -----------------------------------------------------------
    def _confirm(self, prompt: str) -> bool:
        if self.confirm_fn is not None:
            return bool(self.confirm_fn(prompt))
        return self.confirm_bridge.request(prompt)

    def _settings_needed(self, reason: str) -> None:
        if self.on_settings_needed is not None:
            try:
                self.on_settings_needed(reason)
            except Exception:
                pass

    def handle_text(self, text: str) -> dict:
        """Route one utterance: instant locally, else the planner loop."""
        text = (text or "").strip()
        if not text:
            return {"status": "empty", "summary": ""}
        if self.busy:
            self._notify("I am still working on the last task. "
                         "Esc twice stops it.")
            return {"status": "busy", "summary": ""}
        if self.run_task_fn is not None:
            return self._run_task_fn(text)
        instant = self.instant.peek(text)
        status = self.key_status()
        if instant is None and status.needs_key and not status.has_key:
            # Instant commands never reach this branch: they work with
            # no key at all. Planner tasks ask for Settings instead of
            # failing obscurely.
            message = (f"I need an API key for {status.provider} before I "
                       "can plan tasks. Opening Settings — paste a key, "
                       "point me at an env file, or switch provider. "
                       "Instant commands like scroll down still work.")
            self.set_state("error", "no API key — open Settings")
            self._notify(message)
            self._settings_needed("no-key")
            return {"status": "no-key", "summary": message,
                    "needs_settings": True, "instant": False}
        if (self.settings.mode == Mode.DRIVE.value
                and not self.settings.drive_enabled):
            self._notify("Drive is turned off in Settings, so I will "
                         "only plan this, not act.")
        self.busy = True
        self.set_state("thinking", text)
        try:
            agent = self._build_agent(instant is not None)
            self._agent = agent
            result = agent.run(text)
        except Exception as exc:
            self.set_state("error", str(exc))
            self._notify(f"That did not work: {exc}")
            if _needs_settings(str(exc)):
                self._settings_needed("planner-error")
            return {"status": "error", "summary": str(exc),
                    "instant": instant is not None}
        finally:
            self.busy = False
            self._agent = None
        return self._report_result(text, result)

    def _report_result(self, text: str, result) -> dict:
        if getattr(result, "error", ""):
            self.set_state("error", result.error)
            self._notify(result.error)
            needs = _needs_settings(result.error)
            if needs:
                self._settings_needed("planner-error")
            return {"status": "error", "summary": result.error,
                    "instant": bool(result.instant),
                    "needs_settings": needs}
        summary = (result.summary or "").strip()
        blocked = getattr(result, "blocked", [])
        self.set_state("done", summary or text)
        if blocked:
            reasons = "; ".join(sorted({reason for _c, reason in blocked}))
            self._notify(f"Done, but some actions were blocked: {reasons}")
        elif summary and summary != "instant command handled":
            self._notify(summary if summary.endswith((".", "!"))
                         else summary + ".")
        else:
            self._notify("Done.")
        return {"status": "done", "summary": summary,
                "instant": bool(result.instant)}

    def _run_task_fn(self, text: str):
        self.set_state("working", text)
        try:
            result = self.run_task_fn(text, self)
        except Exception:
            self.set_state("error", text)
            raise
        self.set_state("done", text)
        return result

    def run_task(self, text: str):
        """Compatibility entry point (tests / embedding)."""
        if self.run_task_fn is not None:
            return self._run_task_fn(text)
        return self.handle_text(text)

    # -- agent construction -------------------------------------------------------
    def _build_agent(self, instant_only: bool):
        from .agent import Agent

        settings = self.settings
        mode = self.effective_mode()
        provider = None
        if not instant_only:
            spec = settings.planner_spec()
            env = keystore.merged_env(settings, self.settings_path, self.env)
            if self.provider_factory is not None:
                provider = self.provider_factory(spec, env)
            else:
                from .providers import make_provider
                provider = make_provider(spec, env=env)
        executor = self._build_executor(mode)
        capture_fn = self.capture_fn
        if capture_fn is None and not instant_only:
            capture_fn = self._default_capture()
        foreground_fn = None
        trading_assistant = None
        if settings.profile == "trading":
            from .trading import (TradingAssistant, foreground_window_title,
                                  load_config)
            foreground_fn = foreground_window_title
            trading_assistant = TradingAssistant(
                load_config(), dry_run=mode in (Mode.DRY_RUN, Mode.GUIDE))
        gate = self.make_gate(confirm=self._confirm,
                              foreground_title_fn=foreground_fn)
        if mode is Mode.BACKGROUND and hasattr(executor, "window_title"):
            gate.target_title_fn = lambda: executor.window_title
        takeover = getattr(executor, "takeover", None)
        return Agent(
            provider=provider, executor=executor, gate=gate,
            capture_fn=capture_fn, max_turns=settings.max_steps,
            log_dir=self.log_dir,
            voice_enabled=settings.spoken_replies
            and not settings.text_replies,
            speak_fn=self._notify if settings.spoken_replies else None,
            point_fn=self._point,
            print_fn=self.log_fn,
            trading_assistant=trading_assistant,
            trading_confirm=self._confirm,
            on_state=self.set_state,
            annotation_fn=self.annotate,
            text_reply_fn=(self._bubble if settings.text_replies else None),
            takeover=takeover, instant_matcher=self.instant)

    def _bubble(self, text: str) -> None:
        self.annotations.text_reply = text
        if self.bubble_fn is not None:
            self.bubble_fn(text)

    def _point(self, x: int, y: int, label: str) -> None:
        from .commands import Command
        self.annotate(Command("point", (x, y), text=label))

    def _build_executor(self, mode: Mode):
        if self.executor_factory is not None:
            return self.executor_factory(mode, self.settings)
        if mode is Mode.DRIVE:
            from .executor_windows import WindowsExecutor
            from .takeover import TakeoverMonitor
            return WindowsExecutor(
                cursor_speed=self.settings.cursor_speed,
                takeover=TakeoverMonitor())
        if mode is Mode.BACKGROUND:
            from .uia import BackgroundExecutor
            return BackgroundExecutor(
                title=self.settings.private_target or None)
        from .executor_windows import DryRunExecutor
        return DryRunExecutor(cursor_speed=self.settings.cursor_speed)

    def _default_capture(self):
        try:
            import PIL  # noqa: F401
        except ImportError:
            self.log_fn('Pillow missing: planner gets no screenshot '
                        '(pip install "winfall[capture]")')
            return None
        if self.settings.private_target:
            from .capture import capture_window
            from .safety import is_broker_window
            if is_broker_window(self.settings.private_target):
                self.log_fn("private target is a broker/executor window: "
                            "capture refused")
                return None
            target = self.settings.private_target
            return lambda: capture_window(target)
        from .capture import capture_screen
        return capture_screen


def _needs_settings(message: str) -> bool:
    match = re.search(r"HTTP (\d{3})", message or "")
    if match and int(match.group(1)) in _SETTINGS_HTTP_CODES:
        return True
    return "No API key" in (message or "")


# --- GUI shell (tkinter; main thread only) -----------------------------------

class _AppShell:
    """Owns the tkinter root, orb, bubble, Settings window and polls.

    Worker threads never touch tkinter: state changes, bubbles,
    annotations and confirmations arrive through queues polled with
    ``after`` on the main thread.
    """

    def __init__(self, controller: AppController) -> None:
        import tkinter as tk
        self.tk = tk
        self.controller = controller
        self.ui_queue: queue.Queue = queue.Queue()
        self.root = tk.Tk()
        self.root.withdraw()  # the orb is the visible app
        self.root.title("Winfall")
        self._settings_window = None
        self._bubble_window = None
        self._annotation_window = None
        self._quit = False
        self.tray_icon = None
        orb = controller.orb
        orb.master = self.root
        orb.marshal = self.ui_queue.put
        orb.menu_builder = self._build_menu
        orb.on_click = controller.toggle_talk
        controller.bubble_fn = lambda text: self.ui_queue.put(
            lambda: self._show_bubble(text))
        controller.annotation_sink = lambda ann: self.ui_queue.put(
            lambda: self._draw_annotation(ann))
        controller.on_settings_needed = lambda _reason: self.ui_queue.put(
            self.open_settings)
        from .hotkey import PushToTalk
        self.ptt = PushToTalk()
        self._hotkey_warned = False
        self._esc_was_down = False

    # -- menu actions ---------------------------------------------------------
    def _dispatch(self, action: str) -> None:
        controller = self.controller
        if action == "talk":
            controller.toggle_talk()
        elif action == "settings":
            self.open_settings()
        elif action == "stop":
            controller.stop_session()
        elif action == "quit":
            self.quit()
        elif action.startswith("mode:"):
            controller.set_mode(action.split(":", 1)[1])
            controller.set_state("idle",
                                 f"mode: {controller.effective_mode().value}")

    def _build_menu(self, parent):
        tk = self.tk
        menu = tk.Menu(parent, tearoff=0)
        for label, action in self.controller.menu_items():
            if isinstance(action, list):  # Mode submenu
                submenu = tk.Menu(menu, tearoff=0)
                for mode_label, mode_value, checked in action:
                    submenu.add_command(
                        label=("● " if checked else "○ ") + mode_label,
                        command=lambda m=mode_value: self._dispatch(f"mode:{m}"))
                menu.add_cascade(label=label, menu=submenu)
            else:
                menu.add_command(
                    label=label,
                    command=lambda a=action: self._dispatch(a))
        return menu

    def quit(self) -> None:
        self._quit = True
        self.controller.stop_session()
        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        self.root.quit()

    # -- bubble / annotations ---------------------------------------------------
    def _show_bubble(self, text: str) -> None:
        tk = self.tk
        if self._bubble_window is not None:
            try:
                self._bubble_window.destroy()
            except Exception:
                pass
        window = tk.Toplevel(self.root)
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        label = tk.Label(window, text=text,
                         bg=self.controller.settings.companion_color,
                         fg="#ffffff", font=("Segoe UI", 12, "bold"),
                         padx=16, pady=10, wraplength=520, justify="left")
        label.pack()
        window.update_idletasks()
        x = max(0, (window.winfo_screenwidth() - window.winfo_reqwidth()) // 2)
        y = max(0, window.winfo_screenheight()
                - window.winfo_reqheight() - 110)
        window.geometry(f"+{x}+{y}")
        self._bubble_window = window
        window.after(6000, lambda: window.destroy()
                     if window.winfo_exists() else None)

    def _draw_annotation(self, annotation) -> None:
        tk = self.tk
        if self._annotation_window is not None:
            try:
                self._annotation_window.destroy()
            except Exception:
                pass
        window = tk.Toplevel(self.root)
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        try:
            window.attributes("-transparentcolor", "magenta")
            background = "magenta"
        except tk.TclError:
            background = "black"
        width, height = window.winfo_screenwidth(), window.winfo_screenheight()
        window.geometry(f"{width}x{height}+0+0")
        canvas = tk.Canvas(window, width=width, height=height,
                           bg=background, highlightthickness=0)
        canvas.pack()
        c, a = annotation.color, annotation.coords
        if annotation.kind == "circle":
            x, y, r = a
            canvas.create_oval(x - r, y - r, x + r, y + r,
                               outline=c, width=4)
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
        self._annotation_window = window
        window.after(3500, lambda: window.destroy()
                     if window.winfo_exists() else None)

    # -- Settings window ----------------------------------------------------------
    def open_settings(self, first_run: bool = False) -> None:
        if self._settings_window is not None \
                and self._settings_window.winfo_exists():
            self._settings_window.lift()
            self._settings_window.focus_force()
            return
        self._settings_window = _settings_window(
            self.controller, master=self.root, first_run=first_run)

    # -- polls ---------------------------------------------------------------------
    def _poll(self) -> None:
        if self._quit:
            return
        # UI work queued by worker threads.
        while True:
            try:
                fn = self.ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                log.exception("ui queue item failed")
        # Risky-action confirmation dialog.
        prompt = self.controller.confirm_bridge.poll()
        if prompt is not None:
            from tkinter import messagebox
            allowed = messagebox.askyesno(
                "Winfall — allow this action?", prompt, parent=self.root)
            self.controller.confirm_bridge.resolve(bool(allowed))
        self._poll_hotkey()
        self._poll_escape()
        self.root.after(30, self._poll)

    def _poll_hotkey(self) -> None:
        from .hotkey import HotkeyUnavailable
        try:
            edge = self.ptt.poll_once()
        except HotkeyUnavailable:
            if not self._hotkey_warned:
                self._hotkey_warned = True
                log.info("Ctrl+Space hotkey unavailable on this platform; "
                         "click the orb to talk")
            return
        if edge == "pressed":
            self.controller.hotkey_pressed()
        elif edge == "released":
            threading.Thread(target=self.controller.hotkey_released,
                             daemon=True, name="winfall-task").start()

    def _poll_escape(self) -> None:
        if sys.platform != "win32":
            return
        import ctypes
        down = bool(ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000)
        if down and not self._esc_was_down:
            if self.controller.escape_pressed(time.monotonic()):
                self.controller._notify("Stopped.")
        self._esc_was_down = down

    def run(self) -> None:
        controller = self.controller
        controller.start_session()
        controller.orb.set_state(
            "idle", "hold Ctrl+Space or click the orb")
        self.tray_icon = _start_tray(
            controller, dispatch=lambda a: self.ui_queue.put(
                lambda: self._dispatch(a)))
        if controller.needs_first_run():
            status = controller.key_status()
            log.info("first run: %s", status.describe())
            self.root.after(200, lambda: self.open_settings(first_run=True))
            threading.Thread(
                target=controller._notify,
                args=(f"Welcome to Winfall. I need an API key for "
                      f"{status.provider} to plan tasks — Settings is "
                      "open. Instant commands work without one.",),
                daemon=True).start()
        self.root.after(30, self._poll)
        self.root.mainloop()


def tray_available() -> bool:
    try:
        import pystray  # noqa: F401
        return True
    except ImportError:
        return False


def _start_tray(controller: AppController, dispatch=None):
    """Tray icon when pystray is installed; orb-only otherwise."""
    try:
        import pystray
        from PIL import Image, ImageDraw
    except ImportError:
        log.info('tray icon needs the [app] extra '
                 '(pip install "winfall[app]"); orb-only mode')
        return None
    dispatch = dispatch or (lambda action: None)
    image = Image.new("RGB", (64, 64), controller.settings.companion_color)
    draw = ImageDraw.Draw(image)
    draw.ellipse((8, 8, 56, 56), fill="#ffffff")

    def mode_item(label, mode_value):
        return pystray.MenuItem(
            label, lambda *_: dispatch(f"mode:{mode_value}"),
            checked=lambda _item, m=mode_value:
                controller.settings.mode == m)

    menu = pystray.Menu(
        pystray.MenuItem("Talk / stop", lambda *_: dispatch("talk")),
        pystray.MenuItem("Settings", lambda *_: dispatch("settings")),
        pystray.MenuItem("Mode", pystray.Menu(*[
            mode_item(label, mode.value) for mode, label in MODE_LABELS])),
        pystray.MenuItem("Stop session", lambda *_: dispatch("stop")),
        pystray.MenuItem("Quit", lambda *_: dispatch("quit")))
    icon = pystray.Icon("winfall", image, "Winfall", menu)
    threading.Thread(target=icon.run, daemon=True,
                     name="winfall-tray").start()
    return icon


def _settings_window(controller: AppController, master=None,
                     first_run: bool = False):
    """Settings form. Save persists (key -> app .env only) and closes."""
    import tkinter as tk
    from tkinter import filedialog, ttk

    from .providers import VENDORS
    from .settings import CURSOR_SPEEDS

    settings = controller.settings
    root = tk.Toplevel(master) if master is not None else tk.Tk()
    root.title("Winfall Settings")
    root.attributes("-topmost", True)
    frame = ttk.Frame(root, padding=14)
    frame.pack(fill="both", expand=True)
    vars_: dict = {}

    def row(label, widget):
        ttk.Label(frame, text=label).pack(anchor="w", pady=(8, 2))
        widget.pack(fill="x")
        return widget

    if first_run:
        ttk.Label(
            frame, wraplength=460, justify="left",
            text="Welcome to Winfall. Add an API key for your planner "
                 "model (NVIDIA by default), or point Winfall at an "
                 "env file that already holds one. The key is stored "
                 "only in Winfall's own .env file — never in "
                 "settings.toml, never logged. Instant commands "
                 "(scroll down, open notepad) work with no key."
        ).pack(anchor="w", pady=(0, 6))

    # Provider + model (easy switching is the point of this window).
    spec_vendor, _, spec_model = settings.planner_spec().partition(":")
    provider_var = tk.StringVar(
        value=spec_vendor if spec_vendor in PROVIDERS else settings.provider)
    vars_["provider"] = provider_var
    row("Planner provider",
        ttk.Combobox(frame, textvariable=provider_var, state="readonly",
                     values=list(PROVIDERS)))
    model_var = tk.StringVar(value=spec_model or settings.model)
    vars_["model"] = model_var
    row("Model", ttk.Entry(frame, textvariable=model_var))

    def _provider_changed(*_args):
        vendor = provider_var.get()
        default_model = VENDORS.get(vendor, (None, None, None))[2]
        known_defaults = {entry[2] for entry in VENDORS.values() if entry[2]}
        if default_model and (not model_var.get().strip()
                              or model_var.get().strip() in known_defaults):
            model_var.set(default_model)
        _refresh_status()

    provider_var.trace_add("write", _provider_changed)

    status0 = controller.key_status()
    key_label = ("API key (saved — leave blank to keep it)"
                 if status0.has_key and status0.needs_key
                 else "API key")
    key_var = tk.StringVar(value="")  # never prefilled with the value
    row(key_label, ttk.Entry(frame, textvariable=key_var, show="•"))

    env_file_var = tk.StringVar(value=settings.env_file)
    vars_["env_file"] = env_file_var
    ttk.Label(frame, text="…or env file holding the key (optional path)"
              ).pack(anchor="w", pady=(8, 2))
    env_row = ttk.Frame(frame)
    env_row.pack(fill="x")
    ttk.Entry(env_row, textvariable=env_file_var).pack(
        side="left", fill="x", expand=True)

    def _browse():
        chosen = filedialog.askopenfilename(
            title="Choose env file", parent=root)
        if chosen:
            env_file_var.set(chosen)

    ttk.Button(env_row, text="Browse…", command=_browse).pack(
        side="left", padx=(6, 0))

    mode_var = tk.StringVar(value=settings.mode)
    vars_["mode"] = mode_var
    row("Mode (background is the app default)",
        ttk.Combobox(frame, textvariable=mode_var, state="readonly",
                     values=[m.value for m in Mode]))
    drive_var = tk.BooleanVar(value=settings.drive_enabled)
    vars_["drive_enabled"] = drive_var
    ttk.Checkbutton(
        frame, variable=drive_var,
        text="Enable drive mode — Winfall will really move your mouse "
             "and type (off by default; Esc twice stops it)"
    ).pack(anchor="w", pady=(10, 2))
    for name, label in (("decider", "Decider (local | off | vendor:model)"),
                        ("private_target",
                         "Private target app (window title; blank = "
                         "full screen)"),
                        ("overlay_color", "Overlay colour (#rrggbb)"),
                        ("companion_color", "Companion colour (#rrggbb)")):
        var = tk.StringVar(value=getattr(settings, name))
        vars_[name] = var
        row(label, ttk.Entry(frame, textvariable=var))
    steps_var = tk.StringVar(value=str(settings.max_steps))
    row("Max planner steps per task",
        ttk.Entry(frame, textvariable=steps_var))
    speed_var = tk.StringVar(value=settings.cursor_speed)
    vars_["cursor_speed"] = speed_var
    row("Cursor speed",
        ttk.Combobox(frame, textvariable=speed_var, state="readonly",
                     values=list(CURSOR_SPEEDS)))
    for name, label in (("text_replies", "On-screen text replies"),
                        ("spoken_replies", "Spoken replies"),
                        ("confirm_risky",
                         "Ask before send/delete/pay (credential and "
                         "order refusals always apply)")):
        var = tk.BooleanVar(value=getattr(settings, name))
        vars_[name] = var
        ttk.Checkbutton(frame, variable=var, text=label).pack(
            anchor="w", pady=(8, 2))

    status = ttk.Label(frame, wraplength=460, justify="left")
    status.pack(anchor="w", pady=(12, 4))

    def _refresh_status():
        current = controller.key_status()
        status.configure(
            text=f"{current.describe()} · effective mode: "
                 f"{controller.effective_mode().value} · settings: "
                 f"{controller.settings_path}")

    _refresh_status()

    def save():
        try:
            max_steps = int(steps_var.get().strip())
        except ValueError:
            status.configure(text="Not saved: max steps must be a number.")
            return
        values = {name: var.get() for name, var in vars_.items()}
        values["max_steps"] = max_steps
        values["planner"] = ""  # provider/model fields now own the spec
        try:
            controller.apply_settings_form(values, api_key=key_var.get())
        except Exception as exc:
            status.configure(text=f"Not saved: {exc}")
            return
        key_var.set("")
        controller.set_state("idle", "hold Ctrl+Space or click the orb")
        root.destroy()

    buttons = ttk.Frame(frame)
    buttons.pack(fill="x", pady=(8, 0))
    ttk.Button(buttons, text="Save", command=save).pack(side="left")
    ttk.Button(buttons, text="Close", command=root.destroy).pack(
        side="left", padx=6)
    root.bind("<Escape>", lambda _e: controller.escape_pressed(
        time.monotonic()))
    if master is None:
        root.mainloop()
    return root


# --- entry point ----------------------------------------------------------------

def _setup_logging(app_dir: Path) -> Path:
    """Log to %APPDATA%\\Winfall\\winfall.log (pythonw has no console)."""
    app_dir.mkdir(parents=True, exist_ok=True)
    log_path = app_dir / "winfall.log"
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root_logger = logging.getLogger("winfall")
    root_logger.setLevel(logging.INFO)
    root_logger.addHandler(handler)
    if sys.stderr is not None:
        console = logging.StreamHandler(sys.stderr)
        console.setFormatter(logging.Formatter("winfall: %(message)s"))
        root_logger.addHandler(console)
    return log_path


def _message_box(text: str) -> None:
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo("Winfall", text, parent=root)
        root.destroy()
    except Exception:
        pass


def run_app(settings_path=None, env=None) -> int:
    """Launch the orb app. Second launch exits gracefully (single instance)."""
    from .instance import SingleInstanceLock
    from .settings import SettingsError
    from .voice import speak, transcribe_once

    path = (Path(settings_path) if settings_path
            else default_settings_path(env))
    app_dir = app_data_dir(path)
    try:
        _setup_logging(app_dir)
    except OSError:
        pass  # logging must never stop the app starting
    lock = SingleInstanceLock(app_dir / "winfall.lock")
    if not lock.acquire():
        log.info("Winfall is already running (pid %s); exiting",
                 lock.holder_pid)
        _message_box("Winfall is already running — look for the orb.")
        return 0
    speak_lock = threading.Lock()

    def speak_serialised(text: str) -> None:
        with speak_lock:
            speak(text)

    try:
        controller = AppController(
            settings_path=path, env=env,
            speak_fn=speak_serialised,
            transcribe_fn=lambda: transcribe_once(timeout=60))
    except SettingsError as exc:
        log.error("settings error: %s", exc)
        _message_box(f"Winfall settings problem:\n{exc}")
        lock.release()
        return 2
    status = controller.key_status()
    log.info("Winfall app starting: %s; mode=%s effective=%s "
             "drive_enabled=%s", status.describe(), controller.settings.mode,
             controller.effective_mode().value,
             controller.settings.drive_enabled)
    try:
        shell = _AppShell(controller)
    except Exception as exc:
        log.error("no display available: %s", exc)
        print(f"winfall app: no display available ({exc}). "
              "The CLI, MCP, talk and live modes work without the app.")
        lock.release()
        return 2
    try:
        shell.run()
    except KeyboardInterrupt:
        pass
    except Exception:
        log.exception("Winfall app crashed")
        raise
    finally:
        controller.stop_session()
        controller.orb.close()
        lock.release()
        log.info("Winfall app stopped")
    return 0
