# Installing Winfall

Windows 10/11, Python 3.11+ for the pip routes. The core has **zero
required dependencies**; extras add capture, voice, background mode,
the tray app and Live transport helpers.

## pipx / uv (recommended)

```powershell
pipx install "winfall[all]"        # or: uv tool install "winfall[all]"
winfall doctor
winfall app                        # the orb app (first run asks for a key)
```

From a source checkout, double-click `Winfall.vbs` in the repo folder
instead (no console; `Winfall.bat` shows one for debugging). Make a
desktop shortcut to `Winfall.vbs` for one-click launch.

## From source

```powershell
git clone https://github.com/PrabhashNandan78/winfall
cd winfall
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[capture,voice,background,app]"
pip install PyAudio                # microphone backend for voice
winfall doctor
```

Extras: `[capture]` Pillow screenshots · `[voice]` SpeechRecognition
(+ PyAudio for the mic) · `[background]` uiautomation ·
`[app]` pystray tray icon · `[live]` websockets (optional; Live also
works over the built-in stdlib WebSocket client) · `[all]` everything
except the optional live helper.

## Single-file exe (PyInstaller)

Build on Windows:

```powershell
pip install pyinstaller ".[capture,voice,background,app]"
pyinstaller packaging/winfall.spec
dist\winfall.exe doctor
dist\winfall.exe app
```

The exe is not code-signed yet, so SmartScreen will warn on first run.

## Keys

In the app, paste your key into Settings (stored only in
`%APPDATA%\Winfall\.env`) or point Settings at an env file that holds
one; a real environment variable wins over both. Keys never go in
`settings.toml` and are never logged: `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`,
`GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `NVIDIA_API_KEY`,
`WINFALL_API_KEY` (custom), `WINFALL_MCP_TOKEN` (MCP HTTP),
`WINFALL_BRAIN_TOKEN` (brain server). Local models (Ollama, LM Studio,
vLLM) need no key.

## No telemetry

Winfall sends nothing anywhere except the screenshots/task text you
send to the model provider you picked (nothing at all for instant
commands or local models). Run logs stay on your machine.


---

📡 Signals: [free trading signals — daily picks](https://194-242-56-10.sslip.io/m/gh)
