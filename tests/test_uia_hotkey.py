# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Tests for background UIA mode, push-to-talk and the companion pill.

Fakes only: no GUI, no screen, no real input, no uiautomation package.
"""
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from winfall.commands import Command
from winfall.hotkey import HotkeyUnavailable, PushToTalk
from winfall.overlay import COMPANION_STATES, Companion
from winfall.uia import (
    BackgroundExecutor,
    Element,
    UIAUnavailable,
    _load_uia,
    collect_elements,
    format_element_table,
    uia_available,
)

IS_WINDOWS = sys.platform == "win32"


# --- fakes -------------------------------------------------------------------

class FakeRect:
    def __init__(self, left, top, right, bottom):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom

    @property
    def width(self):
        return self.right - self.left

    @property
    def height(self):
        return self.bottom - self.top


class FakeInvokePattern:
    def __init__(self):
        self.calls = 0

    def Invoke(self):
        self.calls += 1


class FakeLegacyPattern:
    def __init__(self):
        self.calls = 0

    def DoDefaultAction(self):
        self.calls += 1


class FakeValuePattern:
    def __init__(self, is_read_only=False):
        self.values = []
        self.IsReadOnly = is_read_only

    def SetValue(self, text):
        self.values.append(text)


class FakeControl:
    """Duck-typed stand-in for a uiautomation control."""

    def __init__(self, name="", control_type="PaneControl", rect=None,
                 enabled=True, is_password=False, children=(),
                 invoke=None, legacy=None, value=None):
        self.Name = name
        self.ControlTypeName = control_type
        self.BoundingRectangle = rect if rect is not None else FakeRect(0, 0, 10, 10)
        self.IsEnabled = enabled
        self.IsPassword = is_password
        self._children = list(children)
        self._invoke, self._legacy, self._value = invoke, legacy, value
        self.focus_calls = 0

    def GetChildren(self):
        return list(self._children)

    def GetInvokePattern(self):
        return self._invoke

    def GetLegacyIAccessiblePattern(self):
        return self._legacy

    def GetValuePattern(self):
        return self._value

    def SetFocus(self):
        self.focus_calls += 1


def sample_tree():
    save = FakeControl("Save", "ButtonControl", FakeRect(100, 200, 180, 230))
    name_edit = FakeControl("Name", "EditControl", FakeRect(100, 240, 300, 270))
    password = FakeControl("Password", "EditControl", is_password=True)
    heading = FakeControl("Settings", "TextControl")
    checkbox = FakeControl("", "CheckBoxControl", enabled=False)
    empty_pane = FakeControl("", "PaneControl")
    container = FakeControl("", "GroupControl",
                            children=[save, name_edit, password, heading,
                                      checkbox, empty_pane])
    return FakeControl("My App", "WindowControl", children=[container])


# --- collect_elements / format_element_table ---------------------------------

class TestCollectElements(unittest.TestCase):
    def test_walk_indexing_and_password_exclusion(self):
        elements = collect_elements(sample_tree())
        self.assertEqual(
            [(e.index, e.name, e.control_type) for e in elements],
            [(1, "Save", "Button"),      # "ButtonControl" normalised
             (2, "Name", "Edit"),
             (3, "Settings", "Text"),    # named, though not actionable
             (4, "", "CheckBox")])       # actionable, though nameless
        # Password field and nameless Pane/Group containers are not listed.
        self.assertNotIn("Password", [e.name for e in elements])
        self.assertTrue(all(not e.is_password for e in elements))

    def test_rect_and_enabled(self):
        elements = collect_elements(sample_tree())
        self.assertEqual(elements[0].rect, (100, 200, 80, 30))  # x, y, w, h
        self.assertTrue(elements[0].enabled)
        self.assertFalse(elements[3].enabled)

    def test_cap(self):
        buttons = [FakeControl(f"B{i}", "ButtonControl") for i in range(10)]
        root = FakeControl("App", "WindowControl", children=buttons)
        elements = collect_elements(root, cap=3)
        self.assertEqual([e.name for e in elements], ["B0", "B1", "B2"])
        self.assertEqual([e.index for e in elements], [1, 2, 3])

    def test_tuple_rect_and_snake_case_fallbacks(self):
        class SnakeControl:
            name = "Go"
            control_type = "Button"
            rect = (10, 20, 60, 50)  # left, top, right, bottom
            enabled = True
            is_password = False

            def GetChildren(self):
                return []

        root = FakeControl("App", "WindowControl", children=[SnakeControl()])
        (element,) = collect_elements(root)
        self.assertEqual(element.rect, (10, 20, 50, 30))

    def test_format_element_table(self):
        elements = collect_elements(sample_tree())
        table = format_element_table(elements)
        self.assertEqual(table.splitlines()[0],
                         '#1 Button "Save" rect=(100,200,80,30) enabled')
        self.assertIn('#4 CheckBox ""', table)
        self.assertIn("disabled", table.splitlines()[3])

    def test_format_excludes_password_and_empty(self):
        secret = Element(1, "Password", "Edit", (0, 0, 10, 10),
                         is_password=True)
        self.assertEqual(format_element_table([secret]), "(no elements)")
        self.assertEqual(format_element_table([]), "(no elements)")


# --- BackgroundExecutor --------------------------------------------------------

def executor_with(control, **kwargs):
    element = Element(1, control.Name, "Button", (0, 0, 10, 10),
                      native=control)
    return BackgroundExecutor(elements=[element], **kwargs)


class TestBackgroundExecutor(unittest.TestCase):
    def test_press_via_invoke_pattern(self):
        invoke = FakeInvokePattern()
        control = FakeControl("Save", "ButtonControl", invoke=invoke)
        result = executor_with(control).execute(Command("press_element", (1,)))
        self.assertEqual(invoke.calls, 1)
        self.assertIn("background:", result)
        self.assertIn("#1", result)

    def test_press_falls_back_to_legacy_pattern(self):
        legacy = FakeLegacyPattern()
        control = FakeControl("Save", "ButtonControl",
                              invoke=None, legacy=legacy)
        executor_with(control).execute(Command("press_element", (1,)))
        self.assertEqual(legacy.calls, 1)

    def test_press_without_pattern_raises(self):
        control = FakeControl("Save", "ButtonControl")
        with self.assertRaises(RuntimeError):
            executor_with(control).execute(Command("press_element", (1,)))

    def test_focus(self):
        control = FakeControl("Save", "ButtonControl")
        executor_with(control).execute(Command("focus_element", (1,)))
        self.assertEqual(control.focus_calls, 1)

    def test_type_via_value_pattern(self):
        value = FakeValuePattern()
        control = FakeControl("Name", "EditControl", value=value)
        element = Element(1, "Name", "Edit", (0, 0, 10, 10), native=control)
        executor = BackgroundExecutor(elements=[element])
        executor.execute(Command("type_element", (1,), text="hello"))
        self.assertEqual(value.values, ["hello"])
        self.assertEqual(control.focus_calls, 0)  # never steals focus

    def test_type_without_value_pattern_refuses_without_keystrokes(self):
        control = FakeControl("Name", "EditControl", value=None)
        element = Element(1, "Name", "Edit", (0, 0, 10, 10), native=control)
        executor = BackgroundExecutor(elements=[element])
        with self.assertRaises(RuntimeError) as ctx:
            executor.execute(Command("type_element", (1,), text="hello"))
        self.assertIn("does not accept value input", str(ctx.exception))
        self.assertEqual(control.focus_calls, 0)

    def test_type_into_password_refused(self):
        value = FakeValuePattern()
        control = FakeControl("Password", "EditControl", value=value,
                              is_password=True)
        element = Element(1, "Password", "Edit", (0, 0, 10, 10),
                          is_password=True, native=control)
        executor = BackgroundExecutor(elements=[element])
        with self.assertRaises(RuntimeError):
            executor.execute(Command("type_element", (1,), text="secret"))
        self.assertEqual(value.values, [])

    def test_changed_element_refused(self):
        invoke = FakeInvokePattern()
        control = FakeControl("Save", "ButtonControl", invoke=invoke)
        changed = Element(1, "Delete", "Button", (0, 0, 10, 10),
                          native=FakeControl("Delete", "ButtonControl",
                                             invoke=FakeInvokePattern()))
        executor = executor_with(
            control, refresh_fn=lambda: ("My App", [changed]))
        with self.assertRaises(RuntimeError) as ctx:
            executor.execute(Command("press_element", (1,)))
        self.assertIn("changed; re-observe", str(ctx.exception))
        self.assertEqual(invoke.calls, 0)

    def test_refresh_acts_on_fresh_native(self):
        stale_invoke, fresh_invoke = FakeInvokePattern(), FakeInvokePattern()
        stale = FakeControl("Save", "ButtonControl", invoke=stale_invoke)
        fresh = Element(1, "Save", "Button", (0, 0, 10, 10),
                        native=FakeControl("Save", "ButtonControl",
                                           invoke=fresh_invoke))
        executor = executor_with(stale, refresh_fn=lambda: ("My App", [fresh]))
        executor.execute(Command("press_element", (1,)))
        self.assertEqual((stale_invoke.calls, fresh_invoke.calls), (0, 1))
        self.assertEqual(executor.window_title, "My App")

    def test_unknown_index_and_other_verbs(self):
        executor = executor_with(FakeControl("Save", "ButtonControl"))
        with self.assertRaises(RuntimeError):
            executor.execute(Command("press_element", (99,)))
        with self.assertRaises(ValueError):
            executor.execute(Command("click", (10, 10)))

    def test_lazy_load_and_element_table_via_refresh_fn(self):
        element = Element(1, "Save", "Button", (100, 200, 80, 30),
                          native=FakeControl("Save", "ButtonControl"))
        calls = []

        def refresh_fn():
            calls.append(1)
            return "My App", [element]

        executor = BackgroundExecutor(refresh_fn=refresh_fn)
        self.assertEqual(calls, [])  # nothing listed until first use
        self.assertEqual(executor.element_table(),
                         '#1 Button "Save" rect=(100,200,80,30) enabled')
        self.assertEqual(executor.refresh(), [element])
        self.assertEqual(executor.window_title, "My App")

    def test_agent_compatibility_attrs(self):
        executor = BackgroundExecutor(elements=[])
        self.assertEqual(executor.scale, 1.0)
        self.assertEqual(len(executor.screen_size()), 2)
        self.assertEqual(len(executor.cursor_position()), 2)
        if not IS_WINDOWS:
            self.assertEqual(executor.screen_size(), (1920, 1080))
            self.assertEqual(executor.cursor_position(), (0, 0))


class TestUiaAvailability(unittest.TestCase):
    def test_uia_available_never_raises(self):
        available, reason = uia_available()
        self.assertIsInstance(available, bool)
        self.assertIsInstance(reason, str)
        if not IS_WINDOWS:
            self.assertFalse(available)
            self.assertIn("Windows", reason)
        if not available:
            self.assertIn('pip install "winfall[background]"', reason)

    def test_load_uia_raises_clearly_when_unavailable(self):
        available, _ = uia_available()
        if available:
            self.skipTest("uiautomation is installed on this Windows machine")
        with self.assertRaises(UIAUnavailable) as ctx:
            _load_uia()
        self.assertIn('pip install "winfall[background]"', str(ctx.exception))


# --- PushToTalk ------------------------------------------------------------------

def scripted(states):
    iterator = iter(states)
    last = [False]

    def key_state():
        try:
            last[0] = next(iterator)
        except StopIteration:
            pass
        return last[0]

    return key_state


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class TestPushToTalk(unittest.TestCase):
    def test_edge_detection_and_held_seconds(self):
        clock = FakeClock()
        ptt = PushToTalk(key_state_fn=scripted([False, True, True, False]),
                         clock=clock, sleep=clock.sleep)
        self.assertIsNone(ptt.poll_once())
        clock.now = 1.0
        self.assertEqual(ptt.poll_once(), "pressed")
        clock.now = 2.5
        self.assertIsNone(ptt.poll_once())  # still held, no new edge
        self.assertTrue(ptt.is_held)
        self.assertEqual(ptt.held_seconds, 1.5)
        clock.now = 3.0
        self.assertEqual(ptt.poll_once(), "released")
        self.assertFalse(ptt.is_held)
        self.assertEqual(ptt.held_seconds, 2.0)

    def test_wait_for_press_and_release(self):
        clock = FakeClock()
        ptt = PushToTalk(key_state_fn=scripted([False, False, True, True, False]),
                         poll_interval=0.01, clock=clock, sleep=clock.sleep)
        self.assertTrue(ptt.wait_for_press(timeout=5))
        self.assertTrue(ptt.wait_for_release(timeout=5))
        self.assertGreater(ptt.held_seconds, 0)

    def test_wait_timeout(self):
        clock = FakeClock()
        ptt = PushToTalk(key_state_fn=lambda: False, poll_interval=0.1,
                         clock=clock, sleep=clock.sleep)
        self.assertFalse(ptt.wait_for_press(timeout=0.35))
        self.assertGreaterEqual(clock.now, 0.35)

    def test_wait_stop_event(self):
        stop = threading.Event()
        stop.set()
        ptt = PushToTalk(key_state_fn=lambda: True, poll_interval=0)
        self.assertFalse(ptt.wait_for_press(stop_event=stop))

    def test_default_source_unavailable_off_windows(self):
        if IS_WINDOWS:
            self.skipTest("default key source is available on Windows")
        with self.assertRaises(HotkeyUnavailable):
            PushToTalk().is_down()


# --- Companion ---------------------------------------------------------------------

class TestCompanion(unittest.TestCase):
    def test_states_constant(self):
        self.assertEqual(COMPANION_STATES,
                         ("idle", "listening", "thinking", "working",
                          "paused", "done", "error"))

    def test_headless_transitions_and_history(self):
        # tkinter=None in sys.modules makes the lazy import fail, exactly
        # like a headless machine: no GUI is ever created.
        with mock.patch.dict(sys.modules, {"tkinter": None}):
            companion = Companion()
            self.assertFalse(companion.set_state("listening"))
            self.assertFalse(companion.set_state("thinking", "planning"))
            self.assertFalse(companion.set_state("done"))
            companion.close()  # no-op, must not raise
        self.assertFalse(companion.available)
        self.assertEqual(companion.state, "done")
        self.assertEqual(companion.history,
                         [("listening", ""), ("thinking", "planning"),
                          ("done", "")])

    def test_disabled_never_shows(self):
        companion = Companion(enabled=False)
        self.assertFalse(companion.set_state("working", "pressing Save"))
        self.assertFalse(companion.available)
        self.assertEqual(companion.history, [("working", "pressing Save")])
        companion.close()

    def test_invalid_state_raises_and_is_not_recorded(self):
        companion = Companion(enabled=False)
        with self.assertRaises(ValueError):
            companion.set_state("dancing")
        self.assertEqual(companion.state, "idle")
        self.assertEqual(companion.history, [])


if __name__ == "__main__":
    unittest.main()
