# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from winfall.agent import Agent
from winfall.capture import ChangeGate, fake_frame
from winfall.commands import CommandError, parse_command
from winfall.decider import LocalDecider
from winfall.executor_windows import DryRunExecutor, WindowsExecutor, IS_WINDOWS
from winfall.instant import InstantMatcher
from winfall.providers import FakeProvider, resolve_provider
from winfall.safety import Mode, SafetyGate


class TestCommands(unittest.TestCase):
    def test_valid_grammar(self):
        cases = {
            "click 100 200": ("click", (100, 200, "left")),
            "click 100 200 right": ("click", (100, 200, "right")),
            "double 10 20": ("double", (10, 20)),
            "move 1 2": ("move", (1, 2)),
            "drag 1 2 3 4": ("drag", (1, 2, 3, 4)),
            "scroll 500 400 0 -3": ("scroll", (500, 400, 0, -3)),
            "press ctrl+shift+t": ("press", ("ctrl+shift+t",)),
            "wait 500": ("wait", (500,)),
        }
        for line, (verb, args) in cases.items():
            cmd = parse_command(line)
            self.assertEqual((cmd.verb, cmd.args), (verb, args), line)

    def test_text_commands(self):
        self.assertEqual(parse_command('type "hello world"').text, "hello world")
        self.assertEqual(parse_command('open "Notepad"').text, "Notepad")
        point = parse_command('point 640 360 "the button"')
        self.assertEqual((point.args, point.text), ((640, 360), "the button"))
        self.assertEqual(parse_command('done "finished"').text, "finished")

    def test_invalid_rejected(self):
        for line in ["", "click 100", "click -5 10", "click a b", "fly 1 2",
                     'type hello world', "press", "wait 999999", "point 1 2",
                     'type "unclosed']:
            with self.assertRaises(CommandError, msg=line):
                parse_command(line)


class TestInstant(unittest.TestCase):
    def setUp(self):
        self.matcher = InstantMatcher()

    def test_scroll_and_again(self):
        cmd = self.matcher.match("scroll down")
        self.assertEqual(cmd.args, (-1, -1, 0, -3))
        again = self.matcher.match("again")
        self.assertEqual(again.args[3], -3)
        more = self.matcher.match("a little more")
        self.assertEqual(more.args[3], -1)
        self.assertEqual(self.matcher.match("scroll up 5").args[3], 5)

    def test_again_without_scroll_is_not_instant(self):
        self.assertIsNone(InstantMatcher().match("again"))

    def test_tabs_zoom_clicks(self):
        self.assertEqual(self.matcher.match("next tab").args, ("ctrl+tab",))
        self.assertEqual(self.matcher.match("previous tab").args,
                         ("ctrl+shift+tab",))
        self.assertEqual(self.matcher.match("zoom in").args, ("ctrl+plus",))
        self.assertEqual(self.matcher.match("right click").verb, "click_at_cursor")
        self.assertEqual(self.matcher.match("double click").verb,
                         "double_at_cursor")

    def test_press_type_open_preserve_case(self):
        self.assertEqual(self.matcher.match("press cmd+t").args, ("win+t",))
        self.assertEqual(self.matcher.match("type Hello Prabhash").text,
                         "Hello Prabhash")
        self.assertEqual(self.matcher.match("open Notepad").text, "Notepad")
        self.assertEqual(self.matcher.match("open the Downloads folder").text,
                         "Downloads")

    def test_non_instant_returns_none(self):
        self.assertIsNone(self.matcher.match(
            "find the cheapest flight to Delhi and compare options"))


class TestSafety(unittest.TestCase):
    def test_dry_run_simulates(self):
        gate = SafetyGate(Mode.DRY_RUN)
        decision = gate.check(parse_command("click 1 2"), "click it")
        self.assertTrue(decision.allowed)
        self.assertTrue(decision.simulated)

    def test_guide_never_acts(self):
        gate = SafetyGate(Mode.GUIDE)
        self.assertFalse(gate.check(parse_command("click 1 2")).allowed)
        self.assertFalse(gate.check(parse_command('type "hi"')).allowed)
        self.assertTrue(gate.check(parse_command('point 1 2 "here"')).allowed)
        self.assertTrue(gate.check(parse_command('say "look"')).allowed)

    def test_password_typing_refused_outright(self):
        for mode in Mode:
            gate = SafetyGate(mode, confirm=lambda prompt: True)
            decision = gate.check(parse_command('type "hunter2"'),
                                  "type my password")
            self.assertFalse(decision.allowed, mode)
            decision = gate.check(parse_command('type "the otp is 123456"'))
            self.assertFalse(decision.allowed, mode)

    def test_risky_needs_confirmation_in_drive(self):
        cmd = parse_command("click 10 10")
        no_confirm = SafetyGate(Mode.DRIVE)
        self.assertFalse(no_confirm.check(cmd, "delete the file").allowed)
        denied = SafetyGate(Mode.DRIVE, confirm=lambda prompt: False)
        self.assertFalse(denied.check(cmd, "send the email").allowed)
        allowed = SafetyGate(Mode.DRIVE, confirm=lambda prompt: True)
        self.assertTrue(allowed.check(cmd, "pay the bill").allowed)

    def test_safe_action_needs_no_confirmation(self):
        gate = SafetyGate(Mode.DRIVE)
        self.assertTrue(gate.check(parse_command("click 1 2"),
                                   "open the settings page").allowed)


class TestProviders(unittest.TestCase):
    def test_vendor_resolution(self):
        config = resolve_provider("ollama:llama3.2-vision", env={})
        self.assertEqual(config.vendor, "ollama")
        self.assertTrue(config.has_key)  # local: no key needed
        config = resolve_provider("openrouter:anthropic/claude-haiku-4.5",
                                  env={"OPENROUTER_API_KEY": "secret-value"})
        self.assertEqual(config.model, "anthropic/claude-haiku-4.5")
        self.assertTrue(config.has_key)
        self.assertNotIn("secret-value", repr(config))

    def test_missing_key_and_unknown_vendor(self):
        config = resolve_provider("openai", env={})
        self.assertFalse(config.has_key)
        with self.assertRaises(ValueError):
            resolve_provider("nope:model", env={})
        with self.assertRaises(ValueError):
            resolve_provider("custom:model", env={})


class TestCaptureGate(unittest.TestCase):
    def test_unchanged_frame_not_resent(self):
        gate = ChangeGate()
        frame = fake_frame(marker=b"a")
        self.assertTrue(gate.should_send(frame))
        self.assertFalse(gate.should_send(frame))
        self.assertTrue(gate.should_send(fake_frame(marker=b"b")))


class TestDecider(unittest.TestCase):
    def test_typed_questions(self):
        decider = LocalDecider()
        self.assertTrue(decider.is_addressed_to_agent("winfall, scroll down").value)
        self.assertFalse(decider.is_addressed_to_agent("scroll down").value)
        self.assertTrue(decider.is_risky("delete everything").value)
        self.assertFalse(decider.is_risky("open notepad").value)
        self.assertTrue(decider.is_done("save", "File saved").value)
        self.assertFalse(decider.is_done("save", "Error: disk full").value)


class TestAgent(unittest.TestCase):
    def test_dry_run_end_to_end(self):
        executor = DryRunExecutor()
        with tempfile.TemporaryDirectory() as tmp:
            agent = Agent(provider=FakeProvider(), executor=executor,
                          gate=SafetyGate(Mode.DRY_RUN),
                          capture_fn=lambda: fake_frame(),
                          log_dir=tmp, print_fn=lambda *a: None)
            result = agent.run("do the demo thing")
            self.assertEqual(result.summary, "demo finished")
            verbs = [c.verb for c in executor.commands]
            self.assertEqual(verbs, ["click", "type"])  # say/point/done don't execute
            self.assertTrue(result.log_path.exists())
            self.assertIn('"command"', result.log_path.read_text())

    def test_instant_path_skips_provider(self):
        provider = FakeProvider()
        executor = DryRunExecutor()
        with tempfile.TemporaryDirectory() as tmp:
            agent = Agent(provider=provider, executor=executor,
                          gate=SafetyGate(Mode.DRY_RUN), log_dir=tmp,
                          print_fn=lambda *a: None)
            result = agent.run("scroll down")
            self.assertTrue(result.instant)
            self.assertEqual(provider.calls, 0)
            self.assertEqual(executor.commands[0].verb, "scroll")

    def test_guide_blocks_planner_clicks(self):
        executor = DryRunExecutor()
        with tempfile.TemporaryDirectory() as tmp:
            agent = Agent(provider=FakeProvider(), executor=executor,
                          gate=SafetyGate(Mode.GUIDE),
                          capture_fn=lambda: fake_frame(), log_dir=tmp,
                          print_fn=lambda *a: None)
            result = agent.run("show me around")
            self.assertEqual(executor.commands, [])
            self.assertEqual(len(result.blocked), 2)  # click + type

    def test_no_provider_explains(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = Agent(provider=None, log_dir=tmp, print_fn=lambda *a: None)
            with self.assertRaises(RuntimeError):
                agent.run("research flights to Delhi")


class TestExecutorImportSafety(unittest.TestCase):
    def test_windows_executor_guard(self):
        if IS_WINDOWS:
            self.skipTest("running on Windows")
        with self.assertRaises(RuntimeError):
            WindowsExecutor()


if __name__ == "__main__":
    unittest.main()
