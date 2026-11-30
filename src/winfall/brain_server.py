# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Brain server: remote/headless control over WebSocket.

Another machine (or a headless box) submits tasks, polls status, stops
the run and observes the screen — through exactly the same safety gate
as MCP (this is a thin protocol shell over WinfallMCPServer's tools).

Auth: a bearer token is required (``WINFALL_BRAIN_TOKEN`` env or the
constructor); the server refuses to start without one. Bind is
localhost by default; a non-localhost bind needs ``allow_remote=True``
(the CLI's ``--allow-remote``) and still requires the token. Ports
8766/8877 are refused outright — they belong to the user's VS Code
bridge / StoryForge on his laptop.
"""
from __future__ import annotations

import hmac
import json
import os
import socket
import threading

from .mcp_server import WinfallMCPServer
from .wsproto import WebSocketConnection, server_handshake

RESERVED_PORTS = (8766, 8877)
DEFAULT_BIND = "127.0.0.1:8771"


def parse_bind(bind: str, allow_remote: bool = False) -> tuple:
    host, sep, port_text = (bind or "").rpartition(":")
    if not sep or not host:
        raise ValueError(f"bind must be host:port, got {bind!r}")
    try:
        port = int(port_text)
    except ValueError:
        raise ValueError(f"bind port is not a number: {bind!r}") from None
    if port in RESERVED_PORTS:
        raise ValueError(
            f"port {port} is reserved (VS Code bridge / StoryForge); "
            "pick another port")
    if not (0 <= port < 65536):  # 0 = ephemeral (tests)
        raise ValueError(f"bind port out of range: {port}")
    if host not in ("127.0.0.1", "localhost", "::1") and not allow_remote:
        raise ValueError(
            f"refusing non-localhost bind {host!r} without "
            "--allow-remote (token auth still applies)")
    return host, port


class BrainServer:
    """Protocol core (fake-transport testable) + socket runner."""

    def __init__(self, token: str | None = None, allow_drive: bool = False,
                 profile: str = "default", provider_spec: str | None = None,
                 mcp_server: WinfallMCPServer | None = None,
                 env=None) -> None:
        env = os.environ if env is None else env
        self.token = token or env.get("WINFALL_BRAIN_TOKEN") or ""
        if not self.token:
            raise ValueError(
                "brain server needs a token: set WINFALL_BRAIN_TOKEN "
                "(refusing to serve unauthenticated control)")
        self.mcp = mcp_server or WinfallMCPServer(
            allow_drive=allow_drive, profile=profile,
            provider_spec=provider_spec)
        self._stop = threading.Event()

    # -- protocol ---------------------------------------------------------
    def _tool(self, name: str, arguments: dict) -> dict:
        response = self.mcp.handle_message({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": name, "arguments": arguments}})
        result = (response or {}).get("result") or {}
        text = ""
        for item in result.get("content", []):
            if item.get("type") == "text":
                text = item.get("text", "")
                break
        try:
            payload = json.loads(text)
        except ValueError:
            payload = {"text": text}
        return {"ok": not result.get("isError"), "result": payload}

    def handle(self, message: dict, authed: bool) -> tuple:
        """(reply dict, authed) for one protocol message."""
        if not isinstance(message, dict):
            return {"type": "error", "error": "message must be an object"}, authed
        kind = message.get("type")
        if kind == "auth":
            supplied = str(message.get("token") or "")
            if hmac.compare_digest(supplied, self.token):
                return {"type": "auth", "ok": True}, True
            return {"type": "auth", "ok": False,
                    "error": "bad token"}, False
        if not authed:
            return {"type": "error",
                    "error": "unauthenticated: send {type:auth, token} "
                             "first"}, False
        if kind == "ping":
            return {"type": "pong"}, True
        if kind == "submit":
            args = {"text": message.get("text", "")}
            if message.get("mode"):
                args["mode"] = message["mode"]
            if message.get("provider"):
                args["provider"] = message["provider"]
            return {"type": "submitted",
                    **self._tool("winfall_run_task", args)}, True
        if kind == "status":
            return {"type": "status", **self._tool(
                "winfall_task_status",
                {"task_id": message.get("task_id", "")})}, True
        if kind == "tasks":
            return {"type": "tasks",
                    **self._tool("winfall_tasks", {})}, True
        if kind == "stop":
            return {"type": "stopped",
                    **self._tool("winfall_stop", {})}, True
        if kind == "observe":
            return {"type": "observe",
                    **self._tool("winfall_observe", {})}, True
        if kind == "act":
            return {"type": "acted", **self._tool("winfall_act", {
                "lines": message.get("lines") or [],
                "task": message.get("task") or ""})}, True
        return {"type": "error",
                "error": f"unknown message type {kind!r}"}, True

    def serve_connection(self, connection) -> None:
        """Drive one authenticated session over a message transport.

        ``connection`` needs recv() -> (opcode, payload)|None and
        send_text(str): WebSocketConnection, or a fake in tests.
        """
        authed = False
        while not self._stop.is_set():
            item = connection.recv()
            if item is None:
                return
            _opcode, payload = item
            try:
                message = json.loads(payload.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                reply, authed = ({"type": "error",
                                  "error": "invalid JSON"}, authed)
            else:
                reply, authed = self.handle(message, authed)
            connection.send_text(json.dumps(reply))
            if reply.get("type") == "auth" and not reply.get("ok"):
                return  # bad token: hang up

    # -- socket runner ------------------------------------------------------
    def serve_forever(self, bind: str = DEFAULT_BIND,
                      allow_remote: bool = False) -> None:
        host, port = parse_bind(bind, allow_remote=allow_remote)
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((host, port))
        listener.listen(5)
        listener.settimeout(0.5)
        try:
            while not self._stop.is_set():
                try:
                    client, _addr = listener.accept()
                except socket.timeout:
                    continue
                threading.Thread(target=self._handle_client,
                                 args=(client,), daemon=True).start()
        finally:
            listener.close()

    def stop(self) -> None:
        self._stop.set()

    def _handle_client(self, client: socket.socket) -> None:
        try:
            request = b""
            while b"\r\n\r\n" not in request and len(request) < 65536:
                chunk = client.recv(4096)
                if not chunk:
                    return
                request += chunk
            headers = {}
            for line in request.split(b"\r\n")[1:]:
                if b":" in line:
                    name, value = line.split(b":", 1)
                    headers[name.strip().lower().decode()] = \
                        value.strip().decode()
            # Header auth (Authorization: Bearer …) or first-message auth.
            authed = hmac.compare_digest(
                headers.get("authorization", ""), f"Bearer {self.token}")
            if not server_handshake(client, headers):
                client.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                return
            connection = WebSocketConnection(client)
            if authed:
                connection.send_text(json.dumps(
                    {"type": "auth", "ok": True}))
                # Skip the auth round-trip by pre-authenticating: emulate
                # by handling messages with authed=True from the start.
                self._serve_authed(connection)
            else:
                self.serve_connection(connection)
        except OSError:
            pass
        finally:
            try:
                client.close()
            except OSError:
                pass

    def _serve_authed(self, connection) -> None:
        while not self._stop.is_set():
            item = connection.recv()
            if item is None:
                return
            try:
                message = json.loads(item[1].decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                reply = {"type": "error", "error": "invalid JSON"}
            else:
                reply, _ = self.handle(message, True)
            connection.send_text(json.dumps(reply))
