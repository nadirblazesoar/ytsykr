# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Live mode (preview): realtime voice + screen session.

Like Freefall's Live preview and Skydive's continuous session: a
realtime model hears you, watches change-gated screen frames
(~1 fps while you talk, fewer when idle) and acts through tool calls
that map onto the Winfall command grammar — every action still passes
the safety gate. Barge-in: new speech cancels pending actions.
Dry-run by default; drive/background need explicit enable, exactly
like the other modes. Labelled preview: realtime APIs change fast.

Transports are injectable. The default transport is a stdlib
WebSocket client (wsproto); protocol/event handling is unit-tested
with a fake transport, no network.
"""
from __future__ import annotations

import base64
import json
import os
import socket
import ssl
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from .capture import ChangeGate
from .commands import CommandError, parse_command
from .executor_windows import DryRunExecutor
from .safety import Mode, SafetyGate

LIVE_PROVIDERS = {
    "openai-realtime": {
        "url": "wss://api.openai.com/v1/realtime?model=gpt-realtime",
        "key_env": "OPENAI_API_KEY",
    },
    "gemini-live": {
        "url": "wss://generativelanguage.googleapis.com/ws/"
               "google.ai.generativelanguage.v1beta."
               "GenerativeService.BidiGenerateContent",
        "key_env": "GEMINI_API_KEY",
    },
}

# Tool the realtime model calls; arguments are winfall command lines.
LIVE_TOOL = {
    "type": "function",
    "name": "winfall_act",
    "description": "Act on the Windows desktop with winfall command "
                   "lines (click X Y, type \"text\", press ctrl+t, "
                   "press #N, circle X Y R, note X Y \"text\", "
                   "say \"reply\", done \"summary\"). One command per line.",
    "parameters": {
        "type": "object",
        "properties": {
            "lines": {"type": "array", "items": {"type": "string"}},
            "task": {"type": "string"},
        },
        "required": ["lines"],
    },
}


class LiveUnavailable(RuntimeError):
    pass


class FrameRateGate:
    """~1 fps while speaking, slower idle; unchanged frames dropped."""

    def __init__(self, speaking_interval: float = 1.0,
                 idle_interval: float = 4.0, clock=time.monotonic) -> None:
        self.speaking_interval = speaking_interval
        self.idle_interval = idle_interval
        self._clock = clock
        self._last_sent: float | None = None
        self._change = ChangeGate()

    def should_send(self, frame, speaking: bool) -> bool:
        now = self._clock()
        interval = (self.speaking_interval if speaking
                    else self.idle_interval)
        if self._last_sent is not None and now - self._last_sent < interval:
            return False
        if not self._change.should_send(frame):
            return False
        self._last_sent = now
        return True


@dataclass
class LiveResult:
    executed: list = field(default_factory=list)
    blocked: list = field(default_factory=list)
    cancelled: int = 0
    transcript: list = field(default_factory=list)
    spoken: list = field(default_factory=list)


class LiveSession:
    """One realtime session over an injectable transport.

    Transport interface: ``send(dict)``, ``recv() -> dict | None``
    (None = closed), ``close()``. Events understood (normalised from
    both providers): user_speech_started (barge-in), transcript
    {text, final}, tool_call {name, arguments{lines, task}},
    audio_reply {text} / response_text {text}, error {message}.
    """

    def __init__(self, transport, gate: SafetyGate | None = None,
                 executor=None, capture_fn=None, speak_fn=None,
                 print_fn=print, log_path=None, clock=time.monotonic,
                 annotation_fn=None) -> None:
        self.transport = transport
        self.gate = gate or SafetyGate(Mode.DRY_RUN)
        self.executor = executor or DryRunExecutor()
        self.capture_fn = capture_fn
        self.speak_fn = speak_fn
        self.print = print_fn
        self.log_path = Path(log_path) if log_path else None
        self.frame_gate = FrameRateGate(clock=clock)
        self.annotation_fn = annotation_fn
        self.result = LiveResult()
        self._generation = 0          # barge-in increments this
        self._pending: list = []      # (generation, command, task)
        self._speaking = False
        self._stop = threading.Event()

    # -- outbound ---------------------------------------------------------
    def send_audio(self, pcm_bytes: bytes) -> None:
        self.transport.send({
            "type": "input_audio",
            "audio": base64.b64encode(pcm_bytes).decode("ascii")})

    def send_screen_frame(self, speaking: bool | None = None) -> bool:
        """Capture + send one frame if the rate/change gate allows."""
        if self.capture_fn is None:
            return False
        if not self.gate.capture_decision().allowed:
            return False  # broker window: no screenshot, ever
        frame = self.capture_fn()
        if not self.frame_gate.should_send(
                frame, self._speaking if speaking is None else speaking):
            return False
        self.transport.send({"type": "input_image",
                             "image": frame.base64,
                             "width": frame.width, "height": frame.height})
        return True

    def send_text(self, text: str) -> None:
        self.transport.send({"type": "input_text", "text": text})

    def stop(self) -> None:
        self._stop.set()
        try:
            self.transport.close()
        except Exception:
            pass

    # -- inbound ------------------------------------------------------------
    def _log(self, entry: dict) -> None:
        self.result.transcript.append(entry)
        if self.log_path is not None:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")

    def queue_tool_call(self, lines, task: str = "") -> int:
        queued = 0
        for line in lines or []:
            try:
                command = parse_command(str(line))
            except CommandError as exc:
                self.result.blocked.append((str(line), f"invalid: {exc}"))
                continue
            self._pending.append((self._generation, command, task))
            queued += 1
        return queued

    def barge_in(self) -> int:
        """New user speech: cancel everything not yet executed."""
        self._generation += 1
        cancelled = len(self._pending)
        self.result.cancelled += cancelled
        self._pending.clear()
        self.transport.send({"type": "response_cancel"})
        return cancelled

    def drain_pending(self) -> None:
        """Execute queued commands of the current generation via gate."""
        pending, self._pending = self._pending, []
        for generation, command, task in pending:
            if generation != self._generation:
                self.result.cancelled += 1
                continue
            decision = self.gate.check(command, task)
            if not decision.allowed:
                self.result.blocked.append((str(command), decision.reason))
                self.print(f"  blocked: {command} ({decision.reason})")
                continue
            if command.verb == "done":
                self._log({"event": "done", "text": command.text or ""})
            elif command.verb == "say":
                self.result.spoken.append(command.text or "")
                if self.speak_fn:
                    self.speak_fn(command.text or "")
            elif command.verb in ("circle", "arrow", "box", "note",
                                  "point"):
                if self.annotation_fn:
                    self.annotation_fn(command)
                else:
                    self.executor.execute(command)
            else:
                self.executor.execute(command)
            self.result.executed.append(str(command))

    def handle_event(self, event: dict) -> None:
        kind = event.get("type")
        if kind in ("user_speech_started", "input_audio_buffer.speech_started"):
            self._speaking = True
            cancelled = self.barge_in()
            self._log({"event": "barge_in", "cancelled": cancelled})
        elif kind in ("user_speech_stopped",
                      "input_audio_buffer.speech_stopped"):
            self._speaking = False
        elif kind in ("transcript", "conversation.item.input_audio_"
                      "transcription.completed"):
            text = event.get("text") or event.get("transcript") or ""
            self._log({"event": "transcript", "text": text,
                       "final": bool(event.get("final", True))})
        elif kind in ("tool_call", "response.function_call_arguments.done"):
            args = event.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            name = event.get("name") or "winfall_act"
            if name != "winfall_act":
                self.result.blocked.append((name, "unknown live tool"))
                return
            self.queue_tool_call(args.get("lines") or [],
                                 args.get("task") or "")
            self.drain_pending()
            self.transport.send({"type": "tool_result",
                                 "name": name, "ok": True})
        elif kind in ("audio_reply", "response_text",
                      "response.audio_transcript.done"):
            text = event.get("text") or event.get("transcript") or ""
            if text:
                self.result.spoken.append(text)
                self._log({"event": "reply", "text": text})
                if self.speak_fn:
                    self.speak_fn(text)
        elif kind == "error":
            message = str(event.get("message") or event.get("error") or "")
            self._log({"event": "error", "message": message})
            self.print(f"  live error: {message}")

    def run(self) -> LiveResult:
        """Pump events until the transport closes or stop() is called."""
        while not self._stop.is_set():
            event = self.transport.recv()
            if event is None:
                break
            self.handle_event(event)
        return self.result


class WebSocketTransport:
    """Stdlib WebSocket client transport for realtime APIs."""

    def __init__(self, url: str, headers: dict | None = None,
                 timeout: float = 30.0) -> None:
        from .wsproto import WebSocketConnection, client_handshake
        parsed = urlparse(url)
        host = parsed.hostname or ""
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        raw = socket.create_connection((host, port), timeout=timeout)
        if parsed.scheme == "wss":
            raw = ssl.create_default_context().wrap_socket(
                raw, server_hostname=host)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        client_handshake(raw, host, path, headers)
        self._connection = WebSocketConnection(raw, mask_outgoing=True)

    def send(self, message: dict) -> None:
        self._connection.send_text(json.dumps(message))

    def recv(self):
        item = self._connection.recv()
        if item is None:
            return None
        try:
            return json.loads(item[1].decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {"type": "error", "message": "non-JSON live event"}

    def close(self) -> None:
        self._connection.close()


def connect_live(provider: str = "openai-realtime", env=None,
                 transport_factory=None):
    """Build a transport for a realtime provider (key from env only)."""
    env = os.environ if env is None else env
    if provider not in LIVE_PROVIDERS:
        raise LiveUnavailable(
            f"unknown live provider {provider!r}; choose from "
            f"{sorted(LIVE_PROVIDERS)}")
    config = LIVE_PROVIDERS[provider]
    key = env.get(config["key_env"]) or ""
    if not key:
        raise LiveUnavailable(
            f"Live mode (preview) needs {config['key_env']} in the "
            "environment.")
    url = config["url"]
    headers = {}
    if provider == "openai-realtime":
        headers = {"Authorization": f"Bearer {key}",
                   "OpenAI-Beta": "realtime=v1"}
    else:  # gemini-live takes the key as a query parameter
        url = f"{url}?key={key}"
    factory = transport_factory or WebSocketTransport
    return factory(url, headers)
