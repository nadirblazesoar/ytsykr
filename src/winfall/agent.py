# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Agent loop: instant fast path, else capture -> planner -> safety -> executor."""
from __future__ import annotations

import json
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .capture import ChangeGate
from .commands import Command, CommandError, parse_command
from .instant import InstantMatcher
from .safety import Mode, SafetyGate, is_order_action


@dataclass
class RunResult:
    task: str
    executed: list[Command] = field(default_factory=list)
    blocked: list[tuple[Command, str]] = field(default_factory=list)
    summary: str = ""
    error: str = ""          # planner/executor failure, speakable, or ""
    turns: int = 0
    log_path: Path | None = None
    instant: bool = False


class Agent:
    def __init__(self, provider=None, executor=None, gate: SafetyGate | None = None,
                 capture_fn=None, max_turns: int = 25, log_dir="runs",
                 voice_enabled: bool = False, speak_fn=None, point_fn=None,
                 print_fn=print, trading_assistant=None,
                 trading_confirm=None, element_table_fn=None,
                 on_state=None, annotation_fn=None, text_reply_fn=None,
                 takeover=None, instant_matcher=None) -> None:
        from .executor_windows import DryRunExecutor

        self.provider = provider
        self.executor = executor or DryRunExecutor()
        self.gate = gate or SafetyGate(Mode.DRY_RUN)
        self.capture_fn = capture_fn
        self.max_turns = max_turns
        self.log_dir = Path(log_dir) if log_dir else None
        self.voice_enabled = voice_enabled
        self.speak_fn = speak_fn
        self.point_fn = point_fn
        self.print = print_fn
        self.trading_assistant = trading_assistant
        self.trading_confirm = trading_confirm
        # Background mode: callable returning the #N element table text.
        self.element_table_fn = element_table_fn
        # Companion hook: on_state(state, label) — thinking/working/done/…
        self.on_state = on_state
        self.annotation_fn = annotation_fn
        self.text_reply_fn = text_reply_fn
        self.takeover = takeover
        self.instant = instant_matcher or InstantMatcher()
        self._stop = threading.Event()
        self._change_gate = ChangeGate()

    def _state(self, state: str, label: str = "") -> None:
        if self.on_state is not None:
            try:
                self.on_state(state, label)
            except Exception:
                pass  # companion is cosmetic; never break a run

    def _elements_text(self) -> str | None:
        fn = self.element_table_fn
        if fn is None and hasattr(self.executor, "element_table"):
            fn = self.executor.element_table
        if fn is None:
            return None
        try:
            return fn() or None
        except Exception as exc:
            self.print(f"  (element table unavailable: {exc})")
            return None

    # -- stop handling --
    def stop(self) -> None:
        self._stop.set()
        self._state("paused", "stopped")

    def _watch_escape_twice(self) -> None:
        """Windows only: Esc twice within a second stops the run."""
        if sys.platform != "win32":
            return
        import ctypes

        get_state = ctypes.windll.user32.GetAsyncKeyState
        last_press = 0.0
        was_down = False
        while not self._stop.is_set():
            down = bool(get_state(0x1B) & 0x8000)
            if down and not was_down:
                now = time.monotonic()
                if now - last_press <= 1.0:
                    self._stop.set()
                    return
                last_press = now
            was_down = down
            time.sleep(0.03)

    # -- logging --
    def _open_log(self) -> Path | None:
        if self.log_dir is None:
            return None
        self.log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        return self.log_dir / f"run-{stamp}.jsonl"

    def _log(self, path, entry: dict) -> None:
        if path is None:
            return
        entry = {"ts": datetime.now().isoformat(timespec="milliseconds"), **entry}
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")

    # -- one command through the gate --
    def _dispatch(self, command: Command, task: str, result: RunResult,
                  log_path, timings: dict) -> bool:
        """Returns True when the task is finished (done command)."""
        started = time.perf_counter()
        decision = self.gate.check(command, task)
        if not decision.allowed:
            result.blocked.append((command, decision.reason))
            self.print(f"  blocked: {command} ({decision.reason})")
            self._log(log_path, {"task": task, "command": str(command),
                                 "allowed": False, "reason": decision.reason,
                                 **timings, "dispatch_ms": 0})
            return False
        note = ""
        if command.verb == "say":
            self.print(f"  say: {command.text}")
            if self.text_reply_fn is not None:
                self.text_reply_fn(command.text or "")
            elif self.voice_enabled and self.speak_fn:
                self.speak_fn(command.text or "")
        elif command.verb in ("circle", "arrow", "box", "note"):
            self.print(f"  {command.verb}: {command.args} {command.text or ''}")
            if self.annotation_fn is not None:
                self.annotation_fn(command)
        elif command.verb == "point":
            x, y = command.args
            self.print(f"  point: ({x}, {y}) {command.text}")
            if self.point_fn:
                self.point_fn(x, y, command.text or "")
        elif command.verb == "done":
            result.summary = command.text or ""
            self.print(f"  done: {result.summary}")
            self._state("done", result.summary)
        else:
            self._state("working", str(command))
            note = self.executor.execute(command)
            self.print(f"  {note}")
        result.executed.append(command)
        dispatch_ms = round((time.perf_counter() - started) * 1000, 2)
        self._log(log_path, {"task": task, "command": str(command),
                             "allowed": True, "reason": decision.reason,
                             "simulated": decision.simulated,
                             **timings, "dispatch_ms": dispatch_ms})
        return command.verb == "done"

    def run(self, task: str) -> RunResult:
        result = RunResult(task=task)
        log_path = self._open_log()
        result.log_path = log_path
        watcher = threading.Thread(target=self._watch_escape_twice, daemon=True)
        watcher.start()
        if self.takeover is not None and self.gate.mode is Mode.DRIVE:
            def _on_takeover(reason):
                self.print(f"  takeover: {reason}; stopping")
                self._stop.set()
            threading.Thread(target=self.takeover.watch,
                             args=(self._stop, _on_takeover),
                             daemon=True).start()
        try:
            # Trading profile first: stack/settings/journal commands are
            # instant (no model), and order actions are refused outright.
            if self.trading_assistant is not None:
                response = self.trading_assistant.handle(
                    task, confirm=self.trading_confirm)
                if response is not None:
                    result.instant = True
                    result.turns = 1
                    result.summary = response.text
                    self.print(response.text)
                    if self.voice_enabled and self.speak_fn:
                        self.speak_fn(response.text)
                    self._log(log_path, {"task": task, "command": "trading",
                                         "allowed": True,
                                         "reason": "trading instant command",
                                         "capture_ms": 0, "inference_ms": 0,
                                         "dispatch_ms": 0})
                    return result
            elif getattr(self.gate, "trading", False) and is_order_action(task):
                result.instant = True
                result.turns = 1
                result.summary = ("Refused: Winfall never places, modifies or "
                                  "closes trades; that is always your own "
                                  "action.")
                self.print(result.summary)
                return result

            instant = self.instant.match(task)
            if instant is not None:
                result.instant = True
                result.turns = 1
                self.print(f"instant (no model): {instant}")
                try:
                    self._dispatch(instant, task, result, log_path,
                                   {"capture_ms": 0, "inference_ms": 0})
                except Exception as exc:
                    result.error = str(exc)
                    result.summary = result.error
                    self._state("error", result.error)
                    return result
                if not result.summary:
                    result.summary = {
                        "open": f"Opening {instant.text}",
                        "scroll": "Scrolled",
                        "click_at_cursor": "Clicked",
                        "double_at_cursor": "Double-clicked",
                        "press": "Done",
                        "type": "Typed",
                    }.get(instant.verb, "Done")
                return result

            if self.provider is None:
                raise RuntimeError(
                    "This task needs a planner model. Set a provider key "
                    "(e.g. OPENROUTER_API_KEY) or use --provider ollama:<model> "
                    "for a local model. Instant commands need neither.")

            history: list[str] = []
            for turn in range(1, self.max_turns + 1):
                if self._stop.is_set():
                    result.summary = "stopped by user (Esc twice / takeover / stop)"
                    break
                result.turns = turn
                capture_ms, frame_b64 = 0.0, None
                capture_decision = self.gate.capture_decision()
                if not capture_decision.allowed:
                    # Broker/executor window in front: no screenshot leaves
                    # the machine; the planner works blind or not at all.
                    self.print(f"  {capture_decision.reason}")
                elif self.capture_fn is not None:
                    started = time.perf_counter()
                    frame = self.capture_fn()
                    capture_ms = round((time.perf_counter() - started) * 1000, 2)
                    if hasattr(self.executor, "scale"):
                        self.executor.scale = frame.scale
                    if self._change_gate.should_send(frame):
                        frame_b64 = frame.base64
                    else:
                        self.print("  (screen unchanged; frame not resent)")
                stream_started = time.perf_counter()
                finished = False
                self._state("thinking", task)
                elements_text = self._elements_text()
                try:
                    try:
                        stream = self.provider.stream_commands(
                            task, frame_b64, history,
                            elements_text=elements_text)
                    except TypeError:  # older/custom provider signature
                        stream = self.provider.stream_commands(
                            task, frame_b64, history)
                    lines = iter(stream)
                except Exception as exc:
                    result.error = str(exc)
                    result.summary = result.summary or result.error
                    self.print(f"  planner error: {exc}")
                    self._state("error", result.error)
                    break
                while True:
                    try:
                        line = next(lines)
                    except StopIteration:
                        break
                    except Exception as exc:
                        result.error = str(exc)
                        result.summary = result.summary or result.error
                        self.print(f"  planner error: {exc}")
                        self._state("error", result.error)
                        finished = True
                        break
                    if self._stop.is_set():
                        result.summary = "stopped by user (Esc twice / takeover / stop)"
                        finished = True
                        break
                    inference_ms = round(
                        (time.perf_counter() - stream_started) * 1000, 2)
                    try:
                        command = parse_command(line)
                    except CommandError as exc:
                        self.print(f"  skipped invalid planner line {line!r}: {exc}")
                        self._log(log_path, {"task": task, "command": line,
                                             "allowed": False, "reason": str(exc),
                                             "capture_ms": capture_ms,
                                             "inference_ms": inference_ms,
                                             "dispatch_ms": 0})
                        continue
                    history.append(str(command))
                    try:
                        dispatched_done = self._dispatch(
                            command, task, result, log_path,
                            {"capture_ms": capture_ms,
                             "inference_ms": inference_ms})
                    except Exception as exc:
                        result.error = str(exc)
                        result.summary = result.summary or result.error
                        self.print(f"  error: {exc}")
                        self._state("error", result.error)
                        finished = True
                        break
                    if dispatched_done:
                        finished = True
                        break
                if finished:
                    break
            else:
                result.summary = result.summary or f"stopped after {self.max_turns} turns"
            return result
        finally:
            self._stop.set()
