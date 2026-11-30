# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""API-key resolution for the app: where the planner key comes from.

Resolution order (first hit wins):

1. the real process environment (``NVIDIA_API_KEY`` etc.),
2. the app ``.env`` file next to settings.toml
   (``%APPDATA%\\Winfall\\.env`` on Windows) — written only by the
   Settings window's masked key field,
3. a user-chosen env file (``env_file`` in settings), read in-process.

Key values are never logged, printed, or written to settings.toml.
Status reporting names only the provider, model, key variable and which
source supplied it. Local providers (ollama/lmstudio/vllm) need no key.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from .providers import VENDORS
from .settings import Settings, app_data_dir

SOURCE_ENVIRONMENT = "environment"
SOURCE_APP_ENV = "app .env"
SOURCE_ENV_FILE = "env file"
SOURCE_NOT_NEEDED = "not needed (local provider)"
SOURCE_MISSING = "missing"

_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")


def parse_env_text(text: str) -> dict:
    """Parse KEY=VALUE lines (quotes and ``export`` prefix tolerated)."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _LINE_RE.match(line)
        if not match:
            continue
        key, value = match.group(1), match.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def parse_env_file(path) -> dict:
    """KEY=VALUE dict from a file; {} when missing/unreadable. Never raises."""
    if not path:
        return {}
    try:
        return parse_env_text(
            Path(path).expanduser().read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return {}


def app_env_path(settings_path=None, env=None) -> Path:
    """The app .env file: settings-adjacent (``%APPDATA%\\Winfall\\.env``)."""
    return app_data_dir(settings_path, env) / ".env"


def save_app_key(key_env: str, value: str, settings_path=None, env=None) -> Path:
    """Store one key in the app .env, preserving any other lines.

    The value is written to that file only — never returned, logged or
    put in settings.toml. An empty value removes the entry.
    """
    path = app_env_path(settings_path, env)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    if path.exists():
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
    kept = []
    for line in lines:
        match = _LINE_RE.match(line)
        if match and match.group(1) == key_env:
            continue  # replaced below (or removed when value is empty)
        kept.append(line)
    if value:
        kept.append(f"{key_env}={value}")
    header = "# Winfall API keys (written by Settings). Keep private."
    body = [line for line in kept if line.strip() != header]
    path.write_text("\n".join([header, *body]).rstrip() + "\n",
                    encoding="utf-8")
    try:
        os.chmod(path, 0o600)  # best effort; Windows ACLs differ
    except OSError:
        pass
    return path


def _vendor_and_model(settings: Settings) -> tuple[str, str]:
    spec = settings.planner_spec()
    vendor, _, model = spec.partition(":")
    vendor = vendor.strip().lower() or settings.provider
    return vendor, model.strip() or settings.model


def key_env_name(settings: Settings) -> str | None:
    """Environment variable holding the chosen provider's key, or None."""
    vendor, _ = _vendor_and_model(settings)
    entry = VENDORS.get(vendor)
    return entry[1] if entry else None


@dataclass(frozen=True)
class KeyStatus:
    provider: str
    model: str
    key_env: str | None      # variable name only, never the value
    source: str              # one of the SOURCE_* names
    has_key: bool            # usable right now (or no key needed)
    needs_key: bool          # provider requires a key at all

    def describe(self) -> str:
        if not self.needs_key:
            return (f"{self.provider}:{self.model} — no key needed "
                    "(local provider)")
        if self.has_key:
            return (f"{self.provider}:{self.model} — {self.key_env} "
                    f"from {self.source}")
        return (f"{self.provider}:{self.model} — {self.key_env} "
                "not configured")


def merged_env(settings: Settings, settings_path=None, env=None) -> dict:
    """Effective environment for provider construction, in-process only.

    Real environment beats the app .env, which beats the user's env
    file. The result is handed to ``providers.make_provider(env=...)``;
    ``os.environ`` itself is never mutated and nothing is printed.
    """
    real = dict(os.environ if env is None else env)
    from_file = parse_env_file(settings.env_file) if settings.env_file else {}
    from_app = parse_env_file(app_env_path(settings_path, env))
    return {**from_file, **from_app, **real}


def resolve_key(settings: Settings, settings_path=None, env=None):
    """(value or None, source name) for the chosen provider's key."""
    real = os.environ if env is None else env
    name = key_env_name(settings)
    if name is None:
        return None, SOURCE_NOT_NEEDED
    if real.get(name):
        return real[name], SOURCE_ENVIRONMENT
    app_values = parse_env_file(app_env_path(settings_path, env))
    if app_values.get(name):
        return app_values[name], SOURCE_APP_ENV
    if settings.env_file:
        file_values = parse_env_file(settings.env_file)
        if file_values.get(name):
            return file_values[name], SOURCE_ENV_FILE
    return None, SOURCE_MISSING


def key_status(settings: Settings, settings_path=None, env=None) -> KeyStatus:
    vendor, model = _vendor_and_model(settings)
    name = key_env_name(settings)
    _value, source = resolve_key(settings, settings_path, env)
    needs = name is not None
    return KeyStatus(provider=vendor, model=model, key_env=name,
                     source=source, needs_key=needs,
                     has_key=(not needs) or source != SOURCE_MISSING)


def needs_first_run(settings: Settings, settings_path=None, env=None) -> bool:
    """True when the app should open Settings and ask for a key."""
    status = key_status(settings, settings_path, env)
    return status.needs_key and not status.has_key
