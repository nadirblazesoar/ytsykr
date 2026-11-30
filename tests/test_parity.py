# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""v0.4 parity tests: settings/app, live, private capture, MCP HTTP,
brain server, takeover, cursor, annotations, providers/decider,
partial transcripts, multi-monitor. All mocked/headless."""
import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from winfall.agent import Agent
from winfall.app import AppController
from winfall.brain_server import BrainServer, parse_bind
from winfall.capture import (Monitor, Rect, capture_window, fake_frame,
                             list_monitors, monitor_at,
                             screen_to_screenshot, screenshot_to_screen,
                             virtual_screen_rect)
from winfall.commands import CommandError, parse_command
from winfall.decider import ModelDecider, make_decider
from winfall.executor_windows import DryRunExecutor, cursor_path
from winfall.live import FrameRateGate, LiveSession, connect_live
from winfall.mcp_server import WinfallMCPServer, serve_http
from winfall.overlay import (AnnotationState, Orb, annotation_from_command,
                             show_annotation, show_text_reply)
from winfall.providers import (AnthropicProvider, FakeProvider,
                               make_provider, resolve_provider)
from winfall.safety import Mode, SafetyGate
from winfall.settings import (Settings, SettingsError, load_settings,
                              save_settings)
from winfall.takeover import TakeoverDetected, TakeoverMonitor
from winfall.voice import FakeRecognizer, PartialTranscriptSession
from winfall.wsproto import FrameReader, accept_key, encode_frame


class SettingsTests(unittest.TestCase):
    def test_defaults_background_drive_off(self):
        s = Settings()
        self.assertEqual(s.mode, "background")
        self.assertFalse(s.drive_enabled)
        self.assertEqual(s.effective_mode(), Mode.BACKGROUND)

    def test_drive_needs_separate_toggle(self):
        s = Settings(mode="drive", drive_enabled=False)
        self.assertEqual(s.effective_mode(), Mode.DRY_RUN)
        s.drive_enabled = True
        self.assertEqual(s.effective_mode(), Mode.DRIVE)

    def test_roundtrip_and_trading_section_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "winfall.toml"
            path.write_text('[trading]\ncurrency = "x"\n')
            save_settings(Settings(planner="anthropic:claude-x",
                                   cursor_speed="fast",
                                   text_replies=True), path)
            loaded = load_settings(path)
            self.assertEqual(loaded.planner, "anthropic:claude-x")
            self.assertEqual(loaded.cursor_speed, "fast")
            self.assertTrue(loaded.text_replies)
            self.assertIn("[trading]", path.read_text())

    def test_validation(self):
        for bad in ({"mode": "fly"}, {"cursor_speed": "warp"},
                    {"overlay_color": "red"}, {"nope": 1}):
            with self.assertRaises(SettingsError):
                Settings.from_dict(bad)

    def test_confirm_toggle_never_disables_hard_refusals(self):
        gate = SafetyGate(Mode.DRIVE, confirm=lambda p: True,
                          profile="trading", confirm_risky=False)
        cred = parse_command('type "my password is hunter2"')
        self.assertFalse(gate.check(cred, "type password").allowed)
        order = parse_command("click 10 10")
        self.assertFalse(gate.check(order, "buy reliance").allowed)
        risky = parse_command("click 10 10")
        self.assertTrue(gate.check(risky, "send the email").allowed)


class AppControllerTests(unittest.TestCase):
    def test_orb_toggle_and_esc_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = AppController(settings=Settings(),
                              settings_path=Path(tmp) / "s.toml",
                              orb=Orb(enabled=False))
            c.start_session()
            c.toggle_talk()
            self.assertEqual(c.state, "listening")
            c.toggle_talk()
            self.assertEqual(c.state, "paused")
            self.assertFalse(c.escape_pressed(100.0))
            self.assertTrue(c.escape_pressed(100.5))
            self.assertFalse(c.session_running)

    def test_update_settings_persists_and_validates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.toml"
            c = AppController(settings=Settings(), settings_path=path,
                              orb=Orb(enabled=False))
            c.update_settings(mode="drive")
            self.assertEqual(c.effective_mode(), Mode.DRY_RUN)
            c.update_settings(drive_enabled=True)
            self.assertEqual(c.effective_mode(), Mode.DRIVE)
            self.assertEqual(load_settings(path).mode, "drive")
            with self.assertRaises(SettingsError):
                c.update_settings(cursor_speed="warp")

    def test_reply_channel(self):
        c = AppController(settings=Settings(text_replies=True),
                          orb=Orb(enabled=False))
        self.assertEqual(c.reply("hello"), "text")
        self.assertEqual(c.annotations.text_reply, "hello")
        c2 = AppController(settings=Settings(), orb=Orb(enabled=False))
        spoken = []
        self.assertEqual(c2.reply("hi", speak_fn=spoken.append), "voice")
        self.assertEqual(spoken, ["hi"])


class AnnotationTests(unittest.TestCase):
    def test_grammar(self):
        self.assertEqual(parse_command("circle 10 20 30").args, (10, 20, 30))
        self.assertEqual(parse_command("arrow 1 2 3 4").verb, "arrow")
        self.assertEqual(parse_command("box 1 2 3 4").verb, "box")
        note = parse_command('note 5 6 "look here"')
        self.assertEqual((note.args, note.text), ((5, 6), "look here"))
        with self.assertRaises(CommandError):
            parse_command("circle 1 2 0")

    def test_guide_and_background_allow_annotations(self):
        for mode in (Mode.GUIDE, Mode.BACKGROUND, Mode.DRY_RUN):
            gate = SafetyGate(mode)
            self.assertTrue(gate.check(parse_command("circle 1 2 3")).allowed)

    def test_overlay_state_headless(self):
        state = AnnotationState()
        shown = show_annotation(
            annotation_from_command(parse_command('note 1 2 "x"')),
            state=state)
        # Headless CI returns False; a real Windows desktop paints (True).
        # Either way the state must be recorded.
        self.assertIn(shown, (True, False))
        self.assertEqual(len(state.annotations), 1)
        self.assertIn(show_text_reply("hi", state=state), (True, False))
        self.assertEqual(state.text_reply, "hi")

    def test_agent_dispatches_annotations_and_text_reply(self):
        seen, replies = [], []
        agent = Agent(provider=FakeProvider(
            ['circle 10 10 5', 'say "done looking"', 'done "ok"']),
            executor=DryRunExecutor(), gate=SafetyGate(Mode.GUIDE),
            capture_fn=lambda: fake_frame(), log_dir=None,
            print_fn=lambda *a: None, annotation_fn=seen.append,
            text_reply_fn=replies.append)
        result = agent.run("circle it")
        self.assertEqual([c.verb for c in seen], ["circle"])
        self.assertEqual(replies, ["done looking"])
        self.assertEqual(result.summary, "ok")


class ProviderDeciderTests(unittest.TestCase):
    def test_vendor_model_parsing(self):
        cases = {"anthropic:claude-x": ("https://api.anthropic.com", "claude-x"),
                 "lmstudio": ("http://localhost:1234/v1", "local-model"),
                 "vllm:my-model": ("http://localhost:8000/v1", "my-model"),
                 "openai:gpt-5": ("https://api.openai.com/v1", "gpt-5"),
                 "gemini:gemini-x": (None, "gemini-x"),
                 "openrouter:a/b": (None, "a/b"),
                 "ollama:llama3.2-vision": ("http://localhost:11434/v1",
                                            "llama3.2-vision")}
        for spec, (base, model) in cases.items():
            config = resolve_provider(spec, env={})
            self.assertEqual(config.model, model, spec)
            if base:
                self.assertEqual(config.base_url, base, spec)
        self.assertIsInstance(make_provider("anthropic:x", env={}),
                              AnthropicProvider)

    def test_anthropic_request_shape_and_stream(self):
        captured = {}

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(request, timeout=None):
            captured["url"] = request.full_url
            captured["headers"] = dict(request.header_items())
            captured["payload"] = json.loads(request.data)
            lines = [
                'data: {"type":"content_block_delta","delta":'
                '{"type":"text_delta","text":"click 1 2\\n"}}\n',
                'data: {"type":"content_block_delta","delta":'
                '{"type":"text_delta","text":"done \\"ok\\""}}\n',
            ]
            return Response("".join(lines).encode())

        config = resolve_provider("anthropic:claude-x",
                                  env={"ANTHROPIC_API_KEY": "test-key"})
        provider = AnthropicProvider(config, opener=opener)
        lines = list(provider.stream_commands("task", frame_b64="aGVsbG8="))
        self.assertEqual(lines, ["click 1 2", 'done "ok"'])
        self.assertTrue(captured["url"].endswith("/v1/messages"))
        headers = {k.lower(): v for k, v in captured["headers"].items()}
        self.assertEqual(headers["x-api-key"], "test-key")
        self.assertIn("anthropic-version", headers)
        content = captured["payload"]["messages"][0]["content"]
        self.assertEqual(content[1]["type"], "image")
        self.assertEqual(content[1]["source"]["media_type"], "image/jpeg")

    def test_decider_routing(self):
        self.assertTrue(make_decider("off").answer("risky", "x").value)
        self.assertFalse(make_decider("off").answer("done", "x").value)
        fake = FakeProvider()
        fake.decider_reply = "yes"
        decider = ModelDecider("openai:gpt-x", provider=fake)
        self.assertTrue(decider.answer("done", "task", "saved").value)
        fake.decider_reply = "no"
        self.assertFalse(decider.answer("done", "task", "saved").value)
        # Local hard rule wins over a model "no" on credentials.
        self.assertTrue(decider.answer(
            "risky", "type the password").value)

        class Boom:
            def complete_text(self, *a, **k):
                raise RuntimeError("down")
        fallback = ModelDecider("openai:gpt-x", provider=Boom())
        answer = fallback.answer("done", "task", "it is saved")
        self.assertTrue(answer.value)
        self.assertIn("local", answer.reason)


class CaptureDisplayTests(unittest.TestCase):
    def test_private_capture_crop_math(self):
        monitors = [Monitor(Rect(0, 0, 1920, 1080), 1.0, True)]
        grabbed = {}

        class FakeImage:
            width, height = 800, 600

            def resize(self, size):
                img = FakeImage()
                img.width, img.height = size
                return img

            def convert(self, _mode):
                return self

            def save(self, buffer, format=None, quality=None):
                buffer.write(b"\xff\xd8jpeg")

        def grab(rect):
            grabbed["rect"] = rect
            return FakeImage()

        frame = capture_window(
            "Notepad", rect_fn=lambda t: ("Notepad", Rect(100, 50, 900, 650)),
            grab_fn=grab, monitors=monitors)
        self.assertEqual(grabbed["rect"], Rect(100, 50, 900, 650))
        self.assertEqual((frame.screen_width, frame.screen_height), (800, 600))

    def test_multi_monitor_and_dpi_mapping(self):
        monitors = list_monitors(metrics_fn=lambda: [
            Monitor(Rect(-1920, 0, 0, 1080), 1.5),
            Monitor(Rect(0, 0, 2560, 1440), 1.25, True)])
        self.assertEqual(virtual_screen_rect(monitors),
                         Rect(-1920, 0, 2560, 1440))
        self.assertEqual(monitor_at(monitors, -10, 10).scale, 1.5)
        frame = fake_frame(1280, 720)
        frame = type(frame)(frame.jpeg, 1280, 720, 2560, 1440)
        self.assertEqual(screenshot_to_screen(640, 360, frame),
                         (1280.0, 720.0))
        self.assertEqual(screen_to_screenshot(1280, 720, frame),
                         (640.0, 360.0))


class TakeoverCursorTests(unittest.TestCase):
    def test_takeover_mouse_and_key(self):
        pos = [(100, 100)]
        monitor = TakeoverMonitor(cursor_fn=lambda: pos[0],
                                  key_down_fn=lambda: False,
                                  threshold_px=40)
        monitor.expect_cursor(100, 100)
        self.assertIsNone(monitor.check())
        pos[0] = (300, 100)
        self.assertIn("takeover", monitor.check())
        with self.assertRaises(TakeoverDetected):
            monitor.check_or_raise()
        keys = TakeoverMonitor(cursor_fn=None, key_down_fn=lambda: True)
        self.assertIn("key", keys.check())

    def test_cursor_path_speeds(self):
        slow = cursor_path((0, 0), (1600, 0), 700)
        fast = cursor_path((0, 0), (1600, 0), 3600)
        self.assertGreater(len(slow), len(fast))
        self.assertEqual(cursor_path((0, 0), (1600, 0), None), [])
        self.assertEqual(cursor_path((5, 5), (5, 5), 1600), [])
        xs = [p[0] for p in fast]
        self.assertEqual(xs, sorted(xs))  # monotonic ease


class PartialTranscriptTests(unittest.TestCase):
    def test_partial_early_plan_and_revision(self):
        sent, finals = [], []
        session = PartialTranscriptSession(on_partial=sent.append,
                                           on_final=finals.append,
                                           min_growth=5)
        FakeRecognizer(
            ["open note", "open notepad and", "open notepad and type hi"],
            "open notepad and type hello").run(session)
        self.assertTrue(sent)
        self.assertEqual(finals, ["open notepad and type hello"])
        self.assertTrue(session.revised)


class FakeTransport:
    def __init__(self, events=()):
        self.events = list(events)
        self.sent = []

    def send(self, message):
        self.sent.append(message)

    def recv(self):
        return self.events.pop(0) if self.events else None

    def close(self):
        self.events.clear()


class LiveTests(unittest.TestCase):
    def test_tool_call_through_gate(self):
        transport = FakeTransport([
            {"type": "transcript", "text": "click it", "final": True},
            {"type": "tool_call", "name": "winfall_act",
             "arguments": {"lines": ["click 10 20", 'say "clicked"',
                                     'done "ok"'],
                           "task": "click it"}},
            {"type": "audio_reply", "text": "all done"},
        ])
        executor = DryRunExecutor()
        session = LiveSession(transport, gate=SafetyGate(Mode.DRY_RUN),
                              executor=executor, print_fn=lambda *a: None)
        result = session.run()
        self.assertEqual([c.verb for c in executor.commands], ["click"])
        self.assertIn("clicked", result.spoken)
        self.assertIn("all done", result.spoken)

    def test_barge_in_cancels_pending(self):
        transport = FakeTransport()
        executor = DryRunExecutor()
        session = LiveSession(transport, gate=SafetyGate(Mode.DRY_RUN),
                              executor=executor, print_fn=lambda *a: None)
        session.queue_tool_call(["click 1 2", "click 3 4"], "task")
        cancelled = session.barge_in()
        self.assertEqual(cancelled, 2)
        session.drain_pending()
        self.assertEqual(executor.commands, [])
        self.assertEqual(session.result.cancelled, 2)
        self.assertIn({"type": "response_cancel"}, transport.sent)

    def test_frame_rate_and_change_gate(self):
        now = [0.0]
        gate = FrameRateGate(clock=lambda: now[0])
        frame1 = fake_frame(marker=b"a")
        frame2 = fake_frame(marker=b"b")
        self.assertTrue(gate.should_send(frame1, speaking=True))
        now[0] = 0.5
        self.assertFalse(gate.should_send(frame2, speaking=True))
        now[0] = 1.1
        self.assertTrue(gate.should_send(frame2, speaking=True))
        now[0] = 3.0  # idle interval is 4s since last send at 1.1
        self.assertFalse(gate.should_send(fake_frame(marker=b"c"),
                                           speaking=False))
        now[0] = 5.2
        self.assertTrue(gate.should_send(fake_frame(marker=b"c"),
                                          speaking=False))

    def test_live_broker_capture_refused_and_key_required(self):
        transport = FakeTransport()
        gate = SafetyGate(Mode.DRY_RUN, profile="trading",
                          foreground_title_fn=lambda: "Dhan - orders")
        session = LiveSession(transport, gate=gate,
                              capture_fn=lambda: fake_frame(),
                              print_fn=lambda *a: None)
        self.assertFalse(session.send_screen_frame())
        with self.assertRaises(Exception):
            connect_live("openai-realtime", env={})


class McpHttpTests(unittest.TestCase):
    def _serve(self):
        server = WinfallMCPServer(
            capture_fn=lambda: fake_frame(),
            foreground_title_fn=lambda: "Notepad")
        httpd = serve_http(server, bind="127.0.0.1:0", token="sekret")
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        return httpd, httpd.server_address[1]

    def _post(self, port, payload, token=None):
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {token}"}
                        if token else {})},
            method="POST")
        try:
            with urllib.request.urlopen(request, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_http_auth_and_tools_call(self):
        httpd, port = self._serve()
        try:
            status, _ = self._post(port, {"jsonrpc": "2.0", "id": 1,
                                          "method": "tools/list"})
            self.assertEqual(status, 401)
            status, body = self._post(
                port, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                       "params": {"name": "winfall_decide",
                                  "arguments": {"kind": "risky",
                                                "text": "delete it"}}},
                token="sekret")
            self.assertEqual(status, 200)
            text = body["result"]["content"][0]["text"]
            self.assertTrue(json.loads(text)["value"])
        finally:
            httpd.shutdown()

    def test_http_token_and_bind_rules(self):
        server = WinfallMCPServer()
        with self.assertRaises(ValueError):
            serve_http(server, env={})
        with self.assertRaises(ValueError):
            serve_http(server, bind="0.0.0.0:8770", token="x")
        with self.assertRaises(ValueError):
            serve_http(server, bind="127.0.0.1:8766", token="x")
        with self.assertRaises(ValueError):
            parse_bind("127.0.0.1:8877")


class BrainServerTests(unittest.TestCase):
    def test_auth_and_task_flow_fake_transport(self):
        mcp = WinfallMCPServer(capture_fn=lambda: fake_frame(),
                               foreground_title_fn=lambda: "Notepad")
        brain = BrainServer(token="tok", mcp_server=mcp)
        reply, authed = brain.handle({"type": "submit", "text": "scroll down"},
                                     authed=False)
        self.assertFalse(authed)
        reply, authed = brain.handle({"type": "auth", "token": "wrong"},
                                     authed=False)
        self.assertFalse(reply["ok"])
        reply, authed = brain.handle({"type": "auth", "token": "tok"},
                                     authed=False)
        self.assertTrue(authed)
        reply, _ = brain.handle({"type": "submit", "text": "scroll down"},
                                authed=True)
        self.assertTrue(reply["ok"], reply)
        task_id = reply["result"]["task_id"]
        reply, _ = brain.handle({"type": "status", "task_id": task_id},
                                authed=True)
        self.assertIn(reply["result"]["status"],
                      ("running", "done", "stopped", "error"))
        reply, _ = brain.handle({"type": "observe"}, authed=True)
        self.assertTrue(reply["ok"])
        reply, _ = brain.handle({"type": "stop"}, authed=True)
        self.assertTrue(reply["ok"])

    def test_brain_token_required(self):
        with self.assertRaises(ValueError):
            BrainServer(env={})


class WsProtoTests(unittest.TestCase):
    def test_frame_roundtrip_masked_and_fragmented(self):
        reader = FrameReader()
        data = encode_frame(b"hello", mask=True)
        self.assertEqual(reader.feed(data[:3]), [])
        self.assertEqual(reader.feed(data[3:]), [(1, b"hello")])
        big = encode_frame(b"x" * 300)
        self.assertEqual(FrameReader().feed(big), [(1, b"x" * 300)])
        self.assertTrue(accept_key("dGhlIHNhbXBsZSBub25jZQ==")
                        .startswith("s3pPLMBiTxaQ9kYGzzhZRbK+xOo="))


if __name__ == "__main__":
    unittest.main()
