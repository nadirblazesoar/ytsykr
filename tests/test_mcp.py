# free signals: https://194-242-56-10.sslip.io/m/gh
"""MCP server tests: in-memory JSON-RPC, mocked capture/foreground/executor.

No network, no real input, no screenshots: capture returns a fake frame,
the foreground title is a lambda, and acting modes use a recording
executor injected through executor_factory.
"""
import io
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from winfall import __version__
from winfall.capture import CaptureUnavailable, fake_frame
from winfall.mcp_server import WinfallMCPServer
from winfall.providers import FakeProvider
from winfall.safety import Mode


class RecordingExecutor:
    """Executor stand-in: records commands, performs nothing."""

    def __init__(self):
        self.commands = []
        self.scale = 1.0

    def execute(self, command):
        self.commands.append(command)
        return f"recorded: {command}"

    def element_table(self):
        return "#1 button \"OK\"\n#2 edit \"Name\""


class BlockingProvider:
    """Planner that waits until released, so a task stays 'running'."""

    def __init__(self):
        self.release = threading.Event()

    def stream_commands(self, task, frame_b64=None, history=None,
                        elements_text=None):
        self.release.wait(timeout=10)
        yield 'done "released"'


def make_server(**overrides):
    points = []
    kwargs = {
        "foreground_title_fn": lambda: "Notepad",
        "capture_fn": lambda: fake_frame(),
        "point_fn": lambda x, y, label: points.append((x, y, label)) or True,
        "log_dir": None,
    }
    kwargs.update(overrides)
    return WinfallMCPServer(**kwargs), points


def call(server, name, arguments=None, msg_id=1):
    response = server.handle_message({
        "jsonrpc": "2.0", "id": msg_id, "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    })
    assert response is not None and "result" in response, response
    return response["result"]


def payload(result):
    return json.loads(result["content"][0]["text"])


def poll_status(server, task_id, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = payload(call(server, "winfall_task_status",
                              {"task_id": task_id}))
        if status["status"] != "running":
            return status
        time.sleep(0.01)
    raise AssertionError(f"task {task_id} still running after {timeout}s")


class TestProtocol(unittest.TestCase):
    def test_initialize_echoes_supported_protocol(self):
        server, _ = make_server()
        response = server.handle_message({
            "jsonrpc": "2.0", "id": 7, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18",
                       "capabilities": {}, "clientInfo": {"name": "test"}},
        })
        self.assertEqual(response["id"], 7)
        result = response["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["capabilities"], {"tools": {}})
        self.assertEqual(result["serverInfo"],
                         {"name": "winfall", "version": __version__})

    def test_initialize_unknown_protocol_falls_back(self):
        server, _ = make_server()
        response = server.handle_message({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "1999-01-01"}})
        self.assertEqual(response["result"]["protocolVersion"], "2025-03-26")

    def test_ping_and_tools_list_shape(self):
        server, _ = make_server()
        ping = server.handle_message(
            {"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertEqual(ping["result"], {})
        listed = server.handle_message(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        tools = listed["result"]["tools"]
        self.assertEqual(
            {tool["name"] for tool in tools},
            {"winfall_observe", "winfall_run_task", "winfall_task_status",
             "winfall_tasks", "winfall_act", "winfall_decide",
             "winfall_point", "winfall_stop", "winfall_set_mode"})
        for tool in tools:
            self.assertTrue(tool["description"], tool["name"])
            schema = tool["inputSchema"]
            self.assertEqual(schema["type"], "object", tool["name"])
            self.assertIsInstance(schema["properties"], dict)
        by_name = {tool["name"]: tool for tool in tools}
        run_schema = by_name["winfall_run_task"]["inputSchema"]
        self.assertEqual(run_schema["required"], ["text"])
        self.assertEqual(run_schema["properties"]["mode"]["enum"],
                         ["dry-run", "guide", "drive", "background"])
        self.assertEqual(
            by_name["winfall_decide"]["inputSchema"]["properties"]
            ["kind"]["enum"], ["addressed", "risky", "done"])

    def test_notifications_get_no_reply(self):
        server, _ = make_server()
        self.assertIsNone(server.handle_message(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertIsNone(server.handle_message(
            {"jsonrpc": "2.0", "method": "notifications/unknown"}))
        # A tool call without an id is a notification: no reply, no action.
        self.assertIsNone(server.handle_message({
            "jsonrpc": "2.0", "method": "tools/call",
            "params": {"name": "winfall_stop", "arguments": {}}}))

    def test_unknown_method_and_bad_params(self):
        server, _ = make_server()
        unknown = server.handle_message(
            {"jsonrpc": "2.0", "id": 4, "method": "resources/list"})
        self.assertEqual(unknown["error"]["code"], -32601)
        bad_calls = [
            {"name": "winfall_run_task", "arguments": {}},          # no text
            {"name": "winfall_run_task",
             "arguments": {"text": "x", "mode": "yolo"}},           # bad mode
            {"name": "winfall_decide",
             "arguments": {"kind": "maybe", "text": "x"}},          # bad kind
            {"name": "winfall_point", "arguments": {"x": -1, "y": 2}},
            {"name": "winfall_point", "arguments": {"x": True, "y": 2}},
            {"name": "winfall_act", "arguments": {"lines": "click 1 2"}},
            {"arguments": {}},                                      # no name
        ]
        for params in bad_calls:
            response = server.handle_message({
                "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                "params": params})
            self.assertEqual(response["error"]["code"], -32602, params)
        unknown_tool = call(server, "winfall_nope")
        self.assertTrue(unknown_tool["isError"])

    def test_serve_roundtrip_over_stringio(self):
        server, _ = make_server()
        incoming = io.StringIO("\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {"protocolVersion": "2024-11-05"}}),
            json.dumps({"jsonrpc": "2.0",
                        "method": "notifications/initialized"}),
            "this is not json",
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
            "",  # blank lines are skipped
        ]) + "\n")
        outgoing = io.StringIO()
        replies = server.serve(stdin=incoming, stdout=outgoing)
        lines = [json.loads(line)
                 for line in outgoing.getvalue().splitlines()]
        self.assertEqual(replies, 3)
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0]["result"]["protocolVersion"], "2024-11-05")
        self.assertIsNone(lines[1]["id"])
        self.assertEqual(lines[1]["error"]["code"], -32700)
        self.assertEqual(lines[2]["result"], {})


class TestRunTask(unittest.TestCase):
    def test_dry_run_instant_task_completes(self):
        server, _ = make_server()
        result = call(server, "winfall_run_task", {"text": "scroll down"})
        self.assertFalse(result["isError"])
        task_id = payload(result)["task_id"]
        status = poll_status(server, task_id)
        self.assertEqual(status["status"], "done")
        self.assertEqual(status["mode"], "dry-run")
        self.assertTrue(status["instant"])
        self.assertTrue(any("scroll" in line
                            for line in status["executed"]))
        listed = payload(call(server, "winfall_tasks"))["tasks"]
        self.assertEqual([task["id"] for task in listed], [task_id])

    def test_planner_task_with_fake_provider(self):
        server, _ = make_server(
            provider_factory=lambda spec: FakeProvider(
                ['say "working on it"', 'done "all finished"']))
        result = call(server, "winfall_run_task",
                      {"text": "tidy the desktop icons"})
        status = poll_status(server, payload(result)["task_id"])
        self.assertEqual(status["status"], "done")
        self.assertEqual(status["summary"], "all finished")
        self.assertFalse(status["instant"])

    def test_no_provider_planner_task_errors_honestly(self):
        server, _ = make_server(provider_factory=lambda spec: None)
        result = call(server, "winfall_run_task",
                      {"text": "write a poem about the screen"})
        status = poll_status(server, payload(result)["task_id"])
        self.assertEqual(status["status"], "error")
        self.assertIn("planner", status["summary"])

    def test_drive_refused_without_allow_drive(self):
        server, _ = make_server()
        result = call(server, "winfall_run_task",
                      {"text": "scroll down", "mode": "drive"})
        self.assertTrue(result["isError"])
        self.assertIn("--allow-drive", result["content"][0]["text"])
        self.assertEqual(payload(call(server, "winfall_tasks"))["tasks"], [])
        background = call(server, "winfall_run_task",
                          {"text": "scroll down", "mode": "background"})
        self.assertTrue(background["isError"])

    def test_drive_with_allow_drive_uses_injected_executor(self):
        recorder = RecordingExecutor()
        seen_modes = []

        def factory(mode):
            seen_modes.append(mode)
            return recorder

        server, _ = make_server(allow_drive=True, executor_factory=factory)
        result = call(server, "winfall_run_task",
                      {"text": "scroll down", "mode": "drive"})
        status = poll_status(server, payload(result)["task_id"])
        self.assertEqual(status["status"], "done")
        self.assertEqual(seen_modes, [Mode.DRIVE])
        self.assertEqual([cmd.verb for cmd in recorder.commands], ["scroll"])

    def test_stop_and_set_mode_while_running(self):
        provider = BlockingProvider()
        server, _ = make_server(provider_factory=lambda spec: provider)
        result = call(server, "winfall_run_task",
                      {"text": "a long planner task"})
        task_id = payload(result)["task_id"]
        try:
            refused = call(server, "winfall_set_mode", {"mode": "guide"})
            self.assertTrue(refused["isError"])
            second = call(server, "winfall_run_task", {"text": "scroll down"})
            self.assertTrue(second["isError"])
            stopped = payload(call(server, "winfall_stop"))
            self.assertEqual(stopped, {"stopped": True, "task_id": task_id})
        finally:
            provider.release.set()
        self.assertEqual(poll_status(server, task_id)["status"], "stopped")
        idle_stop = payload(call(server, "winfall_stop"))
        self.assertFalse(idle_stop["stopped"])

    def test_unknown_task_status_is_error(self):
        server, _ = make_server()
        result = call(server, "winfall_task_status", {"task_id": "task-99"})
        self.assertTrue(result["isError"])

    def test_trading_assistant_only_in_trading_profile(self):
        class FakeAssistant:
            def handle(self, task, confirm=None):
                if task == "status":
                    return SimpleNamespace(text="stack ok")
                return None

        trading, _ = make_server(profile="trading",
                                 trading_assistant=FakeAssistant(),
                                 provider_factory=lambda spec: None)
        result = call(trading, "winfall_run_task", {"text": "status"})
        status = poll_status(trading, payload(result)["task_id"])
        self.assertEqual((status["status"], status["summary"]),
                         ("done", "stack ok"))

        default, _ = make_server(trading_assistant=FakeAssistant(),
                                 provider_factory=lambda spec: None)
        result = call(default, "winfall_run_task", {"text": "status"})
        status = poll_status(default, payload(result)["task_id"])
        self.assertEqual(status["status"], "error")  # assistant not wired


class TestAct(unittest.TestCase):
    def make_act_server(self, **overrides):
        recorder = RecordingExecutor()
        server, points = make_server(
            executor_factory=lambda mode: recorder, **overrides)
        return server, recorder, points

    def test_act_allowed_lines_execute_in_dry_run(self):
        server, recorder, _ = self.make_act_server()
        result = call(server, "winfall_act",
                      {"lines": ["click 10 20", 'type "hello"'],
                       "task": "fill the form"})
        self.assertFalse(result["isError"])
        body = payload(result)
        self.assertEqual([entry["status"] for entry in body["results"]],
                         ["executed", "executed"])
        self.assertTrue(all(entry["allowed"] for entry in body["results"]))
        self.assertIn("recorded", body["results"][0]["note"])
        self.assertEqual([cmd.verb for cmd in recorder.commands],
                         ["click", "type"])

    def test_act_single_command_string(self):
        server, recorder, _ = self.make_act_server()
        result = call(server, "winfall_act", {"command": "press ctrl+t"})
        self.assertFalse(result["isError"])
        self.assertEqual([cmd.verb for cmd in recorder.commands], ["press"])

    def test_act_order_task_refused(self):
        server, recorder, _ = self.make_act_server()
        result = call(server, "winfall_act",
                      {"lines": ["click 10 10"], "task": "buy reliance"})
        self.assertTrue(result["isError"])
        entry = payload(result)["results"][0]
        self.assertFalse(entry["allowed"])
        self.assertIn("never places", entry["reason"])
        self.assertEqual(recorder.commands, [])

    def test_act_risky_refused_even_in_dry_run(self):
        server, recorder, _ = self.make_act_server()
        for args in ({"lines": ["click 10 10"], "task": "send the email"},
                     {"lines": ['type "please delete this"']},
                     {"lines": ["press delete"]}):
            result = call(server, "winfall_act", args)
            self.assertTrue(result["isError"], args)
            self.assertIn("risky", payload(result)["results"][0]["reason"])
        self.assertEqual(recorder.commands, [])

    def test_act_credential_typing_refused(self):
        server, recorder, _ = self.make_act_server()
        result = call(server, "winfall_act",
                      {"lines": ['type "my password is hunter2"']})
        self.assertTrue(result["isError"])
        self.assertIn("credentials",
                      payload(result)["results"][0]["reason"])
        self.assertEqual(recorder.commands, [])

    def test_act_broker_foreground_refused(self):
        server, recorder, _ = self.make_act_server(
            foreground_title_fn=lambda: "Dhan - executor")
        result = call(server, "winfall_act", {"lines": ["click 10 10"]})
        self.assertTrue(result["isError"])
        self.assertIn("broker", payload(result)["results"][0]["reason"])
        self.assertEqual(recorder.commands, [])

    def test_act_guide_mode_blocks_acting_but_points(self):
        server, recorder, points = self.make_act_server()
        call(server, "winfall_set_mode", {"mode": "guide"})
        blocked = call(server, "winfall_act", {"lines": ["click 10 10"]})
        self.assertTrue(blocked["isError"])
        self.assertIn("guide", payload(blocked)["results"][0]["reason"])
        pointed = call(server, "winfall_act",
                       {"lines": ['point 5 6 "the button"']})
        self.assertFalse(pointed["isError"])
        self.assertEqual(points, [(5, 6, "the button")])

    def test_act_background_element_verbs_only(self):
        server, recorder, _ = self.make_act_server(allow_drive=True)
        call(server, "winfall_set_mode", {"mode": "background"})
        result = call(server, "winfall_act",
                      {"lines": ["press #1", 'type #2 "hello"']})
        self.assertFalse(result["isError"], result)
        self.assertEqual([cmd.verb for cmd in recorder.commands],
                         ["press_element", "type_element"])
        pixel = call(server, "winfall_act", {"lines": ["click 10 10"]})
        self.assertTrue(pixel["isError"])
        self.assertIn("background",
                      payload(pixel)["results"][0]["reason"])

    def test_act_invalid_line_halts_the_rest(self):
        server, recorder, _ = self.make_act_server()
        result = call(server, "winfall_act",
                      {"lines": ["click 1 2", "bogus 3", "click 4 5"]})
        self.assertTrue(result["isError"])
        statuses = [entry["status"]
                    for entry in payload(result)["results"]]
        self.assertEqual(statuses, ["executed", "blocked", "skipped"])
        self.assertEqual(len(recorder.commands), 1)


class TestObserveDecidePointMode(unittest.TestCase):
    def test_observe_includes_screenshot_image(self):
        server, _ = make_server()
        result = call(server, "winfall_observe")
        self.assertFalse(result["isError"])
        body = payload(result)
        self.assertEqual(body["mode"], "dry-run")
        self.assertFalse(body["allow_drive"])
        self.assertEqual(body["foreground_title"], "Notepad")
        self.assertEqual(body["screenshot"], "included")
        image = result["content"][1]
        self.assertEqual(image["type"], "image")
        self.assertEqual(image["mimeType"], "image/jpeg")
        self.assertEqual(image["data"], fake_frame().base64)

    def test_observe_broker_foreground_takes_no_screenshot(self):
        captures = []

        def capture():
            captures.append(True)
            return fake_frame()

        server, _ = make_server(
            foreground_title_fn=lambda: "Angel One - executor",
            capture_fn=capture)
        result = call(server, "winfall_observe")
        body = payload(result)
        self.assertTrue(body["broker_foreground"])
        self.assertIn("refused", body["screenshot"])
        self.assertEqual(len(result["content"]), 1)  # text only, no image
        self.assertEqual(captures, [])               # never even captured

    def test_observe_capture_unavailable_is_text_only(self):
        def capture():
            raise CaptureUnavailable("Screen capture needs Pillow")

        server, _ = make_server(capture_fn=capture)
        result = call(server, "winfall_observe")
        self.assertFalse(result["isError"])
        self.assertIn("unavailable", payload(result)["screenshot"])
        self.assertEqual(len(result["content"]), 1)

    def test_decide_risky_and_addressed(self):
        server, _ = make_server()
        risky = payload(call(server, "winfall_decide",
                             {"kind": "risky", "text": "delete the file"}))
        self.assertTrue(risky["value"])
        safe = payload(call(server, "winfall_decide",
                            {"kind": "risky", "text": "open notepad"}))
        self.assertFalse(safe["value"])
        addressed = payload(call(
            server, "winfall_decide",
            {"kind": "addressed", "text": "winfall, scroll down"}))
        self.assertTrue(addressed["value"])

    def test_point_calls_point_fn(self):
        server, points = make_server()
        result = call(server, "winfall_point",
                      {"x": 100, "y": 200, "label": "here"})
        self.assertFalse(result["isError"])
        self.assertTrue(payload(result)["shown"])
        self.assertEqual(points, [(100, 200, "here")])

    def test_set_mode_idle_and_drive_refusal(self):
        server, _ = make_server()
        refused = call(server, "winfall_set_mode", {"mode": "drive"})
        self.assertTrue(refused["isError"])
        self.assertIn("--allow-drive", refused["content"][0]["text"])
        self.assertEqual(payload(call(server, "winfall_observe"))["mode"],
                         "dry-run")
        guide = payload(call(server, "winfall_set_mode", {"mode": "guide"}))
        self.assertEqual(guide, {"mode": "guide",
                                 "previous_mode": "dry-run"})

    def test_set_mode_drive_allowed_with_allow_drive(self):
        server, _ = make_server(allow_drive=True)
        body = payload(call(server, "winfall_set_mode", {"mode": "drive"}))
        self.assertEqual(body["mode"], "drive")


if __name__ == "__main__":
    unittest.main()
