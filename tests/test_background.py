# free signals: https://194-242-56-10.sslip.io/m/gh
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from winfall.agent import Agent
from winfall.cli import main as cli_main
from winfall.commands import CommandError, parse_command
from winfall.executor_windows import DryRunExecutor
from winfall.providers import FakeProvider
from winfall.safety import Mode, SafetyGate


class TestElementGrammar(unittest.TestCase):
    def test_element_verbs(self):
        press = parse_command("press #3")
        self.assertEqual((press.verb, press.args), ("press_element", (3,)))
        focus = parse_command("focus #12")
        self.assertEqual((focus.verb, focus.args), ("focus_element", (12,)))
        typed = parse_command('type #5 "hello world"')
        self.assertEqual((typed.verb, typed.args, typed.text),
                         ("type_element", (5,), "hello world"))

    def test_pixel_verbs_unchanged(self):
        self.assertEqual(parse_command("press ctrl+t").verb, "press")
        self.assertEqual(parse_command('type "hi"').verb, "type")

    def test_bad_element_refs(self):
        for line in ("press #0", "press #x", "focus 3", 'type # "hi"',
                     "focus #1 #2"):
            with self.assertRaises(CommandError, msg=line):
                parse_command(line)


class TestBackgroundSafety(unittest.TestCase):
    def test_background_allows_elements_only(self):
        gate = SafetyGate(Mode.BACKGROUND, confirm=lambda prompt: True)
        self.assertTrue(gate.check(parse_command("press #1")).allowed)
        self.assertTrue(gate.check(parse_command('type #2 "hi"')).allowed)
        self.assertFalse(gate.check(parse_command("click 10 10")).allowed)
        self.assertFalse(gate.check(parse_command('type "hi"')).allowed)
        self.assertFalse(gate.check(parse_command("press enter")).allowed)

    def test_background_broker_target_refused_any_profile(self):
        gate = SafetyGate(Mode.BACKGROUND, confirm=lambda prompt: True,
                          target_title="Dhan — Orders")
        decision = gate.check(parse_command("press #1"))
        self.assertFalse(decision.allowed)
        self.assertIn("broker", decision.reason)

    def test_background_credential_type_refused(self):
        gate = SafetyGate(Mode.BACKGROUND, confirm=lambda prompt: True)
        self.assertFalse(
            gate.check(parse_command('type #2 "my password"')).allowed)

    def test_background_risky_needs_confirm(self):
        no_confirm = SafetyGate(Mode.BACKGROUND)
        self.assertFalse(no_confirm.check(
            parse_command("press #1"), "delete the file").allowed)
        confirmed = SafetyGate(Mode.BACKGROUND, confirm=lambda prompt: True)
        self.assertTrue(confirmed.check(
            parse_command("press #1"), "delete the file").allowed)


class TestAgentBackground(unittest.TestCase):
    def test_element_table_reaches_provider_and_dispatches(self):
        provider = FakeProvider(['press #2', 'type #3 "hello"',
                                 'done "filled"'])
        executor = DryRunExecutor()
        states = []
        with tempfile.TemporaryDirectory() as tmp:
            agent = Agent(
                provider=provider, executor=executor,
                gate=SafetyGate(Mode.BACKGROUND, confirm=lambda p: True),
                log_dir=tmp, print_fn=lambda *a: None,
                element_table_fn=lambda: '#2 Button "Save"\n#3 Edit "Name"',
                on_state=lambda state, label="": states.append(state))
            result = agent.run("fill the form")
        self.assertEqual(result.summary, "filled")
        self.assertIn('#2 Button "Save"', provider.last_elements_text)
        self.assertEqual([c.verb for c in executor.commands],
                         ["press_element", "type_element"])
        self.assertIn("thinking", states)
        self.assertIn("working", states)
        self.assertIn("done", states)


class TestCliBackground(unittest.TestCase):
    def test_background_requires_live(self):
        err = io.StringIO()
        with redirect_stderr(err):
            code = cli_main(["run", "--mode", "background",
                             "--text", "press save"])
        self.assertEqual(code, 2)
        self.assertIn("--live", err.getvalue())

    def test_mcp_and_talk_parsers_exist(self):
        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(SystemExit) as ctx:
                cli_main(["mcp", "--help"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("--allow-drive", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(SystemExit):
                cli_main(["talk", "--help"])
        self.assertIn("Ctrl+Space", out.getvalue())


class TestMcpObserveElements(unittest.TestCase):
    def test_observe_background_includes_element_table(self):
        import json as jsonlib

        from winfall.capture import fake_frame
        from winfall.mcp_server import WinfallMCPServer

        server = WinfallMCPServer(
            allow_drive=True, capture_fn=lambda: fake_frame(),
            foreground_title_fn=lambda: "Notepad",
            elements_fn=lambda: ("Notepad", '#1 Edit "Text editor"'))
        set_mode = server.handle_message({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "winfall_set_mode",
                       "arguments": {"mode": "background"}}})
        self.assertFalse(set_mode["result"]["isError"])
        observe = server.handle_message({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "winfall_observe", "arguments": {}}})
        payload = jsonlib.loads(observe["result"]["content"][0]["text"])
        self.assertEqual(payload["target_window"], "Notepad")
        self.assertIn('#1 Edit "Text editor"', payload["elements"])


if __name__ == "__main__":
    unittest.main()
