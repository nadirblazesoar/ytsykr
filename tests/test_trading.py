# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from winfall.agent import Agent
from winfall.cli import main as cli_main
from winfall.commands import parse_command
from winfall.executor_windows import DryRunExecutor
from winfall.safety import Mode, SafetyGate, is_broker_window, is_order_action
from winfall.trading import (AppConfig, ProcessInfo, SettingsError,
                             SettingsStore, StackController, TradingAssistant,
                             TradingConfig, close_the_day_text,
                             connection_report, load_config,
                             paper_score_text, parse_trading_command,
                             summarise_journal)


def make_config(tmp: Path) -> TradingConfig:
    return TradingConfig(
        apps=(
            AppConfig("Market Lab", start_command="start-lab",
                      process_matches=("market-lab",),
                      health_url="http://127.0.0.1:8810/health",
                      aliases=("lab",)),
            AppConfig("MWS Charts", start_command="start-charts",
                      process_matches=("mws-charts",), aliases=("mws", "charts")),
            AppConfig("Dhan executor", start_command="start-executor",
                      process_matches=("executor.py",), aliases=("executor",),
                      role="executor"),
            AppConfig("MarketNotch", start_command="start-notch",
                      process_matches=("MarketNotch",), optional=True,
                      aliases=("notch",)),
        ),
        settings_file=tmp / "settings.json",
        journal_path=tmp / "journal.jsonl",
        status_file=tmp / "status.json",
    )


class TradingTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.config = make_config(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def assistant(self, processes=(), dry_run=True, **kwargs):
        return TradingAssistant(
            self.config, dry_run=dry_run,
            process_provider=lambda: list(processes),
            health_checker=lambda url: False, **kwargs)


class TestTradingParsing(TradingTestCase):
    def test_stack_and_report_commands(self):
        cases = {
            "start everything": "start_everything",
            "start all": "start_everything",
            "close everything": "close_everything",
            "what's connected": "status",
            "angel connected?": "angel_status",
            "morning brief": "brief",
            "what are my settings": "settings",
            "close the day": "close_day",
            "paper score": "paper_score",
            "confirm": "confirm",
            "cancel": "cancel",
            "nandan, start everything": "start_everything",
        }
        for text, action in cases.items():
            intent = parse_trading_command(text, self.config)
            self.assertIsNotNone(intent, text)
            self.assertEqual(intent.action, action, text)

    def test_app_commands_by_alias(self):
        intent = parse_trading_command("restart executor", self.config)
        self.assertEqual(intent.action, "restart_app")
        self.assertEqual(intent.app.name, "Dhan executor")
        intent = parse_trading_command("start charts", self.config)
        self.assertEqual(intent.app.name, "MWS Charts")
        intent = parse_trading_command("close the lab", self.config)
        self.assertEqual((intent.action, intent.app.name),
                         ("close_app", "Market Lab"))

    def test_setting_commands(self):
        for text, key, value in [
                ("set risk to 50", "risk_per_trade", 50.0),
                ("set daily loss limit to 200", "daily_loss_limit", 200.0),
                ("set target to 1000", "daily_target", 1000.0),
                ("set rr to 2.5", "risk_reward", 2.5)]:
            intent = parse_trading_command(text, self.config)
            self.assertEqual((intent.action, intent.key, intent.value),
                             ("set_setting", key, value), text)

    def test_non_trading_returns_none(self):
        self.assertIsNone(parse_trading_command(
            "find the cheapest flight to Delhi", self.config))
        self.assertIsNone(self.assistant().handle("scroll down"))


class TestSettings(TradingTestCase):
    def test_defaults_and_ceilings(self):
        store = SettingsStore(self.tmp / "s.json")
        self.assertEqual(store.load()["risk_per_trade"], 35.0)
        self.assertEqual(store.load()["daily_loss_limit"], 150.0)
        for key, too_big in [("risk_per_trade", 201), ("daily_loss_limit", 501),
                             ("daily_target", 5001), ("risk_reward", 5.5)]:
            with self.assertRaises(SettingsError, msg=key):
                store.propose(key, too_big)
        with self.assertRaises(SettingsError):
            store.propose("risk_reward", 0.5)  # RR floor is 1

    def test_confirm_applies_and_logs(self):
        store = SettingsStore(self.tmp / "s.json")
        pending = store.propose("risk_per_trade", 50)
        self.assertEqual((pending["old"], pending["new"]), (35.0, 50.0))
        self.assertEqual(store.load()["risk_per_trade"], 35.0)  # not yet
        applied = store.confirm()
        self.assertEqual(applied["new"], 50.0)
        self.assertEqual(store.load()["risk_per_trade"], 50.0)
        log = [json.loads(line) for line in
               store.change_log.read_text().splitlines()]
        self.assertEqual((log[0]["key"], log[0]["old"], log[0]["new"]),
                         ("risk_per_trade", 35.0, 50.0))

    def test_cancel_and_expiry(self):
        now = [1000.0]
        store = SettingsStore(self.tmp / "s.json", clock=lambda: now[0], ttl=60)
        store.propose("risk_per_trade", 50)
        self.assertTrue(store.cancel())
        self.assertIsNone(store.confirm())
        store.propose("risk_per_trade", 60)
        now[0] += 61  # pending expired
        self.assertIsNone(store.pending())
        self.assertIsNone(store.confirm())
        self.assertEqual(store.load()["risk_per_trade"], 35.0)

    def test_voice_flow_dry_run_does_not_write(self):
        assistant = self.assistant(dry_run=True)
        response = assistant.handle("set risk to 50")
        self.assertTrue(response.needs_confirmation)
        self.assertIn("35 -> 50", response.text)
        response = assistant.handle("confirm")
        self.assertIn("dry-run", response.text)
        self.assertFalse(self.config.settings_file.exists())

    def test_voice_flow_live_applies(self):
        assistant = self.assistant(dry_run=False)
        assistant.handle("set rr to 3")
        response = assistant.handle("confirm")
        self.assertIn("applied and logged", response.text)
        self.assertEqual(
            SettingsStore(self.config.settings_file).load()["risk_reward"], 3.0)

    def test_ceiling_refused_by_voice(self):
        response = self.assistant().handle("set risk to 500")
        self.assertIn("hard ceiling", response.text)
        self.assertIn("nothing changed", response.text)


class TestConnectionReport(TradingTestCase):
    def test_report_running_missing_and_fix(self):
        processes = [ProcessInfo("market-lab.exe", 10),
                     ProcessInfo("executor.py", 11)]
        report = connection_report(
            self.config, process_provider=lambda: processes,
            health_checker=lambda url: True)
        text = report.text()
        self.assertIn("Market Lab: connected", text)
        self.assertIn("MWS Charts: NOT running", text)
        self.assertIn("fix:", text)
        self.assertIn("Missing: MWS Charts", text)
        self.assertNotIn("MarketNotch", text.split("Missing:")[1])  # optional

    def test_cannot_confirm_when_process_list_unavailable(self):
        report = connection_report(
            self.config, process_provider=lambda: None,
            health_checker=lambda url: None)
        self.assertIn("cannot confirm", report.text())

    def test_angel_status_is_honest(self):
        response = self.assistant().handle("angel connected?")
        self.assertIn("cannot be confirmed", response.text)
        self.assertIn("your own click", response.text)


class TestStackControl(TradingTestCase):
    def test_start_skips_running_and_dry_run_runs_nothing(self):
        ran = []
        assistant = TradingAssistant(
            self.config, dry_run=True,
            process_provider=lambda: [ProcessInfo("market-lab.exe", 1)],
            runner=lambda cmd, cwd="": ran.append(cmd),
            health_checker=lambda url: True)
        response = assistant.handle("start everything")
        self.assertIn("skip Market Lab: already running", response.text)
        self.assertIn("would start MWS Charts", response.text)
        self.assertEqual(ran, [])  # dry-run

    def test_start_live_runs_only_missing(self):
        ran = []
        assistant = TradingAssistant(
            self.config, dry_run=False,
            process_provider=lambda: [ProcessInfo("market-lab.exe", 1)],
            runner=lambda cmd, cwd="": ran.append(cmd),
            health_checker=lambda url: True)
        assistant.handle("start everything")
        self.assertEqual(ran, ["start-charts", "start-executor", "start-notch"])

    def test_close_everything_needs_confirmation_and_warns_open_trade(self):
        (self.tmp / "status.json").write_text('{"open_trade": true}')
        killed = []
        assistant = TradingAssistant(
            self.config, dry_run=False,
            process_provider=lambda: [ProcessInfo("executor.py", 2)],
            killer=lambda app, procs: killed.append(app.name),
            health_checker=lambda url: True)
        response = assistant.handle("close everything")
        self.assertTrue(response.needs_confirmation)
        self.assertIn("WARNING: a trade is reported OPEN", response.text)
        self.assertEqual(killed, [])  # nothing closed before confirm
        assistant.handle("confirm")
        self.assertIn("Dhan executor", killed)

    def test_close_everything_cancel(self):
        killed = []
        assistant = TradingAssistant(
            self.config, dry_run=False, process_provider=lambda: [],
            killer=lambda app, procs: killed.append(app.name),
            health_checker=lambda url: True)
        assistant.handle("close everything")
        self.assertIn("Cancelled", assistant.handle("cancel").text)
        self.assertEqual(killed, [])

    def test_executor_restart_confirms_first(self):
        events = []
        assistant = TradingAssistant(
            self.config, dry_run=False,
            process_provider=lambda: [ProcessInfo("executor.py", 2)],
            runner=lambda cmd, cwd="": events.append(("start", cmd)),
            killer=lambda app, procs: events.append(("close", app.name)),
            health_checker=lambda url: True)
        response = assistant.handle("restart executor")
        self.assertTrue(response.needs_confirmation)
        self.assertEqual(events, [])
        assistant.handle("confirm")
        self.assertEqual(events, [("close", "Dhan executor"),
                                  ("start", "start-executor")])

    def test_bridges_never_closed_and_self_last(self):
        config = TradingConfig(
            apps=(AppConfig("VS Code bridge", process_matches=("vscode_bridge",)),
                  AppConfig("Market Lab", process_matches=("market-lab",)),
                  AppConfig("Winfall", process_matches=("winfall",),
                            role="self")),
            settings_file=self.tmp / "s.json")
        controller = StackController(
            config,
            process_provider=lambda: [ProcessInfo("vscode_bridge.py", 1),
                                      ProcessInfo("market-lab.exe", 2),
                                      ProcessInfo("winfall.exe", 3)])
        actions = controller.plan_close(list(config.apps))
        by_name = {a.app.name: a.verb for a in actions}
        self.assertEqual(by_name["VS Code bridge"], "refuse")
        self.assertEqual(actions[-1].app.name, "Winfall")  # itself last


class TestTradingSafety(TradingTestCase):
    def test_order_actions_refused_by_assistant(self):
        assistant = self.assistant()
        for text in ["buy reliance", "sell my position", "place an order",
                     "square off everything", "close my trade",
                     "arm the executor", "go live"]:
            response = assistant.handle(text)
            self.assertIsNotNone(response, text)
            self.assertIn("never places", response.text, text)

    def test_order_detection(self):
        self.assertTrue(is_order_action("exit the trade now"))
        self.assertFalse(is_order_action("start everything"))
        self.assertFalse(is_order_action("close the day"))

    def test_gate_refuses_order_clicks_in_trading_profile(self):
        gate = SafetyGate(Mode.DRIVE, confirm=lambda p: True, profile="trading")
        decision = gate.check(parse_command("click 10 10"), "buy the stock")
        self.assertFalse(decision.allowed)
        # Same click outside the trading profile only needs confirmation.
        plain = SafetyGate(Mode.DRIVE, confirm=lambda p: True)
        self.assertTrue(plain.check(parse_command("click 10 10"),
                                    "buy the stock").allowed)

    def test_broker_window_drive_and_capture_refused_guide_allowed(self):
        gate = SafetyGate(Mode.DRIVE, confirm=lambda p: True, profile="trading",
                          foreground_title_fn=lambda: "Dhan - Trading")
        self.assertFalse(gate.check(parse_command("click 1 2"), "click it").allowed)
        self.assertFalse(gate.check(parse_command('type "10"'), "type qty").allowed)
        self.assertFalse(gate.capture_decision().allowed)
        guide = SafetyGate(Mode.GUIDE, profile="trading",
                           foreground_title_fn=lambda: "Angel One")
        self.assertTrue(guide.check(
            parse_command('point 1 2 "reconnect button"')).allowed)
        self.assertTrue(is_broker_window("Zerodha Kite"))
        self.assertFalse(is_broker_window("Notepad"))

    def test_reconnect_click_refused(self):
        response = self.assistant().handle("click reconnect on angel for me")
        self.assertIn("your own click", response.text)

    def test_agent_trading_command_skips_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = Agent(provider=None, executor=DryRunExecutor(),
                          gate=SafetyGate(Mode.DRY_RUN, profile="trading"),
                          log_dir=tmp, print_fn=lambda *a: None,
                          trading_assistant=self.assistant())
            result = agent.run("what's connected")
            self.assertTrue(result.instant)
            self.assertIn("Connection report", result.summary)
            result = agent.run("buy something")
            self.assertIn("never places", result.summary)


class TestJournal(TradingTestCase):
    def write_journal(self, entries):
        self.config.journal_path.write_text(
            "\n".join(json.dumps(e) for e in entries) + "\n")

    def test_summary_maths(self):
        summary = summarise_journal([
            {"status": "closed", "pnl": 100, "r": 1.0},
            {"status": "closed", "pnl": -50, "r": -0.5},
            {"status": "open", "pnl": 999, "r": 9.0},
        ])
        self.assertEqual((summary.closed, summary.wins, summary.losses),
                         (2, 1, 1))
        self.assertEqual(summary.net, 50.0)
        self.assertAlmostEqual(summary.avg_r, 0.25)
        self.assertAlmostEqual(summary.win_rate, 0.5)

    def test_paper_score_waits_for_60_then_abort_line(self):
        self.write_journal([{"status": "closed", "pnl": -10, "r": -0.2}] * 10)
        text = paper_score_text(self.config)
        self.assertIn("10 closed", text)
        self.assertIn("no verdict yet", text)
        self.write_journal([{"status": "closed", "pnl": -10, "r": -0.2}] * 60)
        self.assertIn("Abort line crossed", paper_score_text(self.config))
        self.write_journal([{"status": "closed", "pnl": 10, "r": 0.1}] * 60)
        self.assertIn("Above the abort line", paper_score_text(self.config))

    def test_close_the_day(self):
        self.write_journal([
            {"date": "2026-12-15", "status": "closed", "pnl": 70, "r": 1.4},
            {"date": "2026-12-14", "status": "closed", "pnl": -30, "r": -0.6},
        ])
        text = close_the_day_text(self.config, today="2026-12-15")
        self.assertIn("1 closed", text)
        self.assertIn("net 70", text)
        self.assertIn("does not square off anything", text)


class TestConfigAndCli(TradingTestCase):
    def test_load_example_style_config(self):
        path = self.tmp / "winfall.toml"
        path.write_text(
            '[trading]\nsettings_file = "settings.json"\ncurrency = "Rs "\n'
            '[[trading.apps]]\nname = "Market Lab"\naliases = ["lab"]\n'
            'start_command = "run-lab"\nprocess_matches = ["market-lab"]\n')
        config = load_config(path, env={})
        self.assertEqual(config.apps[0].name, "Market Lab")
        self.assertEqual(config.find_app("lab").name, "Market Lab")
        self.assertEqual(config.currency, "Rs ")

    def test_cli_trading_status_dry_run(self):
        path = self.tmp / "winfall.toml"
        path.write_text(
            f'[trading]\nsettings_file = "{self.tmp.as_posix()}/settings.json"\n'
            '[[trading.apps]]\nname = "Market Lab"\n'
            'start_command = "run-lab"\nprocess_matches = ["no-such-process-xyz"]\n')
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli_main(["trading", "status", "--config", str(path)])
        self.assertEqual(code, 0)
        self.assertIn("Connection report", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli_main(["trading", "start", "--all",
                             "--config", str(path)])
        self.assertEqual(code, 0)
        self.assertIn("dry-run", out.getvalue())

    def test_cli_run_trading_profile_instant(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            import os
            cwd = os.getcwd()
            os.chdir(tmp)  # keep runs/ log out of the repo
            try:
                with redirect_stdout(out):
                    code = cli_main(["run", "--profile", "trading",
                                     "--text", "what are my settings"])
            finally:
                os.chdir(cwd)
        self.assertEqual(code, 0)
        self.assertIn("risk per trade: 35", out.getvalue())


if __name__ == "__main__":
    unittest.main()
