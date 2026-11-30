> 📊 **free trading signals — daily picks** · [daily picks](https://194-242-56-10.sslip.io/m/gh)

# Winfall

**The open-source Skydive alternative for Windows. Talk, it clicks.**

Winfall is a voice + screen agent for Windows, in the style of OpenAI
Skydive: say or type what you want, and it looks at your screen, plans one
command per line, passes every command through a safety gate, and acts — or,
by default, only shows you what it *would* do. Unlike Skydive, Winfall is
free and open source (MIT), runs on Windows, and works with any model:
OpenAI, Anthropic, Gemini, OpenRouter, NVIDIA, or a local Ollama /
LM Studio / vLLM model that keeps your screen on your own machine.

> **Status: alpha (v0.5.0).** 181 unit tests pass. v0.5.0 makes the
> app the product: double-click `Winfall.vbs`, the orb appears, hold
> Ctrl+Space and talk — first run opens Settings for your API key
> (NVIDIA by default), no terminal and no environment variables to set
> by hand. Background mode, companion and guide overlay were verified
> live on Windows 11 in earlier versions; the v0.5.0 orb/Settings flow
> is unit-tested headless and still needs a verified run on real
> hardware, as do the tray icon, realtime Live sessions and MCP-client
> interop. Expect rough edges; dry-run first, always. Full checklist:
> [docs/PARITY.md](docs/PARITY.md).

## Quickstart (the app)

1. Install once (below), then **double-click `Winfall.vbs`** in the repo
   folder — or make a desktop shortcut to it. No console window; a
   floating **orb** appears. (`Winfall.bat` is the visible-console
   fallback for debugging; logs go to `%APPDATA%\Winfall\winfall.log`.)
2. **First run** opens Settings: pick a provider (NVIDIA default,
   model `nvidia/nemotron-3.5-super-vl-120b-a12b`), paste your API key
   into the masked field — or point Winfall at an env file that already
   holds one — and Save. The key is stored only in
   `%APPDATA%\Winfall\.env`, never in settings or logs. Instant
   commands work with no key at all.
3. **Hold Ctrl+Space, talk, release** (or click the orb): "scroll
   down", "open notepad", "open browser and search GitHub". Winfall
   acts and speaks its replies. Right-click the orb for Settings,
   Mode and Quit.
4. To let it really drive your mouse/keyboard, open Settings, tick
   **Enable drive mode** (off by default) and set Mode to **Drive**.
   Sending/deleting/paying still asks first; passwords/OTPs are never
   typed; Esc twice stops it.

## Winfall vs Skydive vs Freefall

|  | Winfall | OpenAI Skydive | Freefall |
|---|---|---|---|
| Platform | **Windows** | macOS | macOS |
| Open source | Yes, MIT | No | Yes, MIT |
| Models | Any: OpenAI, Anthropic, Gemini, OpenRouter, NVIDIA, Ollama/LM Studio/vLLM local | OpenAI | Any |
| Price | Free (you pay your model usage, or $0 local) | Paid plan | Free (model usage) |
| Modes | Dry-run, Guide, Background, Drive | — | Dry-run, Background, Drive, Guide |
| Instant no-model commands | Yes | — | Yes |
| Trading profile | Yes (stack control, risk settings, guide-only broker safety) | No | No |
| Background mode / MCP server | Yes (stdio + HTTP) | — | Yes |
| Tray app + Settings, floating orb | Yes | Orb | Menu-bar + companion |
| Live mode (always-on voice+screen) | Preview | Yes | Preview |
| Private one-app capture | Yes | — | Yes |
| Takeover stop (grab mouse/keys) | Yes | Yes | — |
| Annotations (circle/arrow/note) | Yes | Yes | Guide marker |
| Brain server (remote/headless) | Yes | — | Yes |

Winfall is not affiliated with OpenAI or Freefall. "Skydive" is used here
only to describe the category of product Winfall is an alternative to.

## Features

- **Dry-run by default.** In the app, real input needs the Settings
  drive toggle (off by default) plus Drive mode; on the CLI it needs
  `--live` and typing `DRIVE` to confirm, every run.
- **Instant commands, no model.** "scroll down", "next tab", "zoom in",
  "press ctrl+t", "click", "type hello", "open notepad", "again" — matched
  locally, no API key, no network.
- **Any model.** One `vendor:model` string picks the planner: OpenAI,
  OpenRouter, Gemini, NVIDIA, a local Ollama model, or any OpenAI-compatible
  server. No vendor SDKs; the core is Python stdlib only.
- **Commands run as they stream.** The planner writes one command per line and
  each line is dispatched the moment it is complete.
- **Safety gate.** Guide mode only points and explains, never acts. Sending,
  deleting, paying or transferring asks first. Typing passwords/OTPs is
  refused outright. Esc twice stops drive mode.
- **Change-gated screenshots.** Unchanged frames are not resent to the model.
- **Timing logs.** Every action records capture/inference/dispatch
  milliseconds to `runs/*.jsonl`; `winfall replay runs/` prints the table.
- **Voice (optional).** Microphone input via SpeechRecognition; spoken replies
  via Windows SAPI, no key needed.
- **Background mode.** Acts inside one app through its UI Automation
  element table (`press #3`, `type #5 "hello"`) while your pointer stays
  put and another app can stay in front. Password fields are never listed
  or typed into. Needs the `[background]` extra.
- **MCP server.** `winfall mcp` lets Codex, Claude Code or Cursor observe
  the screen, run tasks and act — through the same safety gate. Dry-run
  unless you start it with `--allow-drive`; confirm-required actions are
  refused over MCP (no human confirm channel).
- **Push-to-talk + companion.** `winfall talk`: hold Ctrl+Space, speak,
  release to run; a small on-screen pill shows idle / listening /
  thinking / working / done. Partial transcripts start planning while
  you are still speaking.
- **The app.** Double-click `Winfall.vbs` (or `winfall app`): floating
  orb (click to talk, right-click for Settings / Mode / Quit, drag to
  move), Ctrl+Space push-to-talk from anywhere, spoken replies, tray
  icon with the `[app]` extra, single-instance guard. Settings persist
  to `%APPDATA%\Winfall\settings.toml`: provider + model (NVIDIA
  default), masked API-key field (stored in the app `.env` only) or an
  env-file path, mode (background default), drive toggle off by
  default, cursor speed, overlay colours, text-or-spoken replies,
  private target app, max planner steps. A retired model or a key
  without inference permission (HTTP 403/404/410) is explained out loud
  and Settings reopens so switching provider/model is one dropdown.
- **Live mode (preview).** `winfall live`: realtime voice + screen
  session (OpenAI Realtime / Gemini Live); change-gated frames at
  ~1 fps while you talk, fewer idle; speaking interrupts pending
  actions (barge-in); every action still passes the safety gate.
  Dry-run by default.
- **Private mode.** `--private-target "Notepad"` captures only that
  window — nothing else on the desktop reaches the model.
- **Takeover stop.** In drive mode, grabbing the mouse or pressing a
  key stops Winfall immediately. Esc twice and the orb stop button
  also work.
- **Annotations.** `circle X Y R`, `arrow X1 Y1 X2 Y2`, `box …`,
  `note X Y "text"` draw on screen in your chosen colour;
  `--text-replies` shows reply bubbles instead of speaking.
- **MCP HTTP + brain server.** `winfall mcp --http 127.0.0.1:8770`
  (bearer token required) and `winfall brain` (WebSocket remote /
  headless control, token required, localhost by default).
- **Trading profile.** Nandan-style stack control merged in: "start
  everything", connection report, morning brief, risk settings with hard
  ceilings and confirm-before-apply, journal/paper score — all instant, no
  model. Hard rules: Winfall **never places or closes trades**, broker
  windows are guide-only (no drive input, no screenshots), reconnect is
  always your click, bridges are never closed. See
  [docs/TRADING.md](docs/TRADING.md).

## Install (Windows)

Requires Python 3.11+.

```powershell
git clone https://github.com/PrabhashNandan78/winfall
cd winfall
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[capture,voice,background,app]"
```

The core has zero required dependencies; `[capture]` adds Pillow for
screenshots, `[voice]` adds SpeechRecognition (microphone input also needs
PyAudio: `pip install PyAudio`), `[background]` adds uiautomation for
background mode, and `[app]` adds the pystray tray icon. pipx/uv and
single-file exe routes: [docs/INSTALL.md](docs/INSTALL.md).

## Quickstart

```powershell
winfall doctor   # platform, extras, which provider keys are set (names only)
winfall demo     # scripted fake planner, dry-run: no key, no network, no input
```

Instant commands need no key at all:

```powershell
winfall run --text "scroll down"
winfall run --text "open notepad"
```

Planner tasks need a model. In the app, Settings handles the key for
you. On the CLI, set one key in your environment (never commit it):

```powershell
$env:OPENROUTER_API_KEY = "..."
winfall run --text "open notepad and type hello"                 # dry-run plan
winfall run --text "show me the save button" --mode guide        # points, never acts
winfall run --text "open notepad and type hello" --mode drive --live
```

Or keep everything on your machine with a local vision model:

```powershell
winfall run --text "open notepad and type hello" --provider ollama:llama3.2-vision
```

Voice:

```powershell
winfall run --voice            # speak the task; replies are spoken back
winfall talk                   # push-to-talk: hold Ctrl+Space, release to run
```

Background mode (act inside one app, pointer stays put):

```powershell
winfall run --mode background --live --target "Notepad" --text "type hello in the editor"
```

Trading profile (copy `winfall.example.toml` to `winfall.toml` first):

```powershell
winfall trading status                                   # connection report
winfall run --profile trading --text "start everything"  # dry-run plan
winfall run --profile trading --text "set risk to 50"    # confirm to apply
winfall trading brief                                    # morning brief
```

## Modes

| Mode | What it does | Your mouse/keyboard |
|---|---|---|
| `dry-run` (default) | Plans, logs, prints every command | untouched |
| `guide` | Points with an on-screen marker and explains; acting commands are blocked | untouched |
| `background` | Acts inside the target app via UI Automation elements (`press #N`); CLI needs `--live` + typed `BACKGROUND` | never moves |
| `drive` | Real input via `SendInput`; app needs the Settings drive toggle + Drive mode, CLI needs `--live` + typed `DRIVE` | moves — Esc twice stops |

## Command grammar

The planner (and the logs) speak one command per line; coordinates are
screenshot pixels:

```
click X Y [left|right|middle]   double X Y        move X Y
drag X1 Y1 X2 Y2                scroll X Y DX DY  (DY negative = down)
type "text"                     press KEY[+KEY]   wait MS
open "app name" or "https://…"  say "short reply" point X Y "label"
press #N                        focus #N          type #N "text"
circle X Y R                    arrow X1 Y1 X2 Y2 box X1 Y1 X2 Y2
note X Y "text"                 done "summary"
```

## Use it from other agents (MCP)

`winfall mcp` serves MCP over stdio: `winfall_observe`, `winfall_run_task`,
`winfall_task_status`, `winfall_tasks`, `winfall_act`, `winfall_decide`,
`winfall_point`, `winfall_stop`, `winfall_set_mode`. It starts in dry-run;
drive/background acting needs `--allow-drive`. Trading safety always applies
over MCP: order actions refused, broker windows guide-only (no screenshot,
no input), confirm-required actions refused.

Claude Code:

```powershell
claude mcp add winfall -- winfall mcp
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.winfall]
command = "winfall"
args = ["mcp"]
```

Cursor (`.cursor/mcp.json`):

```json
{ "mcpServers": { "winfall": { "command": "winfall", "args": ["mcp"] } } }
```

Add `"--allow-drive"` to `args` only when you want the other agent to really
act; add `"--profile", "trading"` for the trading profile.

HTTP transport (same tools and gate, bearer token required):

```powershell
$env:WINFALL_MCP_TOKEN=<redacted>
winfall mcp --http 127.0.0.1:8770
```

Remote/headless control: `winfall brain` (WebSocket, `WINFALL_BRAIN_TOKEN`
required, localhost by default).

## Privacy

While a planner task runs, a downscaled screenshot and your task text are sent
to the model provider you picked — that is how screen agents work. Instant
commands send nothing. A local Ollama model keeps everything on your machine.
API keys come from your environment, from the app `.env` file
(`%APPDATA%\Winfall\.env`, written only by the Settings key field), or
from an env file you point Settings at — in that order. They are never
put in `settings.toml` and never logged; `winfall doctor` reports the
provider, model and which source supplied the key, never the value. Do
not run planner tasks while banking, trading or password
managers are on screen. See [SECURITY.md](SECURITY.md).

## Roadmap

- Signed releases (the PyInstaller exe is unsigned today)
- Verified Live/tray/MCP-client runs on more Windows hardware
- Published latency benchmarks

Architecture notes: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
Contributing: [CONTRIBUTING.md](CONTRIBUTING.md).

## Credit

Inspired by [Freefall](https://github.com/walidboulanouar/freefall), the
open-source voice + screen agent for macOS, and built as a Windows
alternative to OpenAI Skydive. Winfall is an original, independent
implementation and is not affiliated with Freefall or OpenAI.

## License

MIT — see [LICENSE](LICENSE).


---

**📡 free trading signals — daily picks** → https://194-242-56-10.sslip.io/m/gh
