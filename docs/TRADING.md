# Trading profile — Nandan features merged into Winfall

Winfall's trading profile merges the *features* of Nandan, a private
Windows trading-stack voice assistant, with Winfall's voice + screen agent:
one assistant that can run the apps around a trading session, report what
is connected, manage risk settings by voice, summarise the journal — and
guide you on screen — while **never trading for you**.

> **Status: alpha.** The logic is unit-tested (command parsing, settings
> ceilings/confirmation, connection report, start/close planning, journal
> maths, safety refusals). Stack control against a real trading stack still
> needs verification on the machine that runs that stack. Dry-run first.

## Setup

```powershell
copy winfall.example.toml winfall.toml   # then edit paths/app names
winfall doctor                           # trading section shows what was found
winfall trading status                   # connection report (read-only)
```

Config is found via `--config`, `$WINFALL_CONFIG`, `./winfall.toml`, then
`~/.winfall/winfall.toml`. Paths may use `~`, `$HOME` or `%USERPROFILE%`.
No secrets belong in the config.

## Commands (instant — no model call)

Run them as tasks, or use the `trading` subcommands:

```powershell
winfall run --profile trading --text "start everything"      # dry-run plan
winfall run --profile trading --live --text "start everything"
winfall trading status | brief | journal | paper-score
winfall trading start --all            # dry-run; add --live to really start
winfall trading close executor         # dry-run; --live asks first
winfall trading settings               # show settings + ceilings
winfall trading settings --set risk=50 # dry-run; --live confirms then applies
```

| Say / type | What happens |
|---|---|
| `start everything` / `start all` | Starts configured stack apps, skipping ones already running, then (live) prints the connection report. "All" means the trading stack only. |
| `close everything` | Confirms first (extra warning if a trade is reported open), closes the stack, assistant last, bridges never. |
| `start/close/restart <app>` | One app by name/alias. Executor close/restart always confirms first. |
| `what's connected` | Connection report: process scan + optional local health URLs, exact fix for anything missing, honest "cannot confirm" instead of guessing. |
| `angel connected?` | App/process state only — a broker session cannot be confirmed from here; reconnect is your click. |
| `morning brief` | Connections + settings + open-trade state + paper score. |
| `what are my settings` | Risk per trade, daily loss limit, daily target, risk:reward, with ceilings. |
| `set risk to 50` (also `loss`, `target`, `rr`) | Reads back old → new; applies only after `confirm`; expires in 120 s; `cancel` drops it. |
| `confirm` / `cancel` | Applies or drops the pending setting/stack action. |
| `close the day` | Journal summary for today. Squares off nothing. |
| `paper score` | Closed count, avg R, verdict only after 60 closed (configurable); abort line −0.06R. |

Voice works the same way: `winfall run --profile trading --voice`.

## Risk settings

Defaults: risk per trade 35, daily loss limit 150, daily target unset,
risk:reward 2:1. Hard ceilings a voice command can never cross:
risk ≤ 200, loss ≤ 500, target ≤ 5000, RR 1–5. Changes are written to the
settings JSON and appended to a `*.changes.jsonl` log. Settings are just
numbers other tools may read: they never change an open trade, never size
an order and never place one.

## Hard safety rules (enforced in code, not just documented)

- **Never trades.** Any task/command indicating buy/sell, place order,
  square off, exit/close trade or position, arm/disarm the executor or go
  live is refused outright, in every mode, even if confirmed. You place
  and close your own trades.
- **Broker windows are guide-only.** When the foreground window title
  matches broker/executor patterns (`dhan`, `angel`, `kite`, `zerodha`,
  `upstox`, `executor` — configurable), drive-mode clicking/typing is
  refused and screenshots are not taken or sent to a model. Guide mode
  (point + explain) is the only screen help there.
- **Reconnect is your click.** Broker login/reconnect is never clicked by
  Winfall; it can point at the button in guide mode.
- **Bridges are never closed.** Stack close excludes bridge processes by
  name pattern.
- **Confirmations.** Close-everything and executor close/restart confirm
  first, with an extra warning when a trade is reported open (from the
  optional status JSON; otherwise it says it cannot confirm).
- **Dry-run by default.** Starting/closing apps or applying settings
  requires `--live` plus a typed confirmation in the CLI.

## Journal format

`journal_path` points to a `.jsonl` file or a folder of them, one trade per
line, e.g. `{"date": "2026-12-15", "symbol": "EXAMPLE", "status": "closed",
"pnl": 120.5, "r": 1.5}`. `pnl` (or `net`/`profit`) and `r` (or
`r_multiple`) are optional but needed for net/avg-R. This is reporting
only — Winfall does not write trades or verify fills.


---

📡 Signals: [free trading signals — daily picks](https://194-242-56-10.sslip.io/m/gh)
