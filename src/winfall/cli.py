# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""winfall command line: doctor | demo | run | replay | trading | mcp |
talk | app | live | brain.

Default is always dry-run. The trading profile merges Nandan-style stack
control (start/close apps, connection report, risk settings, journal) with
hard rules: never places/closes trades, broker windows are guide-only.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import sys
from pathlib import Path

from . import __version__
from .agent import Agent
from .capture import CaptureUnavailable, capture_screen, fake_frame
from .executor_windows import DryRunExecutor, WindowsExecutor
from .overlay import show_point
from .providers import FakeProvider, VENDORS, make_provider, resolve_provider
from .safety import Mode, SafetyGate
from .trading import (SettingsError, TradingAssistant, foreground_window_title,
                      load_config, parse_trading_command)
from .voice import VoiceUnavailable, speak, transcribe_once


def _confirm(prompt: str) -> bool:
    try:
        answer = input(f"{prompt}\nType yes to allow: ").strip().lower()
    except EOFError:
        return False
    return answer == "yes"


def _load_trading_config(args):
    return load_config(getattr(args, "config", None))


def cmd_doctor(args) -> int:
    print(f"winfall {__version__}")
    print(f"platform : {platform.system()} {platform.release()} ({sys.platform})")
    print(f"python   : {platform.python_version()}")
    for label, module, extra in (("capture (Pillow)", "PIL", "capture"),
                                 ("voice (SpeechRecognition)",
                                  "speech_recognition", "voice"),
                                 ("background (uiautomation)",
                                  "uiautomation", "background"),
                                 ("app tray (pystray)", "pystray", "app"),
                                 ("live (websockets, optional)",
                                  "websockets", "live")):
        present = importlib.util.find_spec(module) is not None
        hint = "" if present else f'  -> pip install "winfall[{extra}]"'
        print(f"{label:28}: {'installed' if present else 'missing'}{hint}")
    print("provider keys present (names only, values never shown):")
    for vendor, (_base, key_env, _model) in VENDORS.items():
        if key_env is None:
            print(f"  {vendor:12} no key needed (local)")
        else:
            print(f"  {vendor:12} {key_env}: "
                  f"{'set' if os.environ.get(key_env) else 'not set'}")
    try:
        config = resolve_provider()
        print(f"selected provider: {config.vendor}:{config.model} "
              f"({'ready' if config.has_key else 'key missing'})")
    except ValueError as exc:
        print(f"selected provider: invalid ({exc})")
    print("app (orb + Settings):")
    try:
        from . import keystore
        from .settings import default_settings_path, load_settings
        settings_path = default_settings_path()
        app_settings = load_settings(settings_path)
        status = keystore.key_status(app_settings, settings_path)
        print(f"  settings file: {settings_path} "
              f"({'exists' if settings_path.exists() else 'not created yet'})")
        print(f"  provider     : {status.describe()}")
        print(f"  mode         : {app_settings.mode} "
              f"(effective {app_settings.effective_mode().value}; "
              f"drive_enabled={app_settings.drive_enabled})")
        print(f"  env file     : {app_settings.env_file or 'not set'}")
        if keystore.needs_first_run(app_settings, settings_path):
            print("  first run    : no key yet — `winfall app` will open "
                  "Settings and ask")
    except Exception as exc:
        print(f"  settings     : error ({exc})")
    if sys.platform != "win32":
        print("note: real input/capture need Windows; dry-run, demo and guide "
              "logic work anywhere.")
    print("trading profile:")
    try:
        config = _load_trading_config(args)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"  config       : error ({exc})")
        return 0
    print(f"  config       : {config.config_path or 'not found (defaults; copy winfall.example.toml to winfall.toml)'}")
    names = ", ".join(a.name for a in config.apps) or "none"
    print(f"  apps         : {len(config.apps)} configured ({names})")
    print(f"  settings file: {config.settings_file} "
          f"({'exists' if config.settings_file.exists() else 'not created yet'})")
    journal = config.journal_path
    print(f"  journal      : {journal or 'not configured'}"
          + (f" ({'exists' if journal.exists() else 'missing'})" if journal else ""))
    print(f"  status file  : {config.status_file or 'not configured'}")
    print("  safety       : never places/closes trades; broker windows "
          "guide-only; bridges never closed")
    return 0


def cmd_demo(_args) -> int:
    print("winfall demo — scripted fake planner, dry-run, no key, no network, "
          "no input.")
    agent = Agent(provider=FakeProvider(), executor=DryRunExecutor(),
                  gate=SafetyGate(Mode.DRY_RUN),
                  capture_fn=lambda: fake_frame())
    result = agent.run("demo: show what a planned task looks like")
    print(f"summary: {result.summary}")
    if result.log_path:
        print(f"log: {result.log_path}  (winfall replay runs/)")
    return 0


def cmd_run(args) -> int:
    task = args.text
    if args.voice and not task:
        print("Listening… speak your task.")
        try:
            task = transcribe_once()
        except VoiceUnavailable as exc:
            print(f"voice unavailable: {exc}", file=sys.stderr)
            return 2
        print(f"heard: {task!r}")
    if not task:
        print('give a task: winfall run --text "open notepad"  (or --voice)',
              file=sys.stderr)
        return 2

    mode = Mode(args.mode)
    if mode in (Mode.DRIVE, Mode.BACKGROUND):
        word = "DRIVE" if mode is Mode.DRIVE else "BACKGROUND"
        if not args.live:
            print(f"{mode.value} mode really acts and requires --live.",
                  file=sys.stderr)
            return 2
        if mode is Mode.DRIVE:
            print("DRIVE mode: winfall will use your real mouse and keyboard.")
        else:
            print("BACKGROUND mode: winfall will act inside "
                  f"{args.target or 'the foreground app'} via UI Automation "
                  "elements; your pointer stays put. Broker/executor "
                  "windows are refused.")
        print("Esc twice stops it. Risky actions still ask first.")
        try:
            typed = input(f"Type {word} to confirm: ").strip()
        except EOFError:
            typed = ""
        if typed != word:
            print("not confirmed; nothing was run.")
            return 2
        try:
            if mode is Mode.DRIVE:
                from .takeover import TakeoverMonitor
                executor = WindowsExecutor(
                    cursor_speed=getattr(args, "cursor_speed", "default"),
                    takeover=TakeoverMonitor())
            else:
                from .uia import BackgroundExecutor
                executor = BackgroundExecutor(title=args.target)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    else:
        executor = DryRunExecutor()

    trading_assistant = None
    trading_intent = None
    gate = SafetyGate(mode, confirm=_confirm)
    if getattr(args, "profile", "default") == "trading":
        try:
            trading_config = _load_trading_config(args)
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            print(f"trading config error: {exc}", file=sys.stderr)
            return 2
        trading_assistant = TradingAssistant(
            trading_config, dry_run=not args.live)
        gate = SafetyGate(mode, confirm=_confirm, profile="trading",
                          broker_patterns=trading_config.broker_patterns,
                          foreground_title_fn=foreground_window_title)
        intent = trading_intent = parse_trading_command(task, trading_config)
        acting = intent is not None and intent.action in (
            "start_everything", "close_everything", "start_app", "close_app",
            "restart_app", "set_setting", "confirm")
        if args.live and acting and mode not in (Mode.DRIVE, Mode.BACKGROUND):
            print("LIVE trading profile: stack/settings changes will really "
                  "happen (trades are still never placed or closed).")
            try:
                typed = input("Type LIVE to confirm: ").strip()
            except EOFError:
                typed = ""
            if typed != "LIVE":
                print("not confirmed; nothing was run.")
                return 2
        elif not args.live and acting:
            print("trading profile: dry-run (add --live to really start/close "
                  "apps or apply settings).")

    gate.target_title = getattr(args, "target", None) or ""
    if mode is Mode.BACKGROUND and hasattr(executor, "window_title"):
        gate.target_title_fn = lambda: executor.window_title

    provider = None
    if trading_intent is not None:
        pass  # instant trading command: no planner needed
    else:
        try:
            config = resolve_provider(args.provider)
            if config.has_key:
                provider = make_provider(args.provider)
            else:
                print(f"note: {config.key_env} is not set; instant commands "
                      "still work, planner tasks will explain what to set.")
        except ValueError as exc:
            print(f"provider error: {exc}", file=sys.stderr)
            return 2

    private_target = getattr(args, "private_target", None)
    if private_target:
        from .capture import capture_window
        from .safety import is_broker_window
        if is_broker_window(private_target):
            print("private target refused: broker/executor windows are "
                  "never captured.", file=sys.stderr)
            return 2

    def capture():
        if private_target:
            from .capture import capture_window
            return capture_window(private_target)
        return capture_screen()

    capture_fn = capture
    if mode is not Mode.DRIVE:
        # Dry-run/guide may proceed blind with a warning if Pillow is missing.
        try:
            import PIL  # noqa: F401
        except ImportError:
            print('note: Pillow missing, planner gets no screenshot. '
                  'pip install "winfall[capture]"')
            capture_fn = None
    from .overlay import AnnotationState, show_annotation, show_text_reply
    from .overlay import annotation_from_command
    annotation_state = AnnotationState()
    agent = Agent(provider=provider, executor=executor,
                  gate=gate,
                  capture_fn=capture_fn, max_turns=args.max_turns,
                  voice_enabled=args.voice, speak_fn=speak,
                  point_fn=show_point if mode is Mode.GUIDE else None,
                  trading_assistant=trading_assistant,
                  trading_confirm=_confirm if args.live else None,
                  annotation_fn=lambda cmd: show_annotation(
                      annotation_from_command(cmd), state=annotation_state),
                  text_reply_fn=(lambda text: show_text_reply(
                      text, state=annotation_state))
                  if getattr(args, "text_replies", False) else None)
    print(f"mode: {mode.value}   task: {task}")
    try:
        result = agent.run(task)
    except CaptureUnavailable as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nstopped by Ctrl+C")
        return 130
    if not (trading_intent is not None and result.instant):
        print(f"summary: {result.summary or '(no done command)'}")
    if result.blocked:
        print(f"blocked commands: {len(result.blocked)}")
    if result.log_path:
        print(f"log: {result.log_path}")
    if getattr(result, "error", ""):
        print(f"error: {result.error}", file=sys.stderr)
        return 2
    return 0


def cmd_replay(args) -> int:
    path = Path(args.path)
    files = sorted(path.glob("*.jsonl")) if path.is_dir() else [path]
    entries = []
    for file in files:
        if not file.exists():
            print(f"no such file: {file}", file=sys.stderr)
            return 2
        for line in file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entries.append(json.loads(line))
    if not entries:
        print("no run log entries found.")
        return 0
    print(f"{'command':44} {'ok':4} {'capture':>8} {'infer':>8} {'dispatch':>9}")
    totals = {"capture_ms": 0.0, "inference_ms": 0.0, "dispatch_ms": 0.0}
    for entry in entries:
        print(f"{str(entry.get('command', ''))[:44]:44} "
              f"{'yes' if entry.get('allowed') else 'no':4} "
              f"{entry.get('capture_ms', 0):8.1f} "
              f"{entry.get('inference_ms', 0):8.1f} "
              f"{entry.get('dispatch_ms', 0):9.2f}")
        for key in totals:
            totals[key] += float(entry.get(key, 0) or 0)
    print(f"{len(entries)} action(s); total ms — capture {totals['capture_ms']:.1f}, "
          f"inference {totals['inference_ms']:.1f}, "
          f"dispatch {totals['dispatch_ms']:.2f}")
    return 0


def _trading_assistant(args, live: bool) -> TradingAssistant:
    return TradingAssistant(_load_trading_config(args), dry_run=not live)


def _typed_confirmation(word: str, what: str) -> bool:
    print(what)
    try:
        return input(f"Type {word} to confirm: ").strip() == word
    except EOFError:
        return False


def cmd_trading(args) -> int:
    try:
        config = _load_trading_config(args)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"trading config error: {exc}", file=sys.stderr)
        return 2
    action = args.trading_command
    if action in ("status", "brief", "journal", "paper-score"):
        assistant = TradingAssistant(config, dry_run=True)
        text = {"status": "what's connected", "brief": "morning brief",
                "journal": "close the day",
                "paper-score": "paper score"}[action]
        print(assistant.handle(text).text)
        return 0
    if action == "settings":
        assistant = TradingAssistant(config, dry_run=not args.live)
        if not args.set:
            print(assistant.handle("what are my settings").text)
            return 0
        if "=" not in args.set:
            print("use --set risk=50 (keys: risk, loss, target, rr)",
                  file=sys.stderr)
            return 2
        key, _, raw = args.set.partition("=")
        try:
            value = float(raw)
        except ValueError:
            print(f"not a number: {raw!r}", file=sys.stderr)
            return 2
        response = assistant.handle(f"set {key.strip()} to {value:g}")
        if response is None:
            print(f"unknown setting {key!r} (keys: risk, loss, target, rr)",
                  file=sys.stderr)
            return 2
        print(response.text)
        if response.needs_confirmation:
            if not args.live:
                print("dry-run: not applied. Re-run with --live to apply "
                      "after confirmation.")
                assistant.handle("cancel")
                return 0
            if _confirm("Apply this setting change?"):
                print(assistant.handle("confirm").text)
            else:
                print(assistant.handle("cancel").text)
        return 0
    if action in ("start", "close"):
        live = bool(args.live)
        assistant = TradingAssistant(config, dry_run=not live)
        if args.all or not args.app:
            text = "start everything" if action == "start" else "close everything"
        else:
            text = f"{action} {' '.join(args.app)}"
        if live and not _typed_confirmation(
                "LIVE", f"LIVE: really {action} "
                        f"{'the whole stack' if args.all or not args.app else ' '.join(args.app)}? "
                        "Trades are never placed or closed."):
            print("not confirmed; nothing was run.")
            return 2
        response = assistant.handle(text, confirm=_confirm if live else None)
        print(response.text)
        if response.needs_confirmation and not live:
            print("dry-run: confirmation not taken; nothing happened.")
            assistant.handle("cancel")
        return 0
    print(f"unknown trading command: {action}", file=sys.stderr)
    return 2


def cmd_mcp(args) -> int:
    """MCP server over stdio (default) or HTTP with bearer token."""
    from .mcp_server import WinfallMCPServer, serve_http

    server = WinfallMCPServer(allow_drive=args.allow_drive,
                              profile=args.profile,
                              provider_spec=args.provider,
                              decider_spec=args.decider,
                              private_target=args.private_target or "")
    if args.http:
        try:
            httpd = serve_http(server, bind=args.http,
                               allow_remote=args.allow_remote)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(f"winfall mcp HTTP on {args.http} (bearer token required); "
              "dry-run until set_mode", file=sys.stderr)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            return 130
        return 0
    print(f"winfall mcp ready (profile={args.profile}, "
          f"allow_drive={args.allow_drive}); dry-run until set_mode",
          file=sys.stderr)
    try:
        server.serve()
    except KeyboardInterrupt:
        return 130
    return 0


def cmd_app(args) -> int:
    from .app import run_app
    return run_app(settings_path=args.settings)


def cmd_brain(args) -> int:
    """Brain server: websocket remote/headless control (token required)."""
    from .brain_server import BrainServer
    try:
        server = BrainServer(allow_drive=args.allow_drive,
                             profile=args.profile,
                             provider_spec=args.provider)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"winfall brain on ws://{args.bind} (token required); "
          "dry-run until a task asks otherwise", file=sys.stderr)
    try:
        server.serve_forever(bind=args.bind,
                             allow_remote=args.allow_remote)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    return 0


def cmd_live(args) -> int:
    """Live mode (preview): realtime voice + screen session."""
    from .live import LiveSession, LiveUnavailable, connect_live
    mode = Mode(args.mode)
    if mode in (Mode.DRIVE, Mode.BACKGROUND):
        if not args.live:
            print(f"{mode.value} mode really acts and requires --live.",
                  file=sys.stderr)
            return 2
        word = "DRIVE" if mode is Mode.DRIVE else "BACKGROUND"
        if not _typed_confirmation(
                word, f"Live mode (preview) in {mode.value} mode. "
                      "Esc twice / Ctrl+C stops; speaking interrupts."):
            print("not confirmed; nothing was run.")
            return 2
    try:
        transport = connect_live(args.provider)
    except LiveUnavailable as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if mode is Mode.DRIVE:
        from .takeover import TakeoverMonitor
        executor = WindowsExecutor(cursor_speed=args.cursor_speed,
                                   takeover=TakeoverMonitor())
    elif mode is Mode.BACKGROUND:
        from .uia import BackgroundExecutor
        executor = BackgroundExecutor(title=args.target)
    else:
        executor = DryRunExecutor()
    gate = SafetyGate(mode, confirm=_confirm, profile=args.profile,
                      foreground_title_fn=foreground_window_title,
                      target_title=args.target or "")
    private_target = args.private_target

    def capture():
        if private_target:
            from .capture import capture_window
            return capture_window(private_target)
        return capture_screen()

    session = LiveSession(transport, gate=gate, executor=executor,
                          capture_fn=capture, speak_fn=speak)
    print("Winfall live (preview): talk naturally; speaking interrupts "
          "pending actions. Ctrl+C ends the session.")
    try:
        result = session.run()
    except KeyboardInterrupt:
        session.stop()
        return 130
    print(f"live session ended: {len(result.executed)} executed, "
          f"{len(result.blocked)} blocked, {result.cancelled} cancelled "
          "by barge-in")
    return 0


def cmd_talk(args) -> int:
    """Push-to-talk loop: hold Ctrl+Space, speak, release to run."""
    import threading

    from .hotkey import HotkeyUnavailable, PushToTalk
    from .overlay import Companion

    mode = Mode(args.mode)
    if mode in (Mode.DRIVE, Mode.BACKGROUND):
        word = "DRIVE" if mode is Mode.DRIVE else "BACKGROUND"
        if not args.live:
            print(f"{mode.value} mode really acts and requires --live.",
                  file=sys.stderr)
            return 2
        if not _typed_confirmation(
                word, f"{word} mode for this talk session. "
                      "Esc twice / Ctrl+C stops."):
            print("not confirmed; nothing was run.")
            return 2
    companion = Companion()
    companion.set_state("idle", "hold Ctrl+Space to talk")
    print("Winfall talk: hold Ctrl+Space, speak, release to run. "
          "Ctrl+C quits.")
    try:
        while True:
            ptt = PushToTalk()
            try:
                if not ptt.wait_for_press():
                    continue
            except HotkeyUnavailable as exc:
                print(str(exc), file=sys.stderr)
                return 2
            companion.set_state("listening", "listening…")
            heard: dict = {}

            def record():
                try:
                    heard["text"] = transcribe_once(timeout=60)
                except VoiceUnavailable as exc:
                    heard["error"] = str(exc)

            thread = threading.Thread(target=record, daemon=True)
            thread.start()
            ptt.wait_for_release()
            companion.set_state("thinking", "transcribing…")
            thread.join(timeout=20)
            if "error" in heard or not heard.get("text"):
                companion.set_state(
                    "error", heard.get("error", "nothing heard"))
                print(f"voice: {heard.get('error', 'nothing heard')}",
                      file=sys.stderr)
                if "SpeechRecognition" in heard.get("error", ""):
                    return 2
                continue
            task = heard["text"]
            print(f"heard: {task!r}")
            # Reuse the run pipeline; confirmation already taken above.
            run_args = argparse.Namespace(
                text=task, voice=True, mode=mode.value, live=True,
                provider=args.provider, max_turns=args.max_turns,
                profile=args.profile, config=args.config,
                target=args.target, decider="local", private_target=None,
                cursor_speed="default", text_replies=False)
            companion.set_state("working", task)
            code = cmd_run(run_args) if mode not in (
                Mode.DRIVE, Mode.BACKGROUND) else _run_confirmed(run_args)
            companion.set_state("done" if code == 0 else "error", task)
            speak("Done." if code == 0 else "That did not finish.")
    except KeyboardInterrupt:
        print("\nbye")
        companion.close()
        return 130


def _run_confirmed(args) -> int:
    """cmd_run without re-asking the typed confirmation (talk session)."""
    import builtins
    word = "DRIVE" if args.mode == Mode.DRIVE.value else "BACKGROUND"
    real_input = builtins.input
    builtins.input = lambda prompt="": word
    try:
        return cmd_run(args)
    finally:
        builtins.input = real_input


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="winfall",
        description="Talk, it clicks — voice + screen agent for Windows. "
                    "Dry-run by default.")
    parser.add_argument("--version", action="version",
                        version=f"winfall {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    doctor = sub.add_parser("doctor",
                            help="check platform, extras and provider keys")
    doctor.add_argument("--config", help="path to winfall.toml")
    sub.add_parser("demo", help="scripted dry-run; no key, network or input")
    run = sub.add_parser("run", help="run a task (dry-run unless told otherwise)")
    run.add_argument("--text", help="the task, e.g. \"open notepad and type hello\"")
    run.add_argument("--voice", action="store_true",
                     help="take the task from the microphone; speak replies")
    run.add_argument("--mode", choices=[m.value for m in Mode],
                     default=Mode.DRY_RUN.value)
    run.add_argument("--live", action="store_true",
                     help="required with --mode drive (real mouse/keyboard)")
    run.add_argument("--provider", "--model", dest="provider",
                     help="vendor:model, e.g. openrouter:anthropic/claude-haiku-4.5, "
                          "anthropic:claude-haiku-4-5, ollama:llama3.2-vision, "
                          "lmstudio:<model>, vllm:<model>")
    run.add_argument("--decider", default="local",
                     help="fast decider: local | off | vendor:model")
    run.add_argument("--private-target",
                     help="private mode: capture only this window "
                          "(title substring)")
    run.add_argument("--cursor-speed",
                     choices=["slow", "default", "fast", "instant"],
                     default="default")
    run.add_argument("--text-replies", action="store_true",
                     help="on-screen text reply bubble instead of voice")
    run.add_argument("--max-turns", type=int, default=25)
    run.add_argument("--profile", choices=["default", "trading"],
                     default="default",
                     help="trading: Nandan-style stack/settings/journal "
                          "commands + hard trading safety (never trades)")
    run.add_argument("--config", help="path to winfall.toml (trading profile)")
    run.add_argument("--target",
                     help="background mode: target window title substring "
                          "(default: foreground app)")
    mcp = sub.add_parser(
        "mcp", help="MCP server over stdio for Codex/Claude Code/Cursor "
                    "(dry-run unless --allow-drive)",
        description="MCP server over stdio for Codex/Claude Code/Cursor. "
                    "Dry-run unless --allow-drive; trading safety always "
                    "applies.")
    mcp.add_argument("--allow-drive", action="store_true",
                     help="allow drive/background acting over MCP "
                          "(default: dry-run/guide only)")
    mcp.add_argument("--profile", choices=["default", "trading"],
                     default="default")
    mcp.add_argument("--provider", "--model", dest="provider",
                     help="vendor:model planner for MCP tasks")
    mcp.add_argument("--http", metavar="HOST:PORT",
                     help="serve MCP over HTTP instead of stdio "
                          "(default bind 127.0.0.1:8770; bearer token "
                          "from WINFALL_MCP_TOKEN required)")
    mcp.add_argument("--allow-remote", action="store_true",
                     help="allow non-localhost HTTP bind (token still "
                          "required)")
    mcp.add_argument("--decider", default="local",
                     help="fast decider: local | off | vendor:model")
    mcp.add_argument("--private-target",
                     help="private mode: observe captures only this "
                          "window (title substring)")
    talk = sub.add_parser(
        "talk", help="push-to-talk: hold Ctrl+Space, speak, release to run",
        description="Push-to-talk: hold Ctrl+Space, speak, release to run. "
                    "Replies are spoken via Windows SAPI.")
    talk.add_argument("--mode", choices=[m.value for m in Mode],
                      default=Mode.DRY_RUN.value)
    talk.add_argument("--live", action="store_true",
                      help="required with drive/background mode")
    talk.add_argument("--provider", "--model", dest="provider",
                      help="vendor:model")
    talk.add_argument("--max-turns", type=int, default=25)
    talk.add_argument("--profile", choices=["default", "trading"],
                      default="default")
    talk.add_argument("--config", help="path to winfall.toml (trading profile)")
    talk.add_argument("--target", help="background target window title")
    app = sub.add_parser(
        "app", help="the Winfall app: floating orb, hold Ctrl+Space and "
                    "talk (first run opens Settings for your API key; "
                    "drive toggle off by default)")
    app.add_argument("--settings", help="path to settings.toml")
    live = sub.add_parser(
        "live", help="live mode (preview): realtime voice + screen "
                     "session; dry-run by default")
    live.add_argument("--provider", choices=["openai-realtime",
                                             "gemini-live"],
                      default="openai-realtime")
    live.add_argument("--mode", choices=[m.value for m in Mode],
                      default=Mode.DRY_RUN.value)
    live.add_argument("--live", action="store_true",
                      help="required with drive/background mode")
    live.add_argument("--profile", choices=["default", "trading"],
                      default="default")
    live.add_argument("--target", help="background target window title")
    live.add_argument("--private-target",
                      help="capture only this window (title substring)")
    live.add_argument("--cursor-speed",
                      choices=["slow", "default", "fast", "instant"],
                      default="default")
    brain = sub.add_parser(
        "brain", help="brain server: websocket remote/headless control "
                      "(WINFALL_BRAIN_TOKEN required)")
    brain.add_argument("--bind", default="127.0.0.1:8771")
    brain.add_argument("--allow-remote", action="store_true")
    brain.add_argument("--allow-drive", action="store_true")
    brain.add_argument("--profile", choices=["default", "trading"],
                       default="default")
    brain.add_argument("--provider", "--model", dest="provider",
                       help="vendor:model planner")
    replay = sub.add_parser("replay", help="timing table from run logs")
    replay.add_argument("path", nargs="?", default="runs/")
    trading = sub.add_parser(
        "trading", help="trading profile: stack, settings, journal "
                        "(dry-run by default; never places/closes trades)")
    trading.add_argument("--config", help="path to winfall.toml")
    tsub = trading.add_subparsers(dest="trading_command", required=True)
    for name, help_text in (
            ("status", "connection report for the configured stack"),
            ("brief", "morning brief: connections, settings, paper score"),
            ("journal", "close-the-day summary from the journal"),
            ("paper-score", "paper-trading score vs the abort line")):
        cmd = tsub.add_parser(name, help=help_text)
        cmd.add_argument("--config", default=argparse.SUPPRESS,
                         help="path to winfall.toml")
    for name in ("start", "close"):
        cmd = tsub.add_parser(name, help=f"{name} stack app(s); dry-run "
                                         "unless --live")
        cmd.add_argument("app", nargs="*", help="app name (default: whole stack)")
        cmd.add_argument("--all", action="store_true", help="whole stack")
        cmd.add_argument("--live", action="store_true",
                         help="really start/close (typed confirmation)")
        cmd.add_argument("--config", default=argparse.SUPPRESS,
                         help="path to winfall.toml")
    settings = tsub.add_parser("settings", help="show or set risk settings")
    settings.add_argument("--set", metavar="KEY=VALUE",
                          help="e.g. risk=50, loss=200, target=1000, rr=2.5")
    settings.add_argument("--live", action="store_true",
                          help="apply after confirmation (default: dry-run)")
    settings.add_argument("--config", default=argparse.SUPPRESS,
                          help="path to winfall.toml")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    handler = {"doctor": cmd_doctor, "demo": cmd_demo,
               "run": cmd_run, "replay": cmd_replay,
               "trading": cmd_trading, "mcp": cmd_mcp,
               "talk": cmd_talk, "app": cmd_app, "live": cmd_live,
               "brain": cmd_brain}[args.command]
    return handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
