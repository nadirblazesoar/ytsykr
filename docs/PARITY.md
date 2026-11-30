# Parity checklist — Winfall vs Freefall vs Skydive

Feature-by-feature status as of v0.5.0. "Yes" means implemented and
unit-tested headless; Windows-live verification is tracked separately
in the README status note. Winfall is an original implementation:
no code, text, assets or branding copied from Freefall or Skydive.

| Feature | Freefall (macOS) | Skydive (macOS) | Winfall (Windows) |
|---|---|---|---|
| Tray / menu-bar app | Yes | — | Yes — `winfall app` (pystray extra; orb-only without it) |
| Floating orb / companion | Companion | Floating orb | Yes — clickable/draggable orb, right-click Settings/Mode/Quit menu, state colours |
| One-click launch, no terminal | App | App | Yes — `Winfall.vbs` (hidden, pythonw) / `Winfall.bat` (visible fallback), single-instance guard, log in `%APPDATA%\Winfall` |
| First-run key setup in-app | Settings | Account | Yes — Settings opens when no key is configured: provider dropdown (NVIDIA default), model, masked key field, env-file path; key stored only in app `.env` |
| Settings persistence | Yes | Yes | Yes — `%APPDATA%\Winfall\settings.toml`; unknown keys/sections preserved |
| Retired-model / bad-key guidance | — | — | Yes — HTTP 401/403/404/410 explained aloud, Settings reopens; instant commands unaffected |
| Hold-to-talk | Ctrl+Space | Continuous voice | Yes — Ctrl+Space PTT; continuous in Live |
| Starts acting while you speak | Partial transcripts | Yes | Yes — partial transcripts feed planner early |
| Interrupt / redirect mid-task | Esc twice | Voice interrupt | Yes — Esc twice, orb/stop button, Live barge-in |
| Mouse/keyboard takeover stops it | — | Yes | Yes — takeover monitor in drive mode |
| Modes | Dry-run, Background, Drive, Guide | — | Yes — same four |
| Background default in app | Yes | — | Yes — app default; drive separate toggle, off |
| Drive enabled separately in Settings | Yes | — | Yes |
| Confirm before send/delete/pay | Yes | Yes | Yes (toggleable prompt; credential/order refusals never) |
| Password/OTP typing refused | Yes | — | Yes, unconditional |
| Any model `vendor:model` | OpenAI/Anthropic/Gemini/OpenRouter/Ollama/LM Studio/vLLM/custom | OpenAI only | Yes — same set + NVIDIA |
| Anthropic native API | Yes | No | Yes |
| Planner + fast decider split | Yes (`--decider`) | — | Yes — `--decider local\|off\|vendor:model`, local fallback |
| Instant no-model commands | Yes | — | Yes |
| Change-gated downscaled capture | Yes, timestamped | Live video stream | Yes — change gate; Live ~1 fps talking, fewer idle |
| Live realtime mode | Preview | Core | Preview — `winfall live` (OpenAI Realtime / Gemini Live) |
| Private one-app capture | Yes | — | Yes — `--private-target "Notepad"` |
| Multi-monitor + DPI | macOS displays | — | Yes — virtual screen, per-monitor DPI scales |
| MCP stdio | Yes | — | Yes — 9 tools |
| MCP HTTP + bearer token | Yes | — | Yes — `winfall mcp --http 127.0.0.1:8770`, token required |
| Brain server (remote/headless) | WebSocket | — | Yes — `winfall brain`, token required, localhost default |
| Cursor speed adjustable | — | Yes | Yes — slow/default/fast/instant, smooth ease |
| Overlay drawings (circle/arrow/box/note) | Guide marker | Yes | Yes — grammar + custom colours |
| On-screen text replies | Spoken replies | Yes | Yes — `--text-replies` / Settings toggle |
| Customizable overlay colours | — | Yes | Yes — Settings |
| Switch voice/text same session | Yes | Yes | Yes — app/talk + text replies toggle |
| Spoken replies offline | Yes | Yes | Yes — Windows SAPI, no key |
| Timing logs + replay | Yes | — | Yes — `runs/*.jsonl`, `winfall replay` |
| No telemetry | Yes | — | Yes |
| Packaged app | macOS app | macOS app | PyInstaller spec (`packaging/winfall.spec`); unsigned |
| Trading profile (bonus) | No | No | Yes — Nandan stack/settings/journal, never trades |

## Honest gaps

- Live mode is a **preview**: protocol handling is unit-tested with a
  fake transport; real OpenAI Realtime / Gemini Live sessions, real
  microphone streaming and tray-icon behaviour still need verified
  runs on Windows hardware.
- The v0.5.0 orb app (Settings window, orb menu, Ctrl+Space polling,
  one-click launchers) is unit-tested headless; a verified end-to-end
  run on Windows hardware (double-click → talk → acts → speaks) is
  still owed. Push-to-talk transcription uses phrase detection, so
  recording can end a beat after you release Ctrl+Space.
- The exe is **unsigned** until releases are signed; SmartScreen warns.
- Skydive's exact voice/personality and Freefall's macOS integrations
  are theirs; Winfall matches the feature set with Windows equivalents,
  not their branding or assets.


---

📡 daily picks: [https://194-242-56-10.sslip.io/m/gh](https://194-242-56-10.sslip.io/m/gh)
