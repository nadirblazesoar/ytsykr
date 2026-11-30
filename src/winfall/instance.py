# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Single-instance guard for the app (double-clicking twice is a no-op).

A small lock file in the app data folder holds the running pid. A
second launch finds a live pid there and exits gracefully; a stale
lock (crashed/killed app) is taken over. Path and liveness check are
injectable so the logic is unit-testable anywhere.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def pid_alive(pid: int) -> bool:
    """Best-effort "is this pid a running process" (Windows + POSIX)."""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        import ctypes
        # PROCESS_QUERY_LIMITED_INFORMATION; a live process opens, a
        # dead one fails with ERROR_INVALID_PARAMETER.
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    except OSError:
        return False
    return True


class SingleInstanceLock:
    """Lock file holding our pid while the app runs."""

    def __init__(self, path, pid: int | None = None, is_alive_fn=None) -> None:
        self.path = Path(path)
        self.pid = os.getpid() if pid is None else pid
        self.is_alive_fn = is_alive_fn or pid_alive
        self.acquired = False
        self.holder_pid: int | None = None  # live pid blocking us, if any

    def _read_holder(self) -> int | None:
        try:
            return int(self.path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None

    def acquire(self) -> bool:
        """True when we hold the lock; False when another instance runs."""
        holder = self._read_holder()
        if holder is not None and holder != self.pid \
                and self.is_alive_fn(holder):
            self.holder_pid = holder
            self.acquired = False
            return False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(f"{self.pid}\n", encoding="utf-8")
        except OSError:
            # Cannot write the lock (read-only folder): run anyway rather
            # than refusing to start; single-instance is a courtesy.
            self.acquired = True
            return True
        self.holder_pid = None
        self.acquired = True
        return True

    def release(self) -> None:
        if not self.acquired:
            return
        self.acquired = False
        if self._read_holder() == self.pid:
            try:
                self.path.unlink()
            except OSError:
                pass

    def __enter__(self) -> "SingleInstanceLock":
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()
