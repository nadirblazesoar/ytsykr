# Security

Winfall can move your mouse and type on your keyboard. Treat it accordingly.

- **Dry-run is the default.** In the app, real input requires the
  Settings drive toggle (off by default) plus Drive mode; on the CLI,
  `--mode drive --live` plus typing `DRIVE`, every run.
- **Risky actions ask first.** Sending, deleting, paying, transferring or
  submitting requires an explicit yes at the prompt. Denied means skipped.
- **Credentials are never typed.** Commands that would type a password, OTP or
  similar secret are refused outright, even with confirmation.
- **Esc twice stops everything** in drive mode; Ctrl+C works everywhere.
- **Keys stay out of settings and logs.** Resolution order: real
  environment, then the app `.env` (`%APPDATA%\Winfall\.env`, written
  only by the Settings masked key field), then a user-chosen env file.
  Keys are never stored in `settings.toml` and never logged;
  `winfall doctor` reports provider, model and key *source* — never
  values.
- **Your screen goes to the model you pick.** While a planner task runs, a
  downscaled screenshot is sent to that provider. Use a local model
  (`--provider ollama:<model>`) if nothing should leave your machine. Do not
  run planner tasks while banking, trading or password managers are visible.
- **No telemetry.** Run logs (`runs/*.jsonl`) stay on your machine and contain
  commands and timings, not screenshots or keys. Nothing is phoned home.
- **Servers need tokens.** MCP HTTP (`WINFALL_MCP_TOKEN`) and the brain
  server (`WINFALL_BRAIN_TOKEN`) refuse to start without a bearer token,
  bind localhost by default, and refuse the reserved 8766/8877 ports.
  The same safety gate applies remotely: no orders, no credential
  typing, no broker screenshots, confirm-required actions refused.
- **Settings cannot weaken hard rules.** Turning off the risky-action
  prompt never enables credential typing or trade placement; drive mode
  needs its own Settings toggle (off by default) plus mode selection.
- **Takeover stops drive mode.** Grabbing the mouse or pressing a key
  during drive mode stops Winfall; Esc twice and the orb stop too.

Found a vulnerability? Please open a private security advisory on GitHub
instead of a public issue.
