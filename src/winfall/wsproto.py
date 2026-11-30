"""Minimal WebSocket (RFC 6455) framing, stdlib only.

Enough for the brain server (server side) and the Live-mode client
transport: text/binary messages, ping/pong, close, client masking.
No fragmentation reassembly beyond continuation frames, no permessage
deflate. Keeping this in-tree preserves the zero-required-dependencies
core; the ``websockets`` extra remains an option for hosts that prefer it.
"""
from __future__ import annotations

import base64
import hashlib
import os
import struct

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG, OP_CONT = 1, 2, 8, 9, 10, 0


class WebSocketError(RuntimeError):
    pass


def accept_key(client_key: str) -> str:
    digest = hashlib.sha1((client_key + _GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def encode_frame(payload: bytes, opcode: int = OP_TEXT,
                 mask: bool = False) -> bytes:
    header = bytearray([0x80 | opcode])
    length = len(payload)
    mask_bit = 0x80 if mask else 0
    if length < 126:
        header.append(mask_bit | length)
    elif length <= 0xFFFF:
        header.append(mask_bit | 126)
        header += struct.pack(">H", length)
    else:
        header.append(mask_bit | 127)
        header += struct.pack(">Q", length)
    if mask:
        key = os.urandom(4)
        header += key
        payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    return bytes(header) + payload


class FrameReader:
    """Incremental frame parser: feed bytes, get (opcode, payload)."""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._fragments: list[bytes] = []
        self._fragment_opcode: int | None = None

    def feed(self, data: bytes) -> list:
        self._buffer += data
        messages = []
        while True:
            frame = self._try_parse()
            if frame is None:
                return messages
            fin, opcode, payload = frame
            if opcode == OP_CONT:
                self._fragments.append(payload)
                if fin:
                    messages.append((self._fragment_opcode or OP_TEXT,
                                     b"".join(self._fragments)))
                    self._fragments, self._fragment_opcode = [], None
            elif opcode in (OP_TEXT, OP_BINARY) and not fin:
                self._fragment_opcode = opcode
                self._fragments = [payload]
            else:
                messages.append((opcode, payload))

    def _try_parse(self):
        buf = self._buffer
        if len(buf) < 2:
            return None
        fin = bool(buf[0] & 0x80)
        opcode = buf[0] & 0x0F
        masked = bool(buf[1] & 0x80)
        length = buf[1] & 0x7F
        offset = 2
        if length == 126:
            if len(buf) < offset + 2:
                return None
            length = struct.unpack(">H", buf[offset:offset + 2])[0]
            offset += 2
        elif length == 127:
            if len(buf) < offset + 8:
                return None
            length = struct.unpack(">Q", buf[offset:offset + 8])[0]
            offset += 8
        mask_key = None
        if masked:
            if len(buf) < offset + 4:
                return None
            mask_key = bytes(buf[offset:offset + 4])
            offset += 4
        if len(buf) < offset + length:
            return None
        payload = bytes(buf[offset:offset + length])
        del buf[:offset + length]
        if mask_key:
            payload = bytes(b ^ mask_key[i % 4]
                            for i, b in enumerate(payload))
        return fin, opcode, payload


class WebSocketConnection:
    """Blocking message channel over a connected socket."""

    def __init__(self, sock, mask_outgoing: bool = False) -> None:
        self.sock = sock
        self.mask_outgoing = mask_outgoing
        self._reader = FrameReader()
        self._pending: list = []
        self.closed = False

    def send_text(self, text: str) -> None:
        self.sock.sendall(encode_frame(text.encode("utf-8"), OP_TEXT,
                                       mask=self.mask_outgoing))

    def send_bytes(self, payload: bytes) -> None:
        self.sock.sendall(encode_frame(payload, OP_BINARY,
                                       mask=self.mask_outgoing))

    def recv(self):
        """Next (opcode, payload); answers pings; None on close/EOF."""
        while not self._pending:
            try:
                data = self.sock.recv(65536)
            except OSError:
                self.closed = True
                return None
            if not data:
                self.closed = True
                return None
            for opcode, payload in self._reader.feed(data):
                if opcode == OP_PING:
                    self.sock.sendall(encode_frame(
                        payload, OP_PONG, mask=self.mask_outgoing))
                elif opcode == OP_CLOSE:
                    self.closed = True
                    return None
                elif opcode in (OP_TEXT, OP_BINARY):
                    self._pending.append((opcode, payload))
        return self._pending.pop(0)

    def close(self) -> None:
        if not self.closed:
            try:
                self.sock.sendall(encode_frame(b"", OP_CLOSE,
                                               mask=self.mask_outgoing))
            except OSError:
                pass
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass


def server_handshake(sock, headers: dict) -> bool:
    key = headers.get("sec-websocket-key")
    if not key:
        return False
    response = (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept_key(key)}\r\n\r\n")
    sock.sendall(response.encode("ascii"))
    return True


def client_handshake(sock, host: str, path: str = "/",
                     extra_headers: dict | None = None) -> None:
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    lines = [f"GET {path} HTTP/1.1", f"Host: {host}",
             "Upgrade: websocket", "Connection: Upgrade",
             f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
    for name, value in (extra_headers or {}).items():
        lines.append(f"{name}: {value}")
    sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
    response = b""
    while b"\r\n\r\n" not in response:
        chunk = sock.recv(4096)
        if not chunk:
            raise WebSocketError("websocket handshake: connection closed")
        response += chunk
        if len(response) > 65536:
            raise WebSocketError("websocket handshake: response too large")
    status = response.split(b"\r\n", 1)[0].decode("ascii", "replace")
    if "101" not in status:
        raise WebSocketError(f"websocket handshake failed: {status}")
