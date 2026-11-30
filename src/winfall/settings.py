# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Persisted app settings (orb app + Settings window).

All logic lives here, headless-testable: the tkinter Settings window and
the tray icon in :mod:`winfall.app` are thin shells over this module.

Settings live in ``%APPDATA%\\Winfall\\settings.toml`` on Windows
(``$XDG_CONFIG_HOME/winfall/settings.toml`` or
``~/.config/winfall/settings.toml`` elsewhere; ``WINFALL_SETTINGS``
overrides the path, mainly for tests). A ``winfall.toml`` in the current
directory still wins when it exists, so the app can share that file's
``[trading]`` section.

Safety invariants that settings can never weaken:

* Drive mode is off by default and needs its own explicit toggle
  (``drive_enabled``) on top of selecting drive mode.
* ``confirm_risky=False`` only skips the *risky-action* prompt in the app;
  credential typing and trading order actions are refused by the safety
  gate regardless of any setting here.
* API keys are never stored in settings.toml; see :mod:`winfall.keystore`
  (app ``.env`` file / environment / user-chosen env file only).
"""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .safety import Mode

CURSOR_SPEEDS = ("slow", "default", "fast", "instant")
# Pixels per second for animated cursor movement ("instant" = teleport).
CURSOR_SPEED_PX_S = {"slow": 700, "default": 1600, "fast": 3600}
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

# Planner providers offered in Settings (providers.VENDORS keys, NVIDIA
# first because it is the app default). Kept as data here so settings
# validation does not need the provider machinery.
PROVIDERS = ("nvidia", "openai", "openrouter", "gemini", "anthropic",
             "ollama", "lmstudio", "vllm", "custom")
DEFAULT_PROVIDER = "nvidia"
DEFAULT_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
DEFAULT_MAX_STEPS = 25


class SettingsError(ValueError):
    pass


@dataclass
class Settings:
    mode: str = Mode.BACKGROUND.value  # app default, like Freefall
    drive_enabled: bool = False       # separate opt-in, off by default
    provider: str = DEFAULT_PROVIDER  # planner vendor (Settings dropdown)
    model: str = DEFAULT_MODEL        # planner model for that vendor
    planner: str = ""                 # legacy vendor:model override; wins
                                      # over provider/model when set
    decider: str = "local"            # local | off | vendor:model
    env_file: str = ""                # optional path to a KEY=VALUE file
                                      # the app reads the API key from
    max_steps: int = DEFAULT_MAX_STEPS  # planner loop cap per task
    cursor_speed: str = "default"
    overlay_color: str = "#ff3355"
    companion_color: str = "#2563eb"
    text_replies: bool = False        # on-screen bubble instead of voice
    spoken_replies: bool = True
    private_target: str = ""          # window-title substring; "" = full screen
    confirm_risky: bool = True
    profile: str = "default"          # default | trading (bonus profile)
    live_provider: str = "openai-realtime"
    mcp_http_bind: str = "127.0.0.1:8770"
    # Unknown keys/sections found in the file, preserved verbatim-ish on
    # save so a newer/older Winfall (or a hand edit) is never clobbered.
    extra: dict = field(default_factory=dict, repr=False, compare=False)

    def validate(self) -> "Settings":
        if self.mode not in [m.value for m in Mode]:
            raise SettingsError(f"unknown mode {self.mode!r}")
        if self.provider not in PROVIDERS:
            raise SettingsError(
                f"provider must be one of {PROVIDERS}, got {self.provider!r}")
        if not isinstance(self.model, str) or not self.model.strip():
            raise SettingsError("model must not be empty")
        if (not isinstance(self.max_steps, int)
                or isinstance(self.max_steps, bool)
                or not 1 <= self.max_steps <= 200):
            raise SettingsError("max_steps must be an integer from 1 to 200")
        if self.cursor_speed not in CURSOR_SPEEDS:
            raise SettingsError(
                f"cursor_speed must be one of {CURSOR_SPEEDS}")
        for name in ("overlay_color", "companion_color"):
            if not _COLOR_RE.match(getattr(self, name) or ""):
                raise SettingsError(f"{name} must be a #rrggbb colour")
        if self.profile not in ("default", "trading"):
            raise SettingsError("profile must be 'default' or 'trading'")
        if self.live_provider not in ("openai-realtime", "gemini-live"):
            raise SettingsError(
                "live_provider must be openai-realtime or gemini-live")
        for name in ("drive_enabled", "text_replies", "spoken_replies",
                     "confirm_risky"):
            if not isinstance(getattr(self, name), bool):
                raise SettingsError(f"{name} must be true or false")
        for name in ("planner", "decider", "env_file", "private_target",
                     "mcp_http_bind"):
            if not isinstance(getattr(self, name), str):
                raise SettingsError(f"{name} must be a string")
        return self

    def planner_spec(self) -> str:
        """The vendor:model string the planner is built from."""
        if self.planner.strip():
            return self.planner.strip()
        return f"{self.provider}:{self.model.strip()}"

    def effective_mode(self) -> Mode:
        """Mode the app may actually run in right now.

        Selecting drive without the separate drive toggle falls back to
        dry-run rather than acting: two explicit choices, like Freefall's
        Settings drive switch.
        """
        mode = Mode(self.mode)
        if mode is Mode.DRIVE and not self.drive_enabled:
            return Mode.DRY_RUN
        return mode

    def cursor_px_per_second(self) -> float | None:
        return CURSOR_SPEED_PX_S.get(self.cursor_speed)  # None = instant

    def to_dict(self) -> dict:
        data = asdict(self)
        data.pop("extra", None)
        return data

    @classmethod
    def from_dict(cls, data: dict, *, keep_unknown: bool = False) -> "Settings":
        known = {f.name for f in fields(cls)} - {"extra"}
        unknown = {k: v for k, v in data.items() if k not in known}
        if unknown and not keep_unknown:
            raise SettingsError(f"unknown setting(s): {sorted(unknown)}")
        settings = cls(**{k: v for k, v in data.items() if k in known})
        settings.extra = dict(unknown)
        return settings.validate()


def default_settings_path(env=None) -> Path:
    """Where settings.toml lives.

    ``WINFALL_SETTINGS`` wins (tests / portable installs), then a local
    ``winfall.toml``, then ``%APPDATA%\\Winfall\\settings.toml`` on
    Windows, then ``$XDG_CONFIG_HOME/winfall/settings.toml`` or
    ``~/.config/winfall/settings.toml``.
    """
    env = os.environ if env is None else env
    override = env.get("WINFALL_SETTINGS")
    if override:
        return Path(override).expanduser()
    local = Path("winfall.toml")
    if local.exists():
        return local
    appdata = env.get("APPDATA")
    if appdata:
        return Path(appdata) / "Winfall" / "settings.toml"
    xdg = env.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "winfall" / "settings.toml"


def app_data_dir(settings_path=None, env=None) -> Path:
    """Folder holding settings.toml, the app .env, the log and the lock."""
    path = Path(settings_path) if settings_path else default_settings_path(env)
    return path.parent


def load_settings(path=None, env=None) -> Settings:
    path = Path(path) if path else default_settings_path(env)
    if not path.exists():
        return Settings().validate()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise SettingsError(f"cannot read settings {path}: {exc}") from None
    section = data.get("app", data)
    if not isinstance(section, dict):
        raise SettingsError(f"[app] section in {path} must be a table")
    # Unknown keys are kept (and written back on save), not an error:
    # a hand-edited or newer-version file must not brick the app.
    settings = Settings.from_dict(section, keep_unknown=True)
    # Preserve other top-level sections (e.g. [trading]) across saves.
    for name, value in data.items():
        if name != "app" and isinstance(value, dict):
            settings.extra.setdefault(f"__section__{name}", value)
    return settings


def _toml_string(value: str) -> str:
    # Forward slashes keep Windows paths readable and dodge the classic
    # backslash-escape bug (C:\Users\... in a basic string is invalid
    # TOML: \U starts a unicode escape). Windows accepts / everywhere.
    value = value.replace("\\", "/")
    escaped = (value.replace('"', '\\"')
               .replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t"))
    return f'"{escaped}"'


def _toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    return _toml_string(str(value))


def _section_lines(name: str, table: dict) -> list[str]:
    """Serialise a preserved table (scalars, then sub-tables/arrays)."""
    lines = [f"[{name}]"]
    deferred = []
    for key, value in table.items():
        if isinstance(value, dict):
            deferred.append((f"{name}.{key}", value, False))
        elif (isinstance(value, list) and value
              and all(isinstance(v, dict) for v in value)):
            for item in value:
                deferred.append((name + "." + key, item, True))
        else:
            lines.append(f"{key} = {_toml_value(value)}")
    for sub_name, sub_table, is_array in deferred:
        lines.append("")
        header = f"[[{sub_name}]]" if is_array else f"[{sub_name}]"
        sub_lines = _section_lines(sub_name, sub_table)
        lines.append(header)
        lines.extend(sub_lines[1:])
    return lines


def save_settings(settings: Settings, path=None, env=None) -> Path:
    settings.validate()
    path = Path(path) if path else default_settings_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Pick up preserved sections from the file as it is now, so saving
    # from a Settings object built in code still keeps [trading] etc.
    extra = dict(settings.extra)
    if path.exists():
        try:
            existing = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            existing = {}
        for name, value in existing.items():
            if name != "app" and isinstance(value, dict):
                extra.setdefault(f"__section__{name}", value)
        section = existing.get("app")
        if isinstance(section, dict):
            known = {f.name for f in fields(Settings)}
            for key, value in section.items():
                if key not in known:
                    extra.setdefault(key, value)
    lines = ["# Winfall app settings. No secrets here: API keys live in the",
             "# app .env file, your environment, or your chosen env file.",
             "# Credential/order refusals cannot be disabled from settings.",
             "", "[app]"]
    for name, value in settings.to_dict().items():
        lines.append(f"{name} = {_toml_value(value)}")
    for key, value in extra.items():
        if not key.startswith("__section__") and not isinstance(value, dict):
            lines.append(f"{key} = {_toml_value(value)}")
    for key, value in extra.items():
        if key.startswith("__section__") and isinstance(value, dict):
            lines += ["", *_section_lines(key[len("__section__"):], value)]
        elif isinstance(value, dict):
            lines += ["", *_section_lines(f"app.{key}", value)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
