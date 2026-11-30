"""Trading profile: Nandan-style stack control merged into Winfall.

Generic, public version of a private trading-stack voice assistant's
*features*: start/close the apps around a trading session, a connection
report, risk settings with hard ceilings and confirm-before-apply, and a
journal / paper-score summary. All commands here are instant (no model).

Hard rules, enforced in code:
- Winfall never places, modifies or closes a trade. Order actions are
  refused outright; the user trades himself.
- Broker/executor windows are guide-only: no drive-mode clicking/typing,
  no screenshots sent to a model.
- Broker login/reconnect is always the user's own click.
- Bridge processes are never closed.
- Starting/closing apps is dry-run unless the caller explicitly goes live.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    tomllib = None  # type: ignore[assignment]

from .safety import (DEFAULT_BRIDGE_PATTERNS, DEFAULT_BROKER_PATTERNS,
                     is_broker_window, is_order_action)

# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

DEFAULT_SETTINGS = {
    "risk_per_trade": 35.0,
    "daily_loss_limit": 150.0,
    "daily_target": 0.0,        # 0 = not set
    "risk_reward": 2.0,
}
# Hard ceilings: a voice command can never push a setting past these.
SETTING_CEILINGS = {
    "risk_per_trade": 200.0,
    "daily_loss_limit": 500.0,
    "daily_target": 5000.0,
    "risk_reward": 5.0,
}
SETTING_MINIMUMS = {
    "risk_per_trade": 1.0,
    "daily_loss_limit": 1.0,
    "daily_target": 0.0,
    "risk_reward": 1.0,
}
SETTING_LABELS = {
    "risk_per_trade": "risk per trade",
    "daily_loss_limit": "daily loss limit",
    "daily_target": "daily target",
    "risk_reward": "risk:reward",
}
SETTING_ALIASES = {
    "risk": "risk_per_trade",
    "risk per trade": "risk_per_trade",
    "risk_per_trade": "risk_per_trade",
    "loss": "daily_loss_limit",
    "loss limit": "daily_loss_limit",
    "daily loss": "daily_loss_limit",
    "daily loss limit": "daily_loss_limit",
    "daily_loss_limit": "daily_loss_limit",
    "target": "daily_target",
    "daily target": "daily_target",
    "daily_target": "daily_target",
    "rr": "risk_reward",
    "r:r": "risk_reward",
    "risk reward": "risk_reward",
    "risk:reward": "risk_reward",
    "risk_reward": "risk_reward",
}

PENDING_TTL_SECONDS = 120.0


def expand_path(value: str | os.PathLike) -> Path:
    """Expand ~, $VAR and %VAR% (Windows style) in a configured path."""
    text = os.path.expandvars(str(value))
    text = re.sub(r"%([^%]+)%",
                  lambda m: os.environ.get(m.group(1), m.group(0)), text)
    return Path(text).expanduser()


@dataclass(frozen=True)
class AppConfig:
    name: str
    start_command: str | tuple[str, ...] = ""
    close_command: str | tuple[str, ...] = ""
    process_matches: tuple[str, ...] = ()
    health_url: str = ""
    optional: bool = False
    aliases: tuple[str, ...] = ()
    cwd: str = ""
    fix: str = ""               # exact fix hint shown when the app is missing
    role: str = ""              # "executor" | "self" | "" (inferred if empty)

    @property
    def is_executor(self) -> bool:
        if self.role:
            return self.role == "executor"
        return "executor" in self.name.lower() or any(
            "executor" in a.lower() for a in self.aliases)

    @property
    def is_self(self) -> bool:
        if self.role:
            return self.role == "self"
        return self.name.lower() in ("winfall", "nandan", "assistant")

    def match_names(self) -> tuple[str, ...]:
        return (self.name, *self.aliases)


@dataclass
class TradingConfig:
    apps: tuple[AppConfig, ...] = ()
    settings_file: Path = field(
        default_factory=lambda: Path.home() / ".winfall" / "trading-settings.json")
    journal_path: Path | None = None     # a .jsonl file or a directory of them
    status_file: Path | None = None      # JSON with open-trade state, if any
    broker_patterns: tuple[str, ...] = DEFAULT_BROKER_PATTERNS
    bridge_patterns: tuple[str, ...] = DEFAULT_BRIDGE_PATTERNS
    currency: str = ""
    paper_min_closed: int = 60
    paper_abort_avg_r: float = -0.06
    config_path: Path | None = None

    def find_app(self, spoken: str) -> AppConfig | None:
        wanted = _normalise(spoken)
        if not wanted:
            return None
        for app in self.apps:
            if any(_normalise(name) == wanted for name in app.match_names()):
                return app
        for app in self.apps:  # then a contained match, e.g. "charts"
            if any(wanted in _normalise(name) or _normalise(name) in wanted
                   for name in app.match_names()):
                return app
        return None


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", text.lower())).strip()


def _command(value) -> str | tuple[str, ...]:
    if isinstance(value, (list, tuple)):
        return tuple(str(v) for v in value)
    return str(value or "")


def _app_from_table(table: dict) -> AppConfig:
    return AppConfig(
        name=str(table.get("name", "")).strip(),
        start_command=_command(table.get("start_command", "")),
        close_command=_command(table.get("close_command", "")),
        process_matches=tuple(str(x) for x in table.get("process_matches", [])),
        health_url=str(table.get("health_url", "")),
        optional=bool(table.get("optional", False)),
        aliases=tuple(str(x) for x in table.get("aliases", [])),
        cwd=str(table.get("cwd", "")),
        fix=str(table.get("fix", "")),
        role=str(table.get("role", "")),
    )


def default_config_candidates(env=None) -> list[Path]:
    env = os.environ if env is None else env
    candidates = []
    if env.get("WINFALL_CONFIG"):
        candidates.append(expand_path(env["WINFALL_CONFIG"]))
    candidates.append(Path.cwd() / "winfall.toml")
    candidates.append(Path.home() / ".winfall" / "winfall.toml")
    return candidates


def load_config(path: str | os.PathLike | None = None, env=None) -> TradingConfig:
    """Load winfall.toml (explicit path, $WINFALL_CONFIG, ./winfall.toml,
    ~/.winfall/winfall.toml), falling back to safe defaults. Env vars
    WINFALL_TRADING_SETTINGS / WINFALL_JOURNAL / WINFALL_STATUS_FILE override
    individual paths. No secrets are read from the config."""
    env = os.environ if env is None else env
    config = TradingConfig()
    chosen: Path | None = None
    if path:
        chosen = expand_path(path)
        if not chosen.exists():
            raise FileNotFoundError(f"trading config not found: {chosen}")
    else:
        for candidate in default_config_candidates(env):
            if candidate.exists():
                chosen = candidate
                break
    if chosen is not None:
        if tomllib is None:
            raise RuntimeError("reading winfall.toml needs Python 3.11+ (tomllib)")
        with chosen.open("rb") as handle:
            data = tomllib.load(handle)
        trading = data.get("trading", data)
        apps = trading.get("apps", data.get("apps", []))
        config.apps = tuple(app for app in (_app_from_table(t) for t in apps)
                            if app.name)
        if trading.get("settings_file"):
            config.settings_file = expand_path(trading["settings_file"])
        if trading.get("journal_path") or trading.get("journal_dir"):
            config.journal_path = expand_path(
                trading.get("journal_path") or trading["journal_dir"])
        if trading.get("status_file"):
            config.status_file = expand_path(trading["status_file"])
        if trading.get("broker_window_patterns"):
            config.broker_patterns = tuple(
                str(x) for x in trading["broker_window_patterns"])
        if trading.get("bridge_process_patterns"):
            config.bridge_patterns = tuple(
                str(x) for x in trading["bridge_process_patterns"])
        config.currency = str(trading.get("currency", ""))
        config.paper_min_closed = int(trading.get("paper_min_closed", 60))
        config.paper_abort_avg_r = float(trading.get("paper_abort_avg_r", -0.06))
        config.config_path = chosen
    if env.get("WINFALL_TRADING_SETTINGS"):
        config.settings_file = expand_path(env["WINFALL_TRADING_SETTINGS"])
    if env.get("WINFALL_JOURNAL"):
        config.journal_path = expand_path(env["WINFALL_JOURNAL"])
    if env.get("WINFALL_STATUS_FILE"):
        config.status_file = expand_path(env["WINFALL_STATUS_FILE"])
    return config


# --------------------------------------------------------------------------
# Processes / health (injectable for tests)
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class ProcessInfo:
    name: str
    pid: int | None = None
    title: str = ""


def list_processes() -> list[ProcessInfo] | None:
    """Running processes, or None when they cannot be listed (so callers can
    say 'cannot confirm' instead of guessing)."""
    try:
        if sys.platform == "win32":
            out = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"], capture_output=True,
                text=True, timeout=15, check=False).stdout
            processes = []
            for line in out.splitlines():
                parts = [p.strip().strip('"') for p in line.split('","')]
                if len(parts) >= 2 and parts[0]:
                    pid = int(parts[1]) if parts[1].isdigit() else None
                    processes.append(ProcessInfo(parts[0], pid))
            return processes
        out = subprocess.run(["ps", "-eo", "pid=,comm="], capture_output=True,
                             text=True, timeout=15, check=False).stdout
        processes = []
        for line in out.splitlines():
            bits = line.strip().split(None, 1)
            if len(bits) == 2:
                processes.append(ProcessInfo(bits[1], int(bits[0])))
        return processes
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def foreground_window_title() -> str:
    """Title of the foreground window on Windows; '' elsewhere/unknown."""
    if sys.platform != "win32":
        return ""
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        return buffer.value or ""
    except Exception:
        return ""


def check_health(url: str, timeout: float = 2.0) -> bool | None:
    """True/False from a local health URL; None if it cannot be checked."""
    if not url:
        return None
    try:
        request = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return 200 <= response.status < 400
    except Exception:
        return False


def _matches(process: ProcessInfo, patterns: Iterable[str]) -> bool:
    haystack = f"{process.name} {process.title}".lower()
    return any(p.lower() in haystack for p in patterns if p)


def app_processes(app: AppConfig,
                  processes: list[ProcessInfo] | None) -> list[ProcessInfo] | None:
    if processes is None:
        return None
    patterns = app.process_matches or (app.name,)
    return [p for p in processes if _matches(p, patterns)]


# --------------------------------------------------------------------------
# Connection report / morning brief
# --------------------------------------------------------------------------

@dataclass
class AppStatus:
    app: AppConfig
    running: bool | None        # None = cannot confirm
    health: bool | None = None  # None = no health URL / cannot check

    @property
    def ok(self) -> bool:
        if self.health is not None:
            return self.health
        return self.running is True

    def line(self) -> str:
        name = self.app.name + (" (optional)" if self.app.optional else "")
        if self.health is True:
            state = "connected (health check OK)"
        elif self.health is False:
            state = "NOT answering its health check"
        elif self.running is True:
            state = "running"
        elif self.running is False:
            state = "NOT running"
        else:
            state = "cannot confirm (process list unavailable)"
        text = f"- {name}: {state}"
        if not self.ok:
            fix = self.app.fix or (
                f'start it with: winfall trading start "{self.app.name}" --live'
                if self.app.start_command else
                "no start command configured in winfall.toml; start it manually")
            text += f"\n  fix: {fix}"
        return text


@dataclass
class ConnectionReport:
    statuses: list[AppStatus]

    @property
    def missing(self) -> list[AppStatus]:
        return [s for s in self.statuses if not s.ok and not s.app.optional]

    def text(self) -> str:
        if not self.statuses:
            return ("No trading apps are configured yet. Copy "
                    "winfall.example.toml to winfall.toml and list your stack; "
                    "until then I cannot confirm what is connected.")
        lines = ["Connection report:"]
        lines += [s.line() for s in self.statuses]
        if self.missing:
            names = ", ".join(s.app.name for s in self.missing)
            lines.append(f"Missing: {names}. Say \"start everything\" to launch "
                         "the stack (dry-run first).")
        else:
            lines.append("Everything configured is up.")
        lines.append("Broker login/session state cannot be confirmed from "
                     "here; reconnecting is always your own click — I can "
                     "point at the button in guide mode, never click it.")
        return "\n".join(lines)


def connection_report(config: TradingConfig, process_provider=None,
                      health_checker=None) -> ConnectionReport:
    provider = process_provider or list_processes
    checker = health_checker or check_health
    try:
        processes = provider()
    except Exception:
        processes = None
    statuses = []
    for app in config.apps:
        found = app_processes(app, processes)
        running = None if found is None else bool(found)
        health = checker(app.health_url) if app.health_url else None
        statuses.append(AppStatus(app, running, health))
    return ConnectionReport(statuses)


def open_trade_state(config: TradingConfig) -> bool | None:
    """True/False from the configured status JSON; None = cannot confirm."""
    if not config.status_file or not config.status_file.exists():
        return None
    try:
        data = json.loads(config.status_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if isinstance(data, dict):
        if isinstance(data.get("open_trade"), bool):
            return data["open_trade"]
        for key in ("open_trades", "open_positions", "positions"):
            if isinstance(data.get(key), list):
                return len(data[key]) > 0
    return None


# --------------------------------------------------------------------------
# Settings store: ceilings, confirm-before-apply, change log
# --------------------------------------------------------------------------

def format_value(key: str, value: float, currency: str = "") -> str:
    if key == "risk_reward":
        return f"{value:g}:1"
    if key == "daily_target" and value == 0:
        return "not set"
    return f"{currency}{value:g}"


class SettingsError(ValueError):
    pass


class SettingsStore:
    """JSON settings with hard ceilings. A proposed change is pending until
    confirmed (it expires); applying writes the file and appends a JSONL
    change log. Settings never touch an open trade or size/place an order —
    they are numbers other tools may read."""

    def __init__(self, path: Path, change_log: Path | None = None,
                 clock: Callable[[], float] = time.time,
                 ttl: float = PENDING_TTL_SECONDS) -> None:
        self.path = Path(path)
        self.change_log = change_log or self.path.with_name(
            self.path.stem + ".changes.jsonl")
        self.pending_path = self.path.with_name(self.path.stem + ".pending.json")
        self.clock = clock
        self.ttl = ttl

    def load(self) -> dict[str, float]:
        settings = dict(DEFAULT_SETTINGS)
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                for key in settings:
                    if key in data:
                        settings[key] = float(data[key])
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                pass  # unreadable settings fall back to defaults, never crash
        return settings

    def _save(self, settings: dict[str, float]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(settings, indent=2) + "\n",
                             encoding="utf-8")

    @staticmethod
    def resolve_key(spoken: str) -> str | None:
        return SETTING_ALIASES.get(spoken.strip().lower())

    def validate(self, key: str, value: float) -> None:
        label = SETTING_LABELS[key]
        if value > SETTING_CEILINGS[key]:
            raise SettingsError(
                f"{label} {value:g} is above the hard ceiling "
                f"{SETTING_CEILINGS[key]:g}; refused, nothing changed.")
        if value < SETTING_MINIMUMS[key]:
            raise SettingsError(
                f"{label} must be at least {SETTING_MINIMUMS[key]:g}; "
                "refused, nothing changed.")

    def propose(self, key: str, value: float) -> dict:
        self.validate(key, value)
        old = self.load()[key]
        pending = {"kind": "setting", "key": key, "old": old, "new": value,
                   "expires_at": self.clock() + self.ttl}
        self.pending_path.parent.mkdir(parents=True, exist_ok=True)
        self.pending_path.write_text(json.dumps(pending) + "\n",
                                     encoding="utf-8")
        return pending

    def pending(self) -> dict | None:
        if not self.pending_path.exists():
            return None
        try:
            pending = json.loads(self.pending_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if self.clock() > float(pending.get("expires_at", 0)):
            self._clear_pending()
            return None
        return pending

    def _clear_pending(self) -> None:
        try:
            self.pending_path.unlink()
        except OSError:
            pass

    def cancel(self) -> bool:
        had = self.pending() is not None
        self._clear_pending()
        return had

    def confirm(self, apply: bool = True) -> dict | None:
        """Apply the pending change (or simulate when apply=False)."""
        pending = self.pending()
        if pending is None:
            return None
        self._clear_pending()
        if not apply:
            return pending
        settings = self.load()
        old = settings[pending["key"]]
        settings[pending["key"]] = float(pending["new"])
        self._save(settings)
        entry = {"ts": datetime.now().isoformat(timespec="seconds"),
                 "key": pending["key"], "old": old, "new": pending["new"],
                 "source": "winfall trading profile"}
        self.change_log.parent.mkdir(parents=True, exist_ok=True)
        with self.change_log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")
        pending["old"] = old
        return pending

    def describe(self, currency: str = "") -> str:
        settings = self.load()
        lines = ["Trading settings (ceilings in brackets):"]
        for key, label in SETTING_LABELS.items():
            lines.append(
                f"- {label}: {format_value(key, settings[key], currency)} "
                f"[max {format_value(key, SETTING_CEILINGS[key], currency)}]")
        lines.append("Say e.g. \"set risk to 50\" — I read back old -> new and "
                     "apply only after you confirm. Settings never change an "
                     "open trade and never place an order.")
        return "\n".join(lines)


# --------------------------------------------------------------------------
# Journal / paper score
# --------------------------------------------------------------------------

@dataclass
class JournalSummary:
    total: int = 0
    closed: int = 0
    wins: int = 0
    losses: int = 0
    net: float = 0.0
    avg_r: float | None = None
    r_count: int = 0

    @property
    def win_rate(self) -> float | None:
        decided = self.wins + self.losses
        return (self.wins / decided) if decided else None


def read_journal(path: Path | None) -> list[dict]:
    if path is None:
        return []
    files: list[Path] = []
    if path.is_dir():
        files = sorted(path.glob("*.jsonl"))
    elif path.exists():
        files = [path]
    entries: list[dict] = []
    for file in files:
        try:
            lines = file.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict):
                entries.append(entry)
    return entries


def _entry_pnl(entry: dict) -> float | None:
    for key in ("pnl", "net", "profit", "pl", "amount"):
        if isinstance(entry.get(key), (int, float)):
            return float(entry[key])
    return None


def _entry_r(entry: dict) -> float | None:
    for key in ("r", "r_multiple", "R"):
        if isinstance(entry.get(key), (int, float)):
            return float(entry[key])
    return None


def _is_closed(entry: dict) -> bool:
    status = str(entry.get("status", "")).lower()
    if status in ("closed", "close", "done", "squared", "exited"):
        return True
    if status in ("open", "live", "pending"):
        return False
    return _entry_pnl(entry) is not None or _entry_r(entry) is not None


def summarise_journal(entries: list[dict]) -> JournalSummary:
    summary = JournalSummary(total=len(entries))
    r_values = []
    for entry in entries:
        if not _is_closed(entry):
            continue
        summary.closed += 1
        pnl = _entry_pnl(entry)
        if pnl is not None:
            summary.net += pnl
            if pnl > 0:
                summary.wins += 1
            elif pnl < 0:
                summary.losses += 1
        r_value = _entry_r(entry)
        if r_value is not None:
            r_values.append(r_value)
    summary.r_count = len(r_values)
    summary.avg_r = (sum(r_values) / len(r_values)) if r_values else None
    return summary


def paper_score_text(config: TradingConfig) -> str:
    if config.journal_path is None:
        return ("No journal is configured (set journal_path in winfall.toml), "
                "so there is no paper score to report.")
    summary = summarise_journal(read_journal(config.journal_path))
    if summary.closed == 0:
        return "Paper score: no closed trades in the journal yet."
    avg = f"{summary.avg_r:+.3f}R" if summary.avg_r is not None else "unknown (no R values journalled)"
    lines = [f"Paper score: {summary.closed} closed, avg {avg} "
             f"({summary.r_count} with R), net {config.currency}{summary.net:g}, "
             f"{summary.wins} wins / {summary.losses} losses."]
    if summary.closed < config.paper_min_closed:
        lines.append(f"Judgement waits for {config.paper_min_closed} closed "
                     f"trades ({summary.closed}/{config.paper_min_closed}); "
                     "no verdict yet.")
    elif summary.avg_r is not None and summary.avg_r < config.paper_abort_avg_r:
        lines.append(f"Abort line crossed: avg R is below "
                     f"{config.paper_abort_avg_r:g}R after "
                     f"{config.paper_min_closed}+ closed. The honest move is "
                     "to stop this book, not size up.")
    elif summary.avg_r is not None:
        lines.append(f"Above the abort line ({config.paper_abort_avg_r:g}R) "
                     f"after {config.paper_min_closed}+ closed.")
    return "\n".join(lines)


def close_the_day_text(config: TradingConfig, today: str | None = None) -> str:
    if config.journal_path is None:
        return ("No journal is configured (set journal_path in winfall.toml), "
                "so I cannot close the day from records.")
    entries = read_journal(config.journal_path)
    today = today or datetime.now().strftime("%Y-%m-%d")
    dated = [e for e in entries
             if str(e.get("date", e.get("ts", "")))[:10] == today]
    scope = dated if dated else entries
    summary = summarise_journal(scope)
    heading = f"Close the day ({today}):" if dated else \
        "Close the day (no entries dated today; showing whole journal):"
    if summary.closed == 0:
        return f"{heading} no closed trades journalled."
    avg = f", avg {summary.avg_r:+.3f}R" if summary.avg_r is not None else ""
    rate = (f", win rate {summary.win_rate:.0%}"
            if summary.win_rate is not None else "")
    return (f"{heading} {summary.closed} closed, {summary.wins} wins / "
            f"{summary.losses} losses, net {config.currency}{summary.net:g}"
            f"{avg}{rate}. Journal only — this does not square off anything; "
            "closing trades is always your own action.")


# --------------------------------------------------------------------------
# Stack control
# --------------------------------------------------------------------------

@dataclass
class StackAction:
    verb: str                   # start | close | skip | refuse
    app: AppConfig
    detail: str = ""

    def line(self, dry_run: bool) -> str:
        prefix = "would " if dry_run and self.verb in ("start", "close") else ""
        return f"- {prefix}{self.verb} {self.app.name}" + (
            f": {self.detail}" if self.detail else "")


def _default_runner(command, cwd: str = "") -> None:
    if isinstance(command, (list, tuple)):
        argv = [os.path.expandvars(str(c)) for c in command]
        subprocess.Popen(argv, cwd=expand_path(cwd) if cwd else None)
    else:
        subprocess.Popen(os.path.expandvars(str(command)), shell=True,
                         cwd=expand_path(cwd) if cwd else None)


def _default_killer(app: AppConfig, processes: list[ProcessInfo]) -> None:
    if app.close_command:
        _default_runner(app.close_command, app.cwd)
        return
    if sys.platform != "win32":
        raise RuntimeError("closing apps by process needs Windows (taskkill)")
    images = sorted({p.name for p in processes})
    for image in images:
        # Graceful first (no /F): let the app shut itself down.
        subprocess.run(["taskkill", "/IM", image, "/T"], capture_output=True,
                       text=True, timeout=20, check=False)


class StackController:
    """Start/close the configured stack. Dry-run plans only; live execution
    needs the caller to have confirmed. Bridges are never closed."""

    def __init__(self, config: TradingConfig, process_provider=None,
                 runner=None, killer=None, health_checker=None) -> None:
        self.config = config
        self.process_provider = process_provider or list_processes
        self.runner = runner or _default_runner
        self.killer = killer or _default_killer
        self.health_checker = health_checker or check_health

    def _processes(self) -> list[ProcessInfo] | None:
        try:
            return self.process_provider()
        except Exception:
            return None

    def _is_bridge(self, app: AppConfig,
                   processes: list[ProcessInfo] | None) -> bool:
        names = " ".join(app.match_names()).lower()
        if any(p.lower() in names for p in self.config.bridge_patterns):
            return True
        if processes:
            matched = app_processes(app, processes) or []
            if matched and all(_matches(p, self.config.bridge_patterns)
                               for p in matched):
                return True
        return False

    def plan_start(self, apps: list[AppConfig],
                   force: bool = False) -> list[StackAction]:
        processes = self._processes()
        actions = []
        for app in apps:
            found = app_processes(app, processes)
            if found and not force:
                actions.append(StackAction("skip", app, "already running"))
            elif not app.start_command:
                actions.append(StackAction(
                    "skip", app, "no start command configured; start it manually"))
            else:
                actions.append(StackAction("start", app, str(app.start_command)))
        return actions

    def plan_close(self, apps: list[AppConfig]) -> list[StackAction]:
        processes = self._processes()
        # The assistant itself closes last.
        ordered = sorted(apps, key=lambda a: a.is_self)
        actions = []
        for app in ordered:
            if self._is_bridge(app, processes):
                actions.append(StackAction(
                    "refuse", app, "bridge processes are never closed"))
                continue
            found = app_processes(app, processes)
            if found is not None and not found and not app.close_command:
                actions.append(StackAction("skip", app, "not running"))
            else:
                actions.append(StackAction("close", app))
        return actions

    def execute(self, actions: list[StackAction],
                dry_run: bool = True) -> list[str]:
        lines = []
        processes = self._processes()
        for action in actions:
            lines.append(action.line(dry_run))
            if dry_run or action.verb not in ("start", "close"):
                continue
            if action.verb == "start":
                self.runner(action.app.start_command, action.app.cwd)
            else:
                matched = app_processes(action.app, processes) or []
                matched = [p for p in matched
                           if not _matches(p, self.config.bridge_patterns)]
                self.killer(action.app, matched)
        return lines

    def start(self, apps: list[AppConfig], dry_run: bool = True,
              force: bool = False) -> str:
        if not apps:
            return ("No trading apps are configured. Copy winfall.example.toml "
                    "to winfall.toml and list your stack first.")
        lines = self.execute(self.plan_start(apps, force=force),
                             dry_run=dry_run)
        header = ("Start plan (dry-run, nothing launched):" if dry_run
                  else "Starting the stack:")
        text = "\n".join([header, *lines])
        if not dry_run:
            text += ("\nThen ask \"what's connected\" for the connection "
                     "report. Broker reconnect is your own click.")
        return text

    def close(self, apps: list[AppConfig], dry_run: bool = True) -> str:
        if not apps:
            return "No trading apps are configured; nothing to close."
        lines = self.execute(self.plan_close(apps), dry_run=dry_run)
        header = ("Close plan (dry-run, nothing closed):" if dry_run
                  else "Closing the stack (assistant last):")
        return "\n".join([header, *lines])


# --------------------------------------------------------------------------
# Trading instant commands (no model)
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class TradingIntent:
    action: str
    app: AppConfig | None = None
    app_spoken: str = ""
    key: str = ""
    value: float | None = None


@dataclass
class TradingResponse:
    text: str
    needs_confirmation: bool = False


_WAKE_RE = re.compile(r"^(winfall|nandan|hey winfall|hey nandan)[, ]+", re.I)
_ORDER_REFUSAL = (
    "Refused: Winfall never places, modifies or closes trades, and never "
    "arms an executor into live mode. That is always your own action in "
    "your broker/executor. I can guide (point and explain), report "
    "connections, control the app stack and manage risk settings.")
_RECONNECT_REFUSAL = (
    "Broker login/reconnect is always your own click — I will not click it. "
    "Switch to guide mode and I will point at the button and talk you "
    "through it.")


def parse_trading_command(text: str,
                          config: TradingConfig) -> TradingIntent | None:
    low = re.sub(r"[.!?]+$", "", text.strip().lower()).strip()
    low = _WAKE_RE.sub("", low).strip()
    if not low:
        return None
    if low in ("start everything", "start all", "start the stack",
               "start stack", "start the rest", "launch everything"):
        return TradingIntent("start_everything")
    if low in ("close everything", "close all", "close the stack",
               "shut down everything", "shutdown everything",
               "stop everything"):
        return TradingIntent("close_everything")
    if low in ("what's connected", "whats connected", "what is connected",
               "connection report", "connection status", "stack status",
               "is everything connected", "check connections"):
        return TradingIntent("status")
    if low in ("angel connected", "is angel connected", "angel status",
               "angel one connected", "is angel one connected"):
        return TradingIntent("angel_status")
    if low in ("morning brief", "morning briefing", "brief me", "daily brief"):
        return TradingIntent("brief")
    if low in ("what are my settings", "show settings", "my settings",
               "risk settings", "show my settings", "settings"):
        return TradingIntent("settings")
    if low in ("close the day", "close day", "day summary", "journal summary"):
        return TradingIntent("close_day")
    if low in ("paper score", "paper trading score", "paper results",
               "how is paper trading"):
        return TradingIntent("paper_score")
    if low in ("confirm", "yes confirm", "confirm it", "yes do it"):
        return TradingIntent("confirm")
    if low in ("cancel", "cancel that", "never mind", "nevermind"):
        return TradingIntent("cancel")

    m = re.fullmatch(
        r"set (?:the )?(risk per trade|daily loss limit|loss limit|"
        r"daily target|target|risk|rr|risk ?reward|risk:reward) "
        r"(?:to |at )?(\d+(?:\.\d+)?)", low)
    if m:
        key = SETTING_ALIASES.get(m.group(1).replace("riskreward", "risk reward"))
        if key:
            return TradingIntent("set_setting", key=key,
                                 value=float(m.group(2)))
    m = re.fullmatch(r"(start|close|restart|stop|launch|open) (?:the )?(.+)", low)
    if m and m.group(2) not in ("day",):
        verb = {"launch": "start", "open": "start", "stop": "close"}.get(
            m.group(1), m.group(1))
        app = config.find_app(m.group(2))
        return TradingIntent(f"{verb}_app", app=app, app_spoken=m.group(2))
    return None


class TradingAssistant:
    """Handles trading-profile utterances instantly, with no model call.

    dry_run=True (default) plans stack changes and simulates settings
    changes. Live execution still requires confirmation for close-everything
    and executor close/restart, via a pending action the user confirms with
    the next utterance (or an immediate confirm callback from the CLI).
    """

    def __init__(self, config: TradingConfig, dry_run: bool = True,
                 process_provider=None, runner=None, killer=None,
                 health_checker=None, clock: Callable[[], float] = time.time,
                 settings_store: SettingsStore | None = None) -> None:
        self.config = config
        self.dry_run = dry_run
        self.clock = clock
        self.controller = StackController(
            config, process_provider=process_provider, runner=runner,
            killer=killer, health_checker=health_checker)
        self.process_provider = process_provider
        self.health_checker = health_checker
        self.settings = settings_store or SettingsStore(
            config.settings_file, clock=clock)
        self.pending_action_path = config.settings_file.with_name(
            config.settings_file.stem + ".pending-action.json")

    # -- pending stack action (persisted so confirm works across CLI runs) --
    def _save_pending_action(self, descriptor: dict) -> None:
        descriptor = {**descriptor,
                      "expires_at": self.clock() + PENDING_TTL_SECONDS}
        self.pending_action_path.parent.mkdir(parents=True, exist_ok=True)
        self.pending_action_path.write_text(json.dumps(descriptor) + "\n",
                                            encoding="utf-8")

    def _pending_action(self) -> dict | None:
        if not self.pending_action_path.exists():
            return None
        try:
            data = json.loads(
                self.pending_action_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if self.clock() > float(data.get("expires_at", 0)):
            self._clear_pending_action()
            return None
        return data

    def _clear_pending_action(self) -> None:
        try:
            self.pending_action_path.unlink()
        except OSError:
            pass

    # -- main entry --
    def handle(self, text: str,
               confirm: Callable[[str], bool] | None = None
               ) -> TradingResponse | None:
        """Return a response, or None if this is not a trading command."""
        low = text.strip().lower()
        if re.search(r"\b(reconnect|log ?in|sign ?in)\b.*\b(angel|broker|dhan)\b"
                     r"|\b(angel|broker|dhan)\b.*\b(reconnect|log ?in|sign ?in)\b",
                     low) and re.search(r"\b(click|do it|for me|please)\b", low):
            return TradingResponse(_RECONNECT_REFUSAL)
        if is_order_action(text):
            return TradingResponse(_ORDER_REFUSAL)
        intent = parse_trading_command(text, self.config)
        if intent is None:
            return None
        handler = getattr(self, f"_do_{intent.action}")
        return handler(intent, confirm)

    # -- read-only --
    def _report(self) -> ConnectionReport:
        return connection_report(self.config, self.process_provider,
                                 self.health_checker)

    def _do_status(self, intent, confirm) -> TradingResponse:
        return TradingResponse(self._report().text())

    def _do_angel_status(self, intent, confirm) -> TradingResponse:
        app = self.config.find_app("angel") or self.config.find_app("angel one")
        if app is None:
            return TradingResponse(
                "Angel is not in the configured stack, and a broker session "
                "cannot be confirmed from here anyway. If Angel shows "
                "disconnected, reconnecting is your own click — guide mode "
                "can point at the button.")
        report = self._report()
        status = next((s for s in report.statuses if s.app is app), None)
        line = status.line() if status else f"- {app.name}: cannot confirm"
        return TradingResponse(
            line + "\nThat proves the app/process only, not a live broker "
            "session. Reconnecting is always your own click.")

    def _do_brief(self, intent, confirm) -> TradingResponse:
        parts = ["Morning brief:", self._report().text(),
                 self.settings.describe(self.config.currency)]
        state = open_trade_state(self.config)
        parts.append("Open trade: " + (
            "YES — one is open; settings changes will not touch it."
            if state else "none reported." if state is False else
            "cannot confirm (no status file configured)."))
        if self.config.journal_path is not None:
            parts.append(paper_score_text(self.config))
        return TradingResponse("\n".join(parts))

    def _do_settings(self, intent, confirm) -> TradingResponse:
        return TradingResponse(self.settings.describe(self.config.currency))

    def _do_close_day(self, intent, confirm) -> TradingResponse:
        return TradingResponse(close_the_day_text(self.config))

    def _do_paper_score(self, intent, confirm) -> TradingResponse:
        return TradingResponse(paper_score_text(self.config))

    # -- settings --
    def _do_set_setting(self, intent, confirm) -> TradingResponse:
        try:
            pending = self.settings.propose(intent.key, intent.value)
        except SettingsError as exc:
            return TradingResponse(str(exc))
        self._clear_pending_action()
        label = SETTING_LABELS[intent.key]
        return TradingResponse(
            f"{label}: {format_value(intent.key, pending['old'], self.config.currency)}"
            f" -> {format_value(intent.key, pending['new'], self.config.currency)}. "
            "Say \"confirm\" to apply or \"cancel\" to drop it "
            f"(expires in {int(PENDING_TTL_SECONDS)}s). "
            "This never changes an open trade.",
            needs_confirmation=True)

    # -- stack --
    def _unknown_app(self, intent) -> TradingResponse:
        names = ", ".join(a.name for a in self.config.apps) or "(none configured)"
        return TradingResponse(
            f"I don't know an app called \"{intent.app_spoken}\" in the "
            f"trading stack. Configured apps: {names}.")

    def _do_start_everything(self, intent, confirm) -> TradingResponse:
        text = self.controller.start(list(self.config.apps),
                                     dry_run=self.dry_run)
        if not self.dry_run:
            text += "\n" + self._report().text()
        return TradingResponse(text)

    def _do_start_app(self, intent, confirm) -> TradingResponse:
        if intent.app is None:
            return self._unknown_app(intent)
        return TradingResponse(self.controller.start(
            [intent.app], dry_run=self.dry_run))

    def _close_warning(self) -> str:
        state = open_trade_state(self.config)
        if state:
            return ("\nWARNING: a trade is reported OPEN. Closing the stack "
                    "does not close the trade; manage it yourself in your "
                    "broker first.")
        if state is None:
            return ("\nOpen-trade state cannot be confirmed (no status "
                    "file); check your broker before closing anything.")
        return ""

    def _request_close(self, descriptor: dict, prompt: str,
                       confirm) -> TradingResponse:
        if confirm is not None:
            if not confirm(prompt):
                return TradingResponse("Not confirmed; nothing was closed.")
            return TradingResponse(self._execute_descriptor(descriptor))
        self.settings.cancel()
        self._save_pending_action(descriptor)
        return TradingResponse(
            prompt + "\nSay \"confirm\" to go ahead or \"cancel\" to stop "
            f"(expires in {int(PENDING_TTL_SECONDS)}s).",
            needs_confirmation=True)

    def _execute_descriptor(self, descriptor: dict) -> str:
        action = descriptor.get("action")
        if action == "close_everything":
            return self.controller.close(list(self.config.apps),
                                         dry_run=self.dry_run)
        app = self.config.find_app(descriptor.get("app", ""))
        if app is None:
            return "That app is no longer in the config; nothing done."
        if action == "close_app":
            return self.controller.close([app], dry_run=self.dry_run)
        if action == "restart_app":
            closed = self.controller.close([app], dry_run=self.dry_run)
            # Force: the just-closed process may still appear in a scan.
            started = self.controller.start([app], dry_run=self.dry_run,
                                            force=True)
            return closed + "\n" + started
        return "Unknown pending action; nothing done."

    def _do_close_everything(self, intent, confirm) -> TradingResponse:
        prompt = ("Close the whole trading stack (assistant last, bridges "
                  "never touched)?" + self._close_warning())
        return self._request_close({"action": "close_everything"}, prompt,
                                   confirm)

    def _do_close_app(self, intent, confirm) -> TradingResponse:
        if intent.app is None:
            return self._unknown_app(intent)
        if intent.app.is_executor:
            prompt = (f"Close the executor ({intent.app.name})?"
                      + self._close_warning())
            return self._request_close(
                {"action": "close_app", "app": intent.app.name}, prompt,
                confirm)
        return TradingResponse(self.controller.close(
            [intent.app], dry_run=self.dry_run))

    def _do_restart_app(self, intent, confirm) -> TradingResponse:
        if intent.app is None:
            return self._unknown_app(intent)
        if intent.app.is_executor:
            prompt = (f"Restart the executor ({intent.app.name})?"
                      + self._close_warning())
            return self._request_close(
                {"action": "restart_app", "app": intent.app.name}, prompt,
                confirm)
        return TradingResponse(self._execute_descriptor(
            {"action": "restart_app", "app": intent.app.name}))

    # -- confirm / cancel --
    def _do_confirm(self, intent, confirm) -> TradingResponse:
        descriptor = self._pending_action()
        if descriptor is not None:
            self._clear_pending_action()
            return TradingResponse(self._execute_descriptor(descriptor))
        pending = self.settings.confirm(apply=not self.dry_run)
        if pending is not None:
            label = SETTING_LABELS[pending["key"]]
            verb = "would apply (dry-run; not written)" if self.dry_run \
                else "applied and logged"
            return TradingResponse(
                f"{label}: {format_value(pending['key'], pending['old'], self.config.currency)}"
                f" -> {format_value(pending['key'], pending['new'], self.config.currency)}"
                f" — {verb}.")
        return TradingResponse("Nothing is waiting for confirmation.")

    def _do_cancel(self, intent, confirm) -> TradingResponse:
        had_action = self._pending_action() is not None
        self._clear_pending_action()
        had_setting = self.settings.cancel()
        if had_action or had_setting:
            return TradingResponse("Cancelled; nothing changed.")
        return TradingResponse("Nothing to cancel.")
