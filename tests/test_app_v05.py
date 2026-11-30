# free signals: https://194-242-56-10.sslip.io/m/gh
"""v0.5 end-product tests: app controller routing, settings persistence,
key resolution (env > app .env > env file), first-run detection,
single-instance lock, planner HTTP errors. All headless; fake keys only."""
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from winfall import keystore
from winfall.app import AppController, ConfirmBridge
from winfall.capture import fake_frame
from winfall.executor_windows import DryRunExecutor, WindowsExecutor
from winfall.instance import SingleInstanceLock
from winfall.instant import InstantMatcher
from winfall.overlay import Orb
from winfall.providers import (FakeProvider, OpenAICompatProvider,
                               ProviderError, resolve_provider)
from winfall.safety import Mode
from winfall.settings import (Settings, default_settings_path,
                              load_settings, save_settings)

FAKE_KEY = "fake-key-for-tests-only"


def make_controller(tmp, settings=None, **kwargs):
    spoken, logs = [], []
    executors = []

    def executor_factory(mode, _settings):
        executor = DryRunExecutor()
        executor.mode_seen = mode
        executors.append(executor)
        return executor

    kwargs.setdefault("speak_fn", spoken.append)
    kwargs.setdefault("log_fn", logs.append)
    kwargs.setdefault("executor_factory", executor_factory)
    kwargs.setdefault("capture_fn", lambda: fake_frame())
    controller = AppController(
        settings=settings or Settings(mode="dry-run"),
        settings_path=Path(tmp) / "settings.toml",
        orb=Orb(enabled=False), env={}, log_dir=None,
        synchronous=True, **kwargs)
    return controller, spoken, logs, executors


class SettingsV05Tests(unittest.TestCase):
    def test_defaults_nvidia_provider_and_model(self):
        settings = Settings()
        self.assertEqual(settings.provider, "nvidia")
        self.assertEqual(settings.model,
                         "nvidia/nemotron-3.5-super-vl-120b-a12b")
        self.assertEqual(
            settings.planner_spec(),
            "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b")
        self.assertEqual(settings.max_steps, 25)
        self.assertFalse(settings.drive_enabled)

    def test_roundtrip_windows_env_file_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.toml"
            save_settings(Settings(
                env_file=r"C:\Users\someone\keys\.env",
                provider="openrouter", model="openai/gpt-4o-mini"), path)
            text = path.read_text()
            self.assertNotIn("\\U", text)  # backslash-escape bug guard
            loaded = load_settings(path)
            self.assertEqual(loaded.env_file, "C:/Users/someone/keys/.env")
            self.assertEqual(loaded.provider, "openrouter")

    def test_unknown_keys_and_sections_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.toml"
            path.write_text(
                '[app]\nmode = "guide"\nfuture_option = "keep me"\n\n'
                '[trading]\ncurrency = "x"\n\n'
                '[[trading.apps]]\nname = "Lab"\n')
            loaded = load_settings(path)
            self.assertEqual(loaded.mode, "guide")
            save_settings(loaded, path)
            text = path.read_text()
            self.assertIn('future_option = "keep me"', text)
            self.assertIn("[trading]", text)
            self.assertIn("[[trading.apps]]", text)
            self.assertEqual(load_settings(path).mode, "guide")

    def test_default_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                self.assertEqual(
                    default_settings_path({"WINFALL_SETTINGS": "/x/s.toml"}),
                    Path("/x/s.toml"))
                self.assertEqual(
                    default_settings_path({"APPDATA": r"C:\Users\u\AppData\Roaming"}),
                    Path(r"C:\Users\u\AppData\Roaming") / "Winfall"
                    / "settings.toml")
                self.assertEqual(
                    default_settings_path({"XDG_CONFIG_HOME": "/cfg"}),
                    Path("/cfg/winfall/settings.toml"))
            finally:
                os.chdir(cwd)


class KeystoreTests(unittest.TestCase):
    def test_parse_env_text(self):
        values = keystore.parse_env_text(
            '# comment\nexport NVIDIA_API_KEY="abc"\nOTHER=xyz\nbad line\n')
        self.assertEqual(values, {"NVIDIA_API_KEY": "abc", "OTHER": "xyz"})

    def test_resolution_order_env_then_app_then_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.toml"
            env_file = Path(tmp) / "elsewhere.env"
            env_file.write_text(f"NVIDIA_API_KEY={FAKE_KEY}-file\n")
            settings = Settings(env_file=str(env_file))
            value, source = keystore.resolve_key(settings, settings_path, {})
            self.assertEqual((value, source),
                             (f"{FAKE_KEY}-file", keystore.SOURCE_ENV_FILE))
            keystore.save_app_key("NVIDIA_API_KEY", f"{FAKE_KEY}-app",
                                  settings_path, {})
            value, source = keystore.resolve_key(settings, settings_path, {})
            self.assertEqual((value, source),
                             (f"{FAKE_KEY}-app", keystore.SOURCE_APP_ENV))
            value, source = keystore.resolve_key(
                settings, settings_path, {"NVIDIA_API_KEY": f"{FAKE_KEY}-env"})
            self.assertEqual((value, source),
                             (f"{FAKE_KEY}-env", keystore.SOURCE_ENVIRONMENT))

    def test_save_app_key_preserves_others_and_status_hides_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.toml"
            keystore.save_app_key("OTHER_KEY", "keep", settings_path, {})
            keystore.save_app_key("NVIDIA_API_KEY", FAKE_KEY,
                                  settings_path, {})
            values = keystore.parse_env_file(
                keystore.app_env_path(settings_path, {}))
            self.assertEqual(values["OTHER_KEY"], "keep")
            status = keystore.key_status(Settings(), settings_path, {})
            self.assertTrue(status.has_key)
            self.assertEqual(status.source, keystore.SOURCE_APP_ENV)
            self.assertNotIn(FAKE_KEY, status.describe())

    def test_first_run_detection_and_local_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.toml"
            self.assertTrue(keystore.needs_first_run(
                Settings(), settings_path, {}))
            self.assertFalse(keystore.needs_first_run(
                Settings(provider="ollama", model="llama3.2-vision"),
                settings_path, {}))


class ControllerRoutingTests(unittest.TestCase):
    def test_no_key_planner_prompts_settings_instant_still_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompted = []
            controller, spoken, _logs, executors = make_controller(
                tmp, on_settings_needed=prompted.append)
            result = controller.handle_text(
                "open browser and search github")
            self.assertEqual(result["status"], "no-key")
            self.assertTrue(result["needs_settings"])
            self.assertEqual(prompted, ["no-key"])
            self.assertTrue(any("API key" in line for line in spoken))
            # Instant commands need no key and still act (dry-run here).
            result = controller.handle_text("scroll down")
            self.assertEqual(result["status"], "done")
            self.assertTrue(result["instant"])
            self.assertEqual(executors[-1].commands[0].verb, "scroll")

    def test_planner_task_with_key_from_env_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "keys.env"
            env_file.write_text(f"NVIDIA_API_KEY={FAKE_KEY}\n")
            seen = {}

            def provider_factory(spec, env):
                seen["spec"] = spec
                seen["has_key"] = bool(env.get("NVIDIA_API_KEY"))
                return FakeProvider(['say "Opening the browser."',
                                     'open "chrome"', 'done "browser open"'])

            controller, spoken, logs, executors = make_controller(
                tmp, settings=Settings(mode="dry-run",
                                       env_file=str(env_file)),
                provider_factory=provider_factory)
            result = controller.handle_text(
                "open browser and search github")
            self.assertEqual(result["status"], "done")
            self.assertEqual(
                seen["spec"],
                "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b")
            self.assertTrue(seen["has_key"])
            self.assertIn("Opening the browser.", spoken)
            self.assertIn("browser open.", spoken)
            self.assertNotIn(FAKE_KEY, "\n".join(logs + spoken))

    def test_planner_403_speaks_and_prompts_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompted = []

            class Forbidden:
                def stream_commands(self, *args, **kwargs):
                    raise ProviderError(
                        "nvidia rejected the API key (HTTP 403): the key "
                        "may be wrong, expired, or without inference "
                        "permission. Open Settings to check the key, or "
                        "switch provider or model. Instant commands "
                        "still work.", status=403)
                    yield  # pragma: no cover

            controller, spoken, _logs, _ex = make_controller(
                tmp, provider_factory=lambda spec, env: Forbidden(),
                on_settings_needed=prompted.append)
            # Key present via env so routing reaches the planner.
            controller.env = {"NVIDIA_API_KEY": FAKE_KEY}
            result = controller.handle_text("do a planner task")
            self.assertEqual(result["status"], "error")
            self.assertTrue(result["needs_settings"])
            self.assertEqual(prompted, ["planner-error"])
            self.assertTrue(any("403" in line for line in spoken))
            self.assertEqual(controller.state, "error")
            # Instant commands are unaffected by the broken key.
            self.assertEqual(controller.handle_text("next tab")["status"],
                             "done")

    def test_drive_gate_requires_toggle(self):
        with tempfile.TemporaryDirectory() as tmp:
            controller, spoken, _logs, executors = make_controller(
                tmp, settings=Settings(mode="drive", drive_enabled=False))
            self.assertEqual(controller.effective_mode(), Mode.DRY_RUN)
            controller.handle_text("scroll down")
            self.assertEqual(executors[-1].mode_seen, Mode.DRY_RUN)
            self.assertTrue(any("Drive is turned off" in line
                                for line in spoken))
            controller.update_settings(drive_enabled=True)
            self.assertEqual(controller.effective_mode(), Mode.DRIVE)
            controller.handle_text("scroll down")
            self.assertEqual(executors[-1].mode_seen, Mode.DRIVE)

    def test_risky_confirm_hook_and_credential_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            answers = iter([False, True, True])
            prompts = []

            def confirm(prompt):
                prompts.append(prompt)
                return next(answers)

            script = ['click 10 10', 'done "sent"']
            controller, spoken, _logs, executors = make_controller(
                tmp, settings=Settings(mode="drive", drive_enabled=True),
                provider_factory=lambda spec, env: FakeProvider(script),
                confirm_fn=confirm)
            controller.env = {"NVIDIA_API_KEY": FAKE_KEY}
            result = controller.handle_text("send the email")
            self.assertEqual(len(prompts), 1)
            self.assertTrue(any("blocked" in line for line in spoken))
            self.assertEqual(
                [c.verb for c in executors[-1].commands], [])
            result = controller.handle_text("send the email")
            self.assertIn("click",
                          [c.verb for c in executors[-1].commands])
            # Credentials are refused even when confirm says yes.
            controller.provider_factory = lambda spec, env: FakeProvider(
                ['type "my password is hunter2"', 'done "typed"'])
            controller.handle_text("type my password")
            self.assertNotIn("type",
                             [c.verb for c in executors[-1].commands])

    def test_apply_settings_form_saves_key_outside_settings_toml(self):
        with tempfile.TemporaryDirectory() as tmp:
            controller, _spoken, logs, _ex = make_controller(tmp)
            self.assertTrue(controller.needs_first_run())
            status = controller.apply_settings_form(
                {"provider": "nvidia",
                 "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
                 "mode": "drive", "drive_enabled": True},
                api_key=FAKE_KEY)
            self.assertTrue(status.has_key)
            self.assertFalse(controller.needs_first_run())
            settings_text = (Path(tmp) / "settings.toml").read_text()
            self.assertNotIn(FAKE_KEY, settings_text)
            self.assertIn(FAKE_KEY, (Path(tmp) / ".env").read_text())
            self.assertNotIn(FAKE_KEY, "\n".join(logs))
            self.assertEqual(controller.effective_mode(), Mode.DRIVE)
            # Blank key on a later save keeps the saved key.
            controller.apply_settings_form({"mode": "guide"}, api_key="")
            self.assertFalse(controller.needs_first_run())

    def test_hotkey_and_orb_click_routing(self):
        with tempfile.TemporaryDirectory() as tmp:
            controller, spoken, _logs, executors = make_controller(
                tmp, transcribe_fn=lambda: "scroll down")
            controller.hotkey_pressed()
            self.assertEqual(controller.state, "listening")
            result = controller.hotkey_released()
            self.assertEqual(result["status"], "done")
            controller.toggle_talk()  # orb click: listen once
            self.assertEqual(controller.state, "done")
            self.assertEqual(len(executors), 2)

    def test_stop_during_listen_discards_transcript(self):
        with tempfile.TemporaryDirectory() as tmp:
            holder = {}

            def transcribe():
                holder["controller"].stop_session()
                return "scroll down"

            controller, _spoken, _logs, executors = make_controller(
                tmp, transcribe_fn=transcribe)
            holder["controller"] = controller
            result = controller.listen_once()
            self.assertEqual(result["status"], "stopped")
            self.assertEqual(executors, [])

    def test_menu_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            controller, _s, _l, _e = make_controller(
                tmp, settings=Settings(mode="guide"))
            items = controller.menu_items()
            labels = [label for label, _action in items]
            self.assertEqual(labels, ["Talk / stop", "Settings", "Mode",
                                      "Stop session", "Quit"])
            mode_items = dict(items)["Mode"]
            checked = [value for _label, value, is_checked in mode_items
                       if is_checked]
            self.assertEqual(checked, ["guide"])


class ConfirmBridgeTests(unittest.TestCase):
    def test_request_poll_resolve(self):
        import threading
        bridge = ConfirmBridge()
        answers = []
        thread = threading.Thread(
            target=lambda: answers.append(bridge.request("Allow?")))
        thread.start()
        for _ in range(100):
            prompt = bridge.poll()
            if prompt:
                break
            thread.join(timeout=0.01)
        self.assertEqual(prompt, "Allow?")
        bridge.resolve(True)
        thread.join(timeout=2)
        self.assertEqual(answers, [True])


class SingleInstanceTests(unittest.TestCase):
    def test_second_launch_blocked_stale_lock_taken_over(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "winfall.lock"
            alive = {1111}
            first = SingleInstanceLock(path, pid=1111,
                                       is_alive_fn=lambda pid: pid in alive)
            self.assertTrue(first.acquire())
            second = SingleInstanceLock(path, pid=2222,
                                        is_alive_fn=lambda pid: pid in alive)
            self.assertFalse(second.acquire())
            self.assertEqual(second.holder_pid, 1111)
            alive.clear()  # first instance crashed without releasing
            self.assertTrue(second.acquire())
            second.release()
            self.assertFalse(path.exists())
            first.release()  # not the holder any more: must not error


class ProviderErrorTests(unittest.TestCase):
    def _provider(self, code):
        config = resolve_provider(
            "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b",
            env={"NVIDIA_API_KEY": FAKE_KEY})

        def opener(request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url, code, "error", hdrs=None, fp=None)

        return OpenAICompatProvider(config, opener=opener)

    def test_410_retired_model_message(self):
        with self.assertRaises(ProviderError) as caught:
            list(self._provider(410).stream_commands("task"))
        self.assertEqual(caught.exception.status, 410)
        self.assertIn("nemotron", str(caught.exception))
        self.assertIn("Settings", str(caught.exception))
        self.assertNotIn(FAKE_KEY, str(caught.exception))

    def test_403_key_message(self):
        with self.assertRaises(ProviderError) as caught:
            list(self._provider(403).stream_commands("task"))
        self.assertEqual(caught.exception.status, 403)
        self.assertIn("inference permission", str(caught.exception))


class InstantOpenTests(unittest.TestCase):
    def test_compound_open_goes_to_planner(self):
        matcher = InstantMatcher()
        self.assertIsNone(matcher.match("open chrome and search github"))
        self.assertEqual(matcher.match("open chrome").text, "chrome")
        self.assertEqual(matcher.match("open github.com").text, "github.com")
        search = matcher.match("search github")
        self.assertIn("google.com/search?q=github", search.text)
        self.assertIsNone(matcher.match("search my files for taxes"))

    def test_open_refuses_protocols_and_shell_metachars(self):
        for target in ("ms-settings:", "file:///etc/passwd",
                       "chrome & calc", "x|y"):
            with self.assertRaises(ValueError):
                WindowsExecutor._open(target)


if __name__ == "__main__":
    unittest.main()
