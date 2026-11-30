# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""MCP server over stdio: other agents observe/act through the safety gate.

Implements the Model Context Protocol tools surface (newline-delimited
JSON-RPC 2.0 on stdin/stdout) with the standard library only — no required
dependencies. Stdout is the protocol channel, so nothing here prints to it;
host logging goes through ``print_fn`` (default: silent).

Safety posture, stricter than the interactive CLI because there is no human
at a confirm prompt on this channel:

* The server starts in dry-run. ``drive``/``background`` (the acting modes)
  are refused unless the host constructed the server with
  ``allow_drive=True`` (the CLI's ``--allow-drive`` opt-in).
* The safety gate always runs with ``profile="trading"`` so the order and
  broker-window rules apply over MCP whatever profile was requested. The
  trading *assistant* (stack/settings/journal commands) is only wired in
  when ``profile="trading"``.
* Risky/confirm-required actions (send/delete/pay/submit/…), order actions
  and credential typing are refused outright in ``winfall_act`` — even in
  dry-run — because MCP has no confirmation channel to ask a human.
* Screenshots are never taken while a broker/executor window is in front.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import threading
from datetime import datetime, timezone

from . import __version__
from .agent import Agent
from .capture import CaptureUnavailable, capture_screen
from .commands import CommandError, parse_command
from .decider import LocalDecider, ModelDecider
from .executor_windows import DryRunExecutor, WindowsExecutor
from .overlay import show_point
from .providers import FakeProvider, make_provider, resolve_provider
from .safety import (
    DEFAULT_BROKER_PATTERNS,
    Mode,
    SafetyGate,
    is_broker_window,
    is_credential_text,
    is_order_action,
    is_risky_text,
)
from .trading import TradingAssistant, foreground_window_title, load_config

# Protocol revisions this server can speak; the client's version is echoed
# back when it is one of these, otherwise we answer with our default.
SUPPORTED_PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18")
DEFAULT_PROTOCOL = "2025-03-26"

_ACTING_MODES = (Mode.DRIVE, Mode.BACKGROUND)
_MODE_VALUES = [mode.value for mode in Mode]
# Verbs that act on the machine (pointer, keyboard, elements, app launch).
# ``move`` is included: moving the pointer into a broker window, or as part
# of an order task, is still acting. It is exempt from the risky check
# below, matching the safety gate's non-acting set.
_ACTING_VERBS = {
    "click", "double", "drag", "scroll", "type", "press", "open",
    "click_at_cursor", "double_at_cursor",
    "press_element", "focus_element", "type_element", "move",
}
_RISKY_VERBS = _ACTING_VERBS - {"move"}


class _InvalidParams(ValueError):
    """Bad tool/method params: JSON-RPC error -32602."""


def _text_result(text: str, is_error: bool = False,
                 extra_content: list | None = None) -> dict:
    content = [{"type": "text", "text": text}]
    if extra_content:
        content.extend(extra_content)
    return {"content": content, "isError": bool(is_error)}


def _json_result(payload, is_error: bool = False,
                 extra_content: list | None = None) -> dict:
    return _text_result(json.dumps(payload), is_error, extra_content)


def _require_str(args: dict, key: str, *, allow_empty: bool = False) -> str:
    value = args.get(key)
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise _InvalidParams(f"{key!r} is required and must be a non-empty string")
    return value


def _optional_str(args: dict, key: str) -> str | None:
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise _InvalidParams(f"{key!r} must be a string")
    return value


def _parse_mode(value) -> Mode:
    if isinstance(value, Mode):
        return value
    if not isinstance(value, str) or value not in _MODE_VALUES:
        raise _InvalidParams(
            f"'mode' must be one of {_MODE_VALUES}, got {value!r}")
    return Mode(value)


def _tool(name: str, description: str, properties: dict,
          required: list | None = None) -> dict:
    schema = {"type": "object", "properties": properties,
              "additionalProperties": False}
    if required:
        schema["required"] = required
    return {"name": name, "description": description, "inputSchema": schema}


_MODE_SCHEMA = {"type": "string", "enum": _MODE_VALUES,
                "description": "dry-run (default, executes nothing), guide "
                               "(point/say only), drive (real mouse/keyboard) "
                               "or background (UI Automation elements, "
                               "pointer stays put). Acting modes need the "
                               "server started with --allow-drive."}

TOOLS = [
    _tool("winfall_observe",
          "Observe the desktop: current mode, foreground window title, task "
          "list, and a screenshot image when capture is available. No "
          "screenshot is taken while a broker/executor window is in front.",
          {}),
    _tool("winfall_run_task",
          "Start a task in the background and return its task_id at once. "
          "Instant commands and (trading profile) stack commands need no "
          "model; other tasks use the planner provider. Poll "
          "winfall_task_status for the result. One task runs at a time.",
          {"text": {"type": "string", "description": "the task, in words"},
           "mode": _MODE_SCHEMA,
           "provider": {"type": "string",
                        "description": "planner spec vendor:model, e.g. "
                                       "openrouter:anthropic/claude-haiku-4.5 "
                                       "or ollama:llama3.2-vision"}},
          required=["text"]),
    _tool("winfall_task_status",
          "Status and result of one task: running|done|error|stopped, "
          "summary, executed and blocked commands.",
          {"task_id": {"type": "string"}}, required=["task_id"]),
    _tool("winfall_tasks", "List all tasks this server has run.", {}),
    _tool("winfall_act",
          "Execute raw winfall command lines (click X Y, type \"text\", "
          "press ctrl+t, press #N, …) through the safety gate in the "
          "server's current mode. Order actions, credential typing and "
          "risky/confirm-required actions are always refused over MCP; "
          "acting verbs are refused while a broker/executor window is in "
          "front. Pass 'task' for context so order/risky intent is judged "
          "against the goal, not just the line.",
          {"lines": {"type": "array", "items": {"type": "string"},
                     "description": "command lines, one command each"},
           "command": {"type": "string",
                       "description": "a single command line (alternative "
                                      "to lines)"},
           "task": {"type": "string",
                    "description": "what these commands are for (context "
                                   "for the safety checks)"}}),
    _tool("winfall_decide",
          "Answer a bounded yes/no question locally (no model): kind "
          "addressed (is this speech addressed to winfall?), risky (does "
          "this mention an irreversible/credential action?) or done (does "
          "the context observation show the task finished?).",
          {"kind": {"type": "string",
                    "enum": ["addressed", "risky", "done"]},
           "text": {"type": "string"},
           "context": {"type": "string",
                       "description": "observation text, for kind=done"}},
          required=["kind", "text"]),
    _tool("winfall_point",
          "Show a guide marker at screenshot coordinates (x, y) with an "
          "optional label. Always allowed: it never acts on the machine.",
          {"x": {"type": "integer", "minimum": 0},
           "y": {"type": "integer", "minimum": 0},
           "label": {"type": "string"}},
          required=["x", "y"]),
    _tool("winfall_stop", "Stop the currently running task, if any.", {}),
    _tool("winfall_set_mode",
          "Set the server mode for subsequent tasks/act calls. Only while "
          "no task is running; drive/background need --allow-drive.",
          {"mode": _MODE_SCHEMA}, required=["mode"]),
]


class WinfallMCPServer:
    """MCP tools over an Agent + SafetyGate, one task at a time.

    ``executor_factory(mode)`` and ``provider_factory(spec)`` are host/test
    injection points: when given they replace the built-in executor/provider
    construction for every mode/spec (the host owns what they return).
    ``capture_fn`` returns a Frame-like object (``.base64/.width/.height``);
    ``foreground_title_fn`` returns the foreground window title;
    ``point_fn(x, y, label)`` shows a guide marker.
    """

    def __init__(self, allow_drive: bool = False, profile: str = "default",
                 provider_spec: str | None = None, capture_fn=None,
                 foreground_title_fn=None, executor_factory=None,
                 trading_assistant=None, point_fn=None, log_dir=None,
                 print_fn=lambda *a: None, provider_factory=None,
                 elements_fn=None, decider_spec: str = "local",
                 private_target: str = "") -> None:
        if profile not in ("default", "trading"):
            raise ValueError(
                f"unknown profile {profile!r}; choose 'default' or 'trading'")
        self.allow_drive = bool(allow_drive)
        self.profile = profile
        self.provider_spec = provider_spec
        self.capture_fn = capture_fn
        self.foreground_title_fn = foreground_title_fn or foreground_window_title
        self.executor_factory = executor_factory
        self.provider_factory = provider_factory
        self.elements_fn = elements_fn
        self.point_fn = point_fn
        self.log_dir = log_dir
        self.print_fn = print_fn
        self._decider = ModelDecider(decider_spec)
        self.private_target = private_target
        self._lock = threading.Lock()
        self._mode = Mode.DRY_RUN
        self._tasks: dict[str, dict] = {}
        self._task_counter = 0
        self._current_agent: Agent | None = None
        self._current_task_id: str | None = None

        # Trading assistant: only for the trading profile. The gate below
        # still enforces trading safety rules for every profile.
        self._broker_patterns = DEFAULT_BROKER_PATTERNS
        self._trading_assistant = None
        self._own_trading_assistant = False
        self._trading_note = "not enabled (profile is not 'trading')"
        if profile == "trading":
            if trading_assistant is not None:
                self._trading_assistant = trading_assistant
                self._trading_note = "ready (injected)"
                config = getattr(trading_assistant, "config", None)
                patterns = getattr(config, "broker_patterns", None)
                if patterns:
                    self._broker_patterns = tuple(patterns)
            else:
                try:
                    config = load_config()
                    self._trading_assistant = TradingAssistant(
                        config, dry_run=True)
                    self._own_trading_assistant = True
                    self._broker_patterns = tuple(config.broker_patterns)
                    self._trading_note = "ready"
                except Exception as exc:  # config unreadable: run without it
                    self._trading_assistant = None
                    self._trading_note = f"unavailable: {exc}"

    # -- JSON-RPC plumbing --------------------------------------------------

    def handle_message(self, msg: dict) -> dict | None:
        """Handle one JSON-RPC message; None means no reply (notification)."""
        if not isinstance(msg, dict):
            return self._error(None, -32600, "Invalid Request: not an object")
        method = msg.get("method")
        if "id" not in msg:
            # Notification: never replied to, and never given side effects
            # beyond the lifecycle no-ops (notifications/initialized, …).
            return None
        msg_id = msg.get("id")
        if not isinstance(method, str) or not method:
            return self._error(msg_id, -32600,
                               "Invalid Request: 'method' must be a string")
        params = msg.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return self._error(msg_id, -32602, "Invalid params: not an object")
        try:
            if method == "initialize":
                result = self._initialize(params)
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                result = self._call_tool(params)
            else:
                return self._error(msg_id, -32601,
                                   f"Method not found: {method}")
        except _InvalidParams as exc:
            return self._error(msg_id, -32602, f"Invalid params: {exc}")
        except Exception as exc:  # never let one message kill the server
            return self._error(msg_id, -32603,
                               f"Internal error: {type(exc).__name__}: {exc}")
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def _error(msg_id, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id,
                "error": {"code": code, "message": message}}

    def serve(self, stdin=None, stdout=None) -> int:
        """Serve newline-delimited JSON-RPC until EOF. Returns reply count."""
        stdin = sys.stdin if stdin is None else stdin
        stdout = sys.stdout if stdout is None else stdout
        replies = 0
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                response = self._error(None, -32700, "Parse error")
            else:
                if isinstance(msg, dict):
                    response = self.handle_message(msg)
                else:  # batches/arrays are not part of MCP
                    response = self._error(
                        None, -32600, "Invalid Request: expected one object")
            if response is None:
                continue
            try:
                stdout.write(json.dumps(response) + "\n")
                stdout.flush()
            except BrokenPipeError:
                break
            replies += 1
        return replies

    def _initialize(self, params: dict) -> dict:
        requested = params.get("protocolVersion")
        version = (requested if requested in SUPPORTED_PROTOCOLS
                   else DEFAULT_PROTOCOL)
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "winfall", "version": __version__},
        }

    # -- tool dispatch ------------------------------------------------------

    def _call_tool(self, params: dict) -> dict:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise _InvalidParams("'name' is required and must be a string")
        args = params.get("arguments")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            raise _InvalidParams("'arguments' must be an object")
        handlers = {
            "winfall_observe": self._tool_observe,
            "winfall_run_task": self._tool_run_task,
            "winfall_task_status": self._tool_task_status,
            "winfall_tasks": self._tool_tasks,
            "winfall_act": self._tool_act,
            "winfall_decide": self._tool_decide,
            "winfall_point": self._tool_point,
            "winfall_stop": self._tool_stop,
            "winfall_set_mode": self._tool_set_mode,
        }
        handler = handlers.get(name)
        if handler is None:
            return _text_result(f"unknown tool: {name}", is_error=True)
        return handler(args)

    # -- shared helpers -----------------------------------------------------

    def _foreground_title(self) -> str:
        try:
            return self.foreground_title_fn() or ""
        except Exception:
            return ""

    def _make_gate(self, mode: Mode, executor=None) -> SafetyGate:
        # profile="trading" ALWAYS over MCP: order + broker rules apply
        # even when the host asked for the default profile. confirm=None:
        # there is no human confirm channel here, so the gate blocks
        # risky actions in acting modes instead of asking.
        target_title_fn = None
        if mode is Mode.BACKGROUND and hasattr(executor, "window_title"):
            target_title_fn = lambda: executor.window_title  # noqa: E731
        return SafetyGate(mode, confirm=None, profile="trading",
                          broker_patterns=self._broker_patterns,
                          foreground_title_fn=self.foreground_title_fn,
                          target_title_fn=target_title_fn)

    def _make_executor(self, mode: Mode):
        """Executor for a mode; raises RuntimeError with a clear message."""
        if self.executor_factory is not None:
            return self.executor_factory(mode)
        if mode in (Mode.DRY_RUN, Mode.GUIDE):
            return DryRunExecutor()
        if mode is Mode.DRIVE:
            return WindowsExecutor()  # raises off Windows, clearly
        # Background: UI Automation lives in .uia (optional at import time
        # so dry-run/guide/drive never pay for it).
        try:
            from .uia import BackgroundExecutor
        except ImportError as exc:
            raise RuntimeError(
                "background mode unavailable: the UI Automation backend "
                f"(winfall.uia) could not be imported: {exc}") from None
        try:
            return BackgroundExecutor()
        except RuntimeError as exc:
            raise RuntimeError(
                f"background mode unavailable: {exc}") from None

    def _resolve_provider(self, spec: str | None):
        """(provider, note). Provider is None when no key/spec is usable;
        instant and trading commands still work, planner tasks then fail
        honestly in their task status."""
        if self.provider_factory is not None:
            try:
                return self.provider_factory(spec), None
            except Exception as exc:
                return None, f"provider factory failed: {exc}"
        if spec and spec.split(":", 1)[0].strip().lower() == "fake":
            return FakeProvider(), None
        try:
            config = resolve_provider(spec)
        except ValueError as exc:
            return None, f"provider unavailable: {exc}"
        if not config.has_key:
            return None, (f"no API key ({config.key_env} is not set); "
                          "instant/trading commands still work")
        return make_provider(spec or self.provider_spec), None

    def _agent_capture_fn(self):
        if self.capture_fn is not None:
            return self.capture_fn
        # Planner gets no screenshot (rather than a hard failure) when
        # Pillow is missing; observe reports the same gap in words.
        if importlib.util.find_spec("PIL") is None:
            return None
        return capture_screen

    def _task_view(self, record: dict) -> dict:
        return {
            "id": record["id"],
            "text": record["text"],
            "mode": record["mode"],
            "status": record["status"],
            "summary": record["summary"],
            "executed": list(record["executed"]),
            "blocked": [dict(item) for item in record["blocked"]],
            "instant": record["instant"],
            "error": record["error"],
            "provider_note": record["provider_note"],
            "created_at": record["created_at"],
        }

    def _running_record(self) -> dict | None:
        if self._current_task_id is None:
            return None
        record = self._tasks.get(self._current_task_id)
        if record is not None and record["status"] == "running":
            return record
        return None

    # -- tools --------------------------------------------------------------

    def _tool_observe(self, args: dict) -> dict:
        title = self._foreground_title()
        broker = is_broker_window(title, self._broker_patterns)
        with self._lock:
            mode = self._mode
            tasks = [{"id": r["id"], "status": r["status"], "mode": r["mode"]}
                     for r in self._tasks.values()]
        payload = {
            "mode": mode.value,
            "allow_drive": self.allow_drive,
            "profile": self.profile,
            "foreground_title": title,
            "broker_foreground": broker,
            "trading_assistant": self._trading_note,
            "tasks": tasks,
        }
        extra = None
        if broker:
            # Privacy: do not even take the screenshot.
            payload["screenshot"] = (
                "refused: broker/executor window in foreground; "
                "no screenshot taken")
        else:
            capture = self.capture_fn
            if capture is None and self.private_target:
                from .capture import capture_window
                target = self.private_target
                capture = lambda: capture_window(target)  # noqa: E731
                payload["private_target"] = target
            capture = capture or capture_screen
            try:
                frame = capture()
                data = frame.base64
                if not isinstance(data, str) or not data:
                    raise CaptureUnavailable("capture returned no image data")
            except CaptureUnavailable as exc:
                payload["screenshot"] = f"unavailable: {exc}"
            except Exception as exc:
                payload["screenshot"] = (
                    f"unavailable: {type(exc).__name__}: {exc}")
            else:
                payload["screenshot"] = "included"
                payload["screenshot_width"] = getattr(frame, "width", None)
                payload["screenshot_height"] = getattr(frame, "height", None)
                extra = [{"type": "image", "data": data,
                          "mimeType": "image/jpeg"}]
        if mode is Mode.BACKGROUND and not broker:
            # Background clients act on #N elements; give them the table.
            try:
                if self.elements_fn is not None:
                    window_title, table = self.elements_fn()
                else:
                    from .uia import format_element_table, list_elements
                    window_title, elements = list_elements()
                    table = format_element_table(elements)
                payload["target_window"] = window_title
                payload["elements"] = table
            except Exception as exc:
                payload["elements"] = f"unavailable: {exc}"
        return _json_result(payload, extra_content=extra)

    def _tool_run_task(self, args: dict) -> dict:
        text = _require_str(args, "text")
        provider_arg = _optional_str(args, "provider")
        with self._lock:
            mode = (_parse_mode(args["mode"]) if "mode" in args
                    else self._mode)
            running = self._running_record()
        if running is not None:
            return _text_result(
                f"task {running['id']} is already running; wait for it or "
                "winfall_stop it first (one screen, one task at a time)",
                is_error=True)
        if mode in _ACTING_MODES and not self.allow_drive:
            return _text_result(
                f"refused: {mode.value} mode really acts and this MCP "
                "server was not started with --allow-drive; nothing was run",
                is_error=True)
        try:
            executor = self._make_executor(mode)
        except Exception as exc:
            return _text_result(f"refused: {exc}", is_error=True)
        provider, provider_note = self._resolve_provider(
            provider_arg or self.provider_spec)
        gate = self._make_gate(mode, executor)
        trading_assistant = None
        if self.profile == "trading":
            trading_assistant = self._trading_assistant
            if trading_assistant is not None and self._own_trading_assistant:
                # Stack control is live only in an acting mode; a dry-run
                # or guide task must not really start/close apps.
                trading_assistant.dry_run = mode not in _ACTING_MODES
        point_fn = self.point_fn
        if point_fn is None and mode is Mode.GUIDE:
            point_fn = show_point
        agent = Agent(provider=provider, executor=executor, gate=gate,
                      capture_fn=self._agent_capture_fn(),
                      log_dir=self.log_dir, print_fn=self.print_fn,
                      point_fn=point_fn,
                      trading_assistant=trading_assistant,
                      trading_confirm=None)
        with self._lock:
            if self._running_record() is not None:  # lost a race
                return _text_result(
                    "refused: another task started first; nothing was run",
                    is_error=True)
            self._task_counter += 1
            task_id = f"task-{self._task_counter}"
            record = {
                "id": task_id, "text": text, "mode": mode.value,
                "status": "running", "summary": "", "executed": [],
                "blocked": [], "instant": False, "error": None,
                "provider_note": provider_note,
                "created_at": datetime.now(timezone.utc).isoformat(
                    timespec="seconds"),
                "_stop_requested": False,
            }
            self._tasks[task_id] = record
            self._current_agent = agent
            self._current_task_id = task_id
        thread = threading.Thread(
            target=self._run_task_thread, args=(record, agent, text),
            name=f"winfall-{task_id}", daemon=True)
        thread.start()
        return _json_result({"task_id": task_id, "status": "running",
                             "mode": mode.value, "text": text,
                             "provider_note": provider_note})

    def _run_task_thread(self, record: dict, agent: Agent, text: str) -> None:
        try:
            result = agent.run(text)
        except Exception as exc:
            with self._lock:
                record["error"] = f"{type(exc).__name__}: {exc}"
                record["summary"] = record["summary"] or record["error"]
                record["status"] = ("stopped" if record["_stop_requested"]
                                    else "error")
        else:
            with self._lock:
                record["executed"] = [str(c) for c in result.executed]
                record["blocked"] = [
                    {"command": str(command), "reason": reason}
                    for command, reason in result.blocked]
                record["instant"] = bool(result.instant)
                record["summary"] = result.summary
                if getattr(result, "error", ""):
                    record["error"] = result.error
                record["status"] = ("stopped" if record["_stop_requested"]
                                    else "error" if record.get("error")
                                    else "done")
        finally:
            with self._lock:
                if self._current_task_id == record["id"]:
                    self._current_task_id = None
                    self._current_agent = None

    def _tool_task_status(self, args: dict) -> dict:
        task_id = _require_str(args, "task_id")
        with self._lock:
            record = self._tasks.get(task_id)
            view = self._task_view(record) if record is not None else None
        if view is None:
            return _text_result(f"unknown task_id: {task_id}", is_error=True)
        return _json_result(view)

    def _tool_tasks(self, args: dict) -> dict:
        with self._lock:
            views = [self._task_view(r) for r in self._tasks.values()]
        return _json_result({"tasks": views})

    def _tool_stop(self, args: dict) -> dict:
        with self._lock:
            record = self._running_record()
            agent = self._current_agent
            if record is not None:
                record["_stop_requested"] = True
                record["status"] = "stopped"
        if record is None or agent is None:
            return _json_result({"stopped": False,
                                 "reason": "no task is running"})
        agent.stop()
        return _json_result({"stopped": True, "task_id": record["id"]})

    def _tool_set_mode(self, args: dict) -> dict:
        if "mode" not in args:
            raise _InvalidParams("'mode' is required")
        mode = _parse_mode(args["mode"])
        with self._lock:
            running = self._running_record()
            previous = self._mode
            if running is None and not (
                    mode in _ACTING_MODES and not self.allow_drive):
                self._mode = mode
        if running is not None:
            return _text_result(
                f"refused: task {running['id']} is running; stop it or "
                "wait before changing mode", is_error=True)
        if mode in _ACTING_MODES and not self.allow_drive:
            return _text_result(
                f"refused: {mode.value} mode really acts and this MCP "
                "server was not started with --allow-drive; mode unchanged "
                f"({previous.value})", is_error=True)
        return _json_result({"mode": mode.value,
                             "previous_mode": previous.value})

    def _tool_act(self, args: dict) -> dict:
        lines: list[str] = []
        command = _optional_str(args, "command")
        if command is not None:
            lines.append(command)
        raw_lines = args.get("lines")
        if raw_lines is not None:
            if (not isinstance(raw_lines, list)
                    or not all(isinstance(item, str) for item in raw_lines)):
                raise _InvalidParams("'lines' must be an array of strings")
            lines.extend(raw_lines)
        if not lines:
            raise _InvalidParams(
                "give 'lines' (array of command strings) or 'command'")
        task = _optional_str(args, "task") or ""
        with self._lock:
            mode = self._mode
            running = self._running_record()
        if running is not None:
            return _text_result(
                f"refused: task {running['id']} is running; act would "
                "fight it for the screen", is_error=True)
        if mode in _ACTING_MODES and not self.allow_drive:
            return _text_result(
                f"refused: server is in {mode.value} mode but was not "
                "started with --allow-drive; nothing was executed",
                is_error=True)
        try:
            executor = self._make_executor(mode)
        except Exception as exc:
            return _text_result(f"refused: {exc}", is_error=True)
        gate = self._make_gate(mode, executor)
        title = self._foreground_title()
        broker_front = is_broker_window(title, self._broker_patterns)

        results = []
        halted = False
        for line in lines:
            entry = {"line": line, "verb": None, "allowed": False,
                     "status": "blocked", "reason": "", "note": None}
            results.append(entry)
            if halted:
                entry["status"] = "skipped"
                entry["reason"] = "skipped: an earlier line was blocked"
                continue
            try:
                cmd = parse_command(line)
            except CommandError as exc:
                entry["reason"] = f"invalid command: {exc}"
                halted = True
                continue
            entry["verb"] = cmd.verb
            refusal = self._act_refusal(cmd, task, broker_front)
            if refusal is None:
                decision = gate.check(cmd, task)
                if not decision.allowed:
                    refusal = decision.reason
                else:
                    entry["reason"] = decision.reason
            if refusal is not None:
                entry["reason"] = refusal
                halted = True
                continue
            try:
                note = executor.execute(cmd)
                if cmd.verb == "point":
                    point_fn = self.point_fn or (
                        show_point if mode is Mode.GUIDE else None)
                    if point_fn is not None:
                        shown = point_fn(cmd.args[0], cmd.args[1],
                                         cmd.text or "")
                        note = f"{note}; overlay shown={bool(shown)}"
            except Exception as exc:
                entry["status"] = "error"
                entry["reason"] = f"executor failed: {type(exc).__name__}: {exc}"
                halted = True
                continue
            entry["allowed"] = True
            entry["status"] = "executed"
            entry["note"] = note
        is_error = any(not entry["allowed"] for entry in results)
        return _json_result(
            {"mode": mode.value, "task": task, "results": results},
            is_error=is_error)

    @staticmethod
    def _act_refusal(cmd, task: str, broker_front: bool) -> str | None:
        """MCP-only refusals that apply even where the gate would simulate
        or ask a human: there is no confirm channel on this transport."""
        if cmd.verb not in _ACTING_VERBS:
            return None
        if is_order_action(task) or is_order_action(cmd.text or ""):
            return ("refused: Winfall never places, modifies or closes "
                    "trades; that is always your own action")
        if cmd.verb in ("type", "type_element") and (
                is_credential_text(cmd.text or "")
                or is_credential_text(task)):
            return "refused: typing credentials/OTP is never allowed"
        if broker_front:
            return ("refused: broker/executor window in front; guide mode "
                    "(point/say) only, never acting input over MCP")
        if cmd.verb in _RISKY_VERBS:
            # 'press delete' carries its risk in the key name, not text.
            risky_text = " ".join(filter(None, [
                task, cmd.text or "",
                cmd.raw if cmd.verb == "press" else ""]))
            if is_risky_text(risky_text):
                return ("refused: risky/confirm-required action (send, "
                        "delete, pay, submit, …) cannot be confirmed over "
                        "MCP; a human must do or approve it in the app")
        return None

    def _tool_decide(self, args: dict) -> dict:
        kind = args.get("kind")
        if kind not in ("addressed", "risky", "done"):
            raise _InvalidParams(
                f"'kind' must be addressed|risky|done, got {kind!r}")
        text = _require_str(args, "text", allow_empty=True)
        context = _optional_str(args, "context") or ""
        answer = self._decider.answer(kind, text, context)
        return _json_result({"kind": kind, "value": answer.value,
                             "reason": answer.reason})

    def _tool_point(self, args: dict) -> dict:
        coords = {}
        for key in ("x", "y"):
            value = args.get(key)
            if isinstance(value, bool) or not isinstance(value, int):
                raise _InvalidParams(f"{key!r} must be an integer")
            if value < 0:
                raise _InvalidParams(f"{key!r} must be >= 0")
            coords[key] = value
        label = _optional_str(args, "label") or ""
        point_fn = self.point_fn or show_point
        try:
            shown = point_fn(coords["x"], coords["y"], label)
        except Exception as exc:
            return _text_result(
                f"point failed: {type(exc).__name__}: {exc}", is_error=True)
        return _json_result({**coords, "label": label,
                             "shown": True if shown is None else bool(shown)})


# --- HTTP transport ---------------------------------------------------------
# Same tools/gate as stdio, for clients that speak MCP over HTTP.
# Bearer token required (WINFALL_MCP_TOKEN); localhost bind enforced
# unless allow_remote; reserved ports 8766/8877 refused.

import hmac as _hmac
import os as _os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def serve_http(server: WinfallMCPServer, bind: str = "127.0.0.1:8770",
               token: str | None = None, allow_remote: bool = False,
               env=None):
    """Run the MCP HTTP transport. Returns the HTTPServer (blocking
    serve_forever is the caller's choice, so tests can run it threaded)."""
    from .brain_server import parse_bind
    env = _os.environ if env is None else env
    token = token or env.get("WINFALL_MCP_TOKEN") or ""
    if not token:
        raise ValueError(
            "MCP HTTP needs a bearer token: set WINFALL_MCP_TOKEN "
            "(refusing to serve unauthenticated control)")
    host, port = parse_bind(bind, allow_remote=allow_remote)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):  # keep stdout/stderr clean
            pass

        def _reply(self, status, payload):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            supplied = self.headers.get("Authorization", "")
            if not _hmac.compare_digest(supplied, f"Bearer {token}"):
                self._reply(401, {"error": "unauthorized: bearer token "
                                           "required"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                message = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._reply(400, {"jsonrpc": "2.0", "id": None, "error": {
                    "code": -32700, "message": "Parse error"}})
                return
            response = server.handle_message(message)
            if response is None:  # notification
                self._reply(202, {"ok": True})
            else:
                self._reply(200, response)

        def do_GET(self):
            self._reply(405, {"error": "POST JSON-RPC to this endpoint"})

    return ThreadingHTTPServer((host, port), Handler)
