# Architecture

```
voice / text / MCP ──► instant matcher ──hit──► safety gate ──► executor
                      │ miss                                  ▲
                      ▼                                       │
              screen capture (change-gated)                   │
                      │                                       │
                      ▼                                       │
              planner model (streamed, one command per line)──┘
                      │
              local decider (done? risky? addressed to me?) — offline rules
```

## Pieces

| Module | Role |
|---|---|
| `commands.py` | The one-command-per-line grammar; parser + validation. Coordinates are screenshot pixels. |
| `instant.py` | No-model fast path: scroll, tabs, zoom, press, click, type, open, again. |
| `safety.py` | Modes (dry-run / guide / background / drive), risky-action confirmation, credential refusal, trading order/broker rules. Every command passes here. |
| `uia.py` | Background mode: UI Automation element table (`#N`, password fields excluded) + `BackgroundExecutor` (Invoke/Value/SetFocus inside the target app, pointer untouched). Optional `uiautomation` extra. |
| `mcp_server.py` | Stdlib JSON-RPC 2.0 MCP server over stdio: observe / run_task / act / decide / point / stop / set_mode, all through the safety gate. Dry-run unless `--allow-drive`; confirm-required actions refused (no human channel). |
| `hotkey.py` | Push-to-talk: Ctrl+Space hold/release polling (`GetAsyncKeyState`), injectable key state for tests. |
| `executor_windows.py` | `DryRunExecutor` (records) and `WindowsExecutor` (ctypes `SendInput`, unicode typing, cursor/screen queries). Imports safely off Windows. |
| `capture.py` | Pillow `ImageGrab` screenshot, downscaled to 1280px wide JPEG; SHA-256 change gate so unchanged frames are not resent. |
| `providers.py` | Any-model planner over OpenAI-compatible chat completions via `urllib`. SSE streaming; each complete command line is dispatched as it arrives. `FakeProvider` for demo/tests. |
| `decider.py` | Offline heuristic answers to typed yes/no questions, so the big model only plans. |
| `voice.py` | Optional SpeechRecognition input; spoken replies via Windows SAPI (PowerShell). |
| `overlay.py` | Guide-mode marker (transparent topmost circle + label) and the companion pill (idle/listening/thinking/working/paused/done/error), headless-safe. |
| `agent.py` | The loop: instant first, else capture → planner stream → parse → gate → executor. JSONL run log with capture/inference/dispatch timings; Esc-twice stop on Windows. |
| `cli.py` | `doctor`, `demo`, `run`, `replay`, `trading`, `mcp`, `talk`, `app`, `live`, `brain`. Dry-run by default; drive/background need `--live` + typed confirmation. |
| `settings.py` / `app.py` | Persisted app settings (background default, drive toggle off, cursor speed, colours, private target) + tray app: floating orb, Settings window, Esc-twice. Logic headless-testable; pystray/tkinter are lazy shells. |
| `live.py` | Live preview: realtime session over injectable transport; change+rate-gated frames, tool calls → grammar → gate, barge-in cancels pending. |
| `brain_server.py` / `wsproto.py` | WebSocket remote/headless control (token auth, localhost default) over a stdlib RFC 6455 implementation; same gate via MCP tools. |
| `takeover.py` | Human mouse/keyboard takeover detection for drive mode (injectable input state). |

## Design choices

- **Stdlib-first core.** Zero required dependencies; Pillow,
  SpeechRecognition and uiautomation are optional extras. The MCP server is
  hand-rolled JSON-RPC over stdio — no SDK. Windows input is raw `SendInput`
  through ctypes, so there is no pyautogui-style dependency to break.
- **Text command lines, not tool calls.** Any model that can write lines can
  drive Winfall, including small local models through Ollama. Lines are
  validated by the parser and gated by safety before execution.
- **Screenshot pixels in, screen pixels out.** The planner sees a 1280px-wide
  frame; the agent sets `executor.scale` so clicks land correctly on
  high-DPI displays. Multi-monitor virtual screen and per-monitor DPI
  scales live in `capture.py`; private mode crops to one window.
- **Proof over claims.** Every action logs capture/inference/dispatch
  milliseconds to `runs/*.jsonl`; `winfall replay runs/` prints the table.

Parity status vs Freefall/Skydive: [PARITY.md](PARITY.md).
Install routes (pipx/uv/exe): [INSTALL.md](INSTALL.md).


---

📡 free trading signals — daily picks → [https://194-242-56-10.sslip.io/m/gh](https://194-242-56-10.sslip.io/m/gh)
