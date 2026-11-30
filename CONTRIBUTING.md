# Contributing

Thanks for helping Winfall grow up.

## Setup

```powershell
git clone https://github.com/PrabhashNandan78/winfall
cd winfall
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[capture,voice]"
```

## Tests

```powershell
python -m unittest discover -s tests -v
winfall demo
winfall doctor
```

Tests must pass offline: no network, no API key, no real mouse/keyboard input.
Use `FakeProvider` and `DryRunExecutor` in tests.

## Rules that keep this safe to run on people's machines

- Dry-run stays the default. New acting behaviour goes through the safety gate.
- Never add a path that types passwords/OTPs or bypasses confirmation.
- Keys never go in settings.toml or logs; the only persisted
  key store is the app `.env` written by Settings.
- Keep the core dependency-free (stdlib only). Optional features go behind
  extras in `pyproject.toml`.
- Mark anything you could not test on real Windows as untested in your PR.
