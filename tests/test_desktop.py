"""Desktop regression tests for Nino AI.

Place in tests/test_desktop.py. Run from the project root:
  python -m unittest discover -s tests -p test_desktop.py -v

Live session tests (requires GNOME Wayland and portal permission):
  NINO_TEST_LIVE=1 python -m unittest discover -s tests -p test_desktop.py -v

No Gemini API key is needed. Default tests never inject input.
"""
import inspect
import os
import unittest
from unittest.mock import Mock, patch

from tools import desktop as d


WINDOW_ID = "3308057909"
OTHER_ID = "3308057910"
WINDOW = {"id": int(WINDOW_ID), "title": "Test Editor", "focus": True}
OTHER = {"id": int(OTHER_ID), "title": "Other Window", "focus": False}


def registered_tools():
  registry = Mock()
  d.register_desktop_tools(registry)
  return [tuple(item.args) for item in registry.register.call_args_list]


def sample_value(schema):
  if "enum" in schema:
    return schema["enum"][0]
  kind = schema.get("type", "").upper()
  if kind == "STRING":
    return "test"
  if kind == "BOOLEAN":
    return False
  if kind == "INTEGER":
    return 1
  if kind == "NUMBER":
    return 1.0
  if kind == "ARRAY":
    return []
  if kind == "OBJECT":
    return {}
  raise AssertionError(f"Unknown schema type: {kind}")


class RegistrationTests(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    cls.entries = registered_tools()
    cls.tools = {decl["name"]: (fn, decl) for fn, decl in cls.entries}

  def test_registry_not_empty(self):
    self.assertGreaterEqual(len(self.entries), 53)

  def test_unique_names(self):
    names = [decl["name"] for _, decl in self.entries]
    self.assertEqual(len(names), len(set(names)))

  def test_core_tools_present(self):
    for name in (
      "start_desktop_control", "stop_desktop_control",
      "get_desktop_control_status", "emergency_stop",
      "get_input_state", "release_all_inputs", "type_text",
      "move_mouse_smooth"
    ):
      with self.subTest(tool=name):
        self.assertIn(name, self.tools)

  def test_registry_names_match_functions(self):
    for fn, decl in self.entries:
      with self.subTest(tool=decl["name"]):
        self.assertTrue(callable(fn))
        self.assertEqual(fn.__name__, decl["name"])
        self.assertTrue(decl["description"].strip())

  def test_parameter_schemas(self):
    for _, decl in self.entries:
      with self.subTest(tool=decl["name"]):
        schema = decl.get("parameters", {})
        if not schema:
          continue
        self.assertEqual(schema["type"].upper(), "OBJECT")
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        self.assertEqual(len(required), len(set(required)))
        self.assertTrue(set(required) <= set(properties))
        for prop in properties.values():
          self.assertIn("type", prop)

  def test_tool_signatures_accept_declared_arguments(self):
    # Regression test for unexpected keyword argument expected_window_id.
    # bind() checks signatures without executing any desktop action.
    for fn, decl in self.entries:
      with self.subTest(tool=decl["name"]):
        schema = decl.get("parameters", {})
        properties = schema.get("properties", {})
        arguments = {
          key: sample_value(value) for key, value in properties.items()
        }
        signature = inspect.signature(fn)
        signature.bind(**arguments)
        signature.bind(**{
          key: arguments[key] for key in schema.get("required", [])
        })

  def test_type_text_schema(self):
    _, decl = self.tools["type_text"]
    schema = decl["parameters"]
    self.assertIn("text", schema["required"])
    self.assertIn("expected_window_id", schema["required"])
    self.assertIn("interval", schema["properties"])
    self.assertNotIn("interval", schema["required"])

  def test_type_text_focus_mismatch_is_rejected(self):
    fn, _ = self.tools["type_text"]
    # Force focus validation to fail before any input is submitted.
    with patch.object(d, "desktop_session", Mock()), patch.object(
      d, "verify_focused_window",
      side_effect=RuntimeError("Focus mismatch")
    ) as verify:
      result = fn(text="Nino", expected_window_id=WINDOW_ID)
    verify.assert_called_once_with(WINDOW_ID)
    self.assertFalse(result["success"])


  def test_all_guarded_tools_reject_wrong_window(self):
    for fn, decl in self.entries:
      schema = decl.get("parameters", {})
      properties = schema.get("properties", {})
      if "expected_window_id" not in properties:
        continue
      arguments = {
        key: sample_value(properties[key])
        for key in schema.get("required", [])
      }
      arguments["expected_window_id"] = OTHER_ID
      with self.subTest(tool=decl["name"]):
        with patch.object(d, "desktop_session", Mock()), patch.object(
          d, "verify_focused_window",
          side_effect=RuntimeError("Wrong window")
        ) as verify:
          result = fn(**arguments)
        verify.assert_called_once_with(OTHER_ID)
        self.assertFalse(result["success"])


class WrapperTests(unittest.TestCase):

  def test_success(self):
    def example(text):
      return {"text": text}

    wrapped = d.desktop_tool(example, False)
    result = wrapped(text="Nino")
    self.assertTrue(result["success"])
    self.assertEqual(result["result"], {"text": "Nino"})

  def test_function_name_preserved(self):
    def example():
      pass

    self.assertEqual(d.desktop_tool(example, False).__name__, "example")

  def test_error_reported(self):
    def example():
      raise ValueError("Invalid input")

    result = d.desktop_tool(example, False)()
    self.assertFalse(result["success"])
    self.assertEqual(result["error"], "INVALID_ARGUMENT")

  def test_focus_id_not_forwarded_to_function(self):
    target = Mock(return_value={"status": "submitted"})
    target.__name__ = "example"

    # Use a normal function with the same signature as type_text.
    def example(text, interval=0.03):
      return target(text=text, interval=interval)

    wrapped = d.desktop_tool(example, True)
    with patch.object(d, "verify_focused_window", return_value=True) as verify:
      result = wrapped(text="Nino", expected_window_id=WINDOW_ID)
    verify.assert_called_once_with(WINDOW_ID)
    target.assert_called_once_with(text="Nino", interval=0.03)
    self.assertTrue(result["success"])

  def test_focus_checked_before_action(self):
    events = []

    def example(text):
      events.append("input")
      return text

    def verify(window_id):
      events.append("focus")
      return True

    with patch.object(d, "verify_focused_window", side_effect=verify):
      result = d.desktop_tool(example, True)(
        text="Nino", expected_window_id=WINDOW_ID
      )
    self.assertTrue(result["success"])
    self.assertEqual(events, ["focus", "input"])

  def test_wrong_focus_prevents_input(self):
    target = Mock()

    def example(text):
      return target(text)

    with patch.object(d, "verify_focused_window",
                      side_effect=RuntimeError("Wrong window")):
      result = d.desktop_tool(example, True)(
        text="Nino", expected_window_id=OTHER_ID
      )
    self.assertFalse(result["success"])
    target.assert_not_called()

  def test_missing_focus_id_prevents_input(self):
    target = Mock()

    def example(text):
      return target(text)

    with patch.object(d, "verify_focused_window",
                      side_effect=RuntimeError("Missing window ID")):
      result = d.desktop_tool(example, True)(text="Nino")
    self.assertFalse(result["success"])
    target.assert_not_called()

  def test_optional_parameter(self):
    def example(text, interval=0.03):
      return interval

    wrapped = d.desktop_tool(example, False)
    self.assertEqual(wrapped(text="Nino")["result"], 0.03)
    self.assertEqual(wrapped(text="Nino", interval=0.1)["result"], 0.1)


class FocusTests(unittest.TestCase):

  def test_correct_window(self):
    with patch.object(d, "get_focused_window", return_value=WINDOW.copy()):
      d.verify_focused_window(WINDOW_ID)

  def test_wrong_window(self):
    with patch.object(d, "get_focused_window", return_value=WINDOW.copy()):
      with self.assertRaises(Exception):
        d.verify_focused_window(OTHER_ID)

  def test_no_focused_window(self):
    with patch.object(d, "get_focused_window", return_value=None):
      with self.assertRaises(Exception):
        d.verify_focused_window(WINDOW_ID)

  def test_window_listing(self):
    # Phase 9 imports list_windows into the desktop module.
    with patch.object(d, "list_windows", return_value=[OTHER, WINDOW]):
      result = d.get_focused_window()
    self.assertIsInstance(result, dict)
    self.assertEqual(str(result.get("id", result.get("window_id"))),
                     WINDOW_ID)


@unittest.skipUnless(os.getenv("NINO_TEST_LIVE") == "1",
                     "Live portal tests are opt-in")
class LiveDesktopTests(unittest.TestCase):
  """Real portal/backend tests. No clicks or key presses are generated."""

  def setUp(self):
    self.addCleanup(d.stop_desktop_control)
    d.stop_desktop_control()

  def start_session(self):
    result = d.start_desktop_control()
    self.assertTrue(result["active"])
    self.assertTrue(result["keyboard"])
    self.assertTrue(result["mouse"])
    self.assertTrue(result["session"])
    return result

  def test_initially_stopped(self):
    status = d.get_desktop_control_status()
    self.assertFalse(status["active"])
    self.assertIsNone(status["session"])

  def test_start_and_status(self):
    started = self.start_session()
    status = d.get_desktop_control_status()
    self.assertTrue(status["active"])
    self.assertEqual(status["session"], started["session"])

  def test_stop(self):
    self.start_session()
    d.stop_desktop_control()
    status = d.get_desktop_control_status()
    self.assertFalse(status["active"])
    self.assertIsNone(status["session"])
    self.assertFalse(status["keyboard"])
    self.assertFalse(status["mouse"])

  def test_input_state(self):
    self.start_session()
    state = d.get_input_state()
    self.assertEqual(state["held_keys"], 0)
    self.assertEqual(state["held_buttons"], 0)

  def test_release_all(self):
    self.start_session()
    d.release_all_inputs()
    state = d.get_input_state()
    self.assertEqual(state["held_keys"], 0)
    self.assertEqual(state["held_buttons"], 0)

  def test_emergency_stop(self):
    self.start_session()
    d.emergency_stop()
    self.assertFalse(d.get_desktop_control_status()["active"])

  def test_restart_after_stop(self):
    first = self.start_session()
    d.stop_desktop_control()
    second = self.start_session()
    self.assertNotEqual(first["session"], second["session"])
    state = d.get_input_state()
    self.assertEqual(state["held_keys"], 0)
    self.assertEqual(state["held_buttons"], 0)


@unittest.skipUnless(os.getenv("NINO_TEST_INPUT") == "1",
                     "Real input tests are opt-in")
class LiveInputTests(unittest.TestCase):
  """Use a disposable Tk editor, never a personal document.

  Requires python3-tk and GNOME Wayland. Do not touch the mouse or keyboard
  while these tests run. Input tests check observable GUI results.
  """

  def setUp(self):
    import tkinter as tk
    import time

    self.tk = tk
    self.time = time
    self.root = tk.Tk()
    self.addCleanup(self.root.destroy)
    self.root.title("Nino Desktop Test - disposable")
    self.root.geometry("500x300")
    self.editor = tk.Text(self.root)
    self.editor.pack(fill="both", expand=True)
    self.root.update()
    self.addCleanup(d.stop_desktop_control)
    result = d.start_desktop_control()
    self.assertTrue(result["active"])
    self.root.lift()
    self.editor.focus_force()
    self.pump()
    focused = d.get_focused_window()
    self.assertIsInstance(focused, dict)
    self.assertIn("Nino Desktop Test", focused.get("title", ""),
                  "Focus the disposable test window before testing input")
    self.window_id = str(focused.get("id", focused.get("window_id")))
    self.tools = {decl["name"]: (fn, decl) for fn, decl in registered_tools()}

  def pump(self):
    deadline = self.time.monotonic() + 0.5
    while self.time.monotonic() < deadline:
      self.root.update()
      self.time.sleep(0.01)

  def invoke(self, name, **kwargs):
    d.verify_focused_window(self.window_id)
    fn, decl = self.tools[name]
    if "expected_window_id" in decl.get("parameters", {}).get("properties", {}):
      kwargs["expected_window_id"] = self.window_id
    result = fn(**kwargs)
    self.assertTrue(result["success"], result)
    self.pump()
    return result

  def test_type_text_visible(self):
    self.invoke("type_text", text="Hello, I am Nino!")
    self.assertEqual(self.editor.get("1.0", "end-1c"), "Hello, I am Nino!")

  def test_typing_twice(self):
    self.invoke("type_text", text="abc")
    self.invoke("type_text", text="123")
    self.assertEqual(self.editor.get("1.0", "end-1c"), "abc123")

  def test_type_text_wrong_window(self):
    fn, _ = self.tools["type_text"]
    result = fn(text="must not appear", expected_window_id="0")
    self.assertFalse(result["success"])
    self.pump()
    self.assertEqual(self.editor.get("1.0", "end-1c"), "")

  def test_keyboard_released_after_typing(self):
    self.invoke("type_text", text="Nino")
    state = d.get_input_state()
    self.assertEqual(state["held_keys"], 0)
    self.assertEqual(state["held_buttons"], 0)

  def test_relative_mouse_movement(self):
    # Look for the relative-motion tool using its registered schema.
    for name in ("move_mouse_relative", "move_mouse_by", "move_mouse"):
      if name not in self.tools:
        continue
      _, decl = self.tools[name]
      props = decl.get("parameters", {}).get("properties", {})
      if {"dx", "dy"} <= set(props):
        arguments = {"dx": 20, "dy": 0}
        break
    else:
      self.skipTest("No relative movement tool with dx/dy parameters found")

    # Keep the pointer inside the disposable window before moving it.
    x, y = self.root.winfo_pointerxy()
    left, top = self.root.winfo_rootx(), self.root.winfo_rooty()
    if not (left + 30 < x < left + self.root.winfo_width() - 30
            and top + 30 < y < top + self.root.winfo_height() - 30):
      self.skipTest("Place the pointer near the center of the test window")
    self.invoke(name, **arguments)
    new_x, new_y = self.root.winfo_pointerxy()
    self.assertGreater(new_x, x)
    self.assertLessEqual(abs(new_y - y), 2)

  def test_emergency_stop_blocks_typing(self):
    d.emergency_stop()
    self.assertFalse(d.get_desktop_control_status()["active"])
    fn, _ = self.tools["type_text"]
    result = fn(text="must not appear", expected_window_id=self.window_id)
    self.assertFalse(result["success"])
    self.pump()
    self.assertEqual(self.editor.get("1.0", "end-1c"), "")


if __name__ == "__main__":
  unittest.main(verbosity=2)
