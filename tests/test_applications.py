import inspect
import json
import subprocess
import tempfile
import unittest

from pathlib import Path
from unittest.mock import Mock, call, patch

from tools import applications as a


ID = "3308057909"
WINDOWS = [{
  "id": int(ID),
  "title": "Test Terminal",
  "wm_class": "org.gnome.Terminal",
  "pid": 42,
  "workspace": 0,
  "focus": True
}]


class ApplicationTests(unittest.TestCase):

  def test_registry(self):
    registry = Mock()
    a.register_application_tools(registry)
    self.assertEqual(registry.register.call_count, 24)
    names = set()
    for item in registry.register.call_args_list:
      function, declaration = item.args
      self.assertNotIn(function.__name__, names)
      names.add(function.__name__)
      self.assertEqual(declaration["name"], function.__name__)
      schema = declaration.get("parameters", {})
      self.assertEqual(
        set(inspect.signature(function).parameters),
        set(schema.get("properties", {}))
      )
      self.assertEqual(
        set(schema.get("required", [])),
        set(schema.get("properties", {}))
      )

  def test_wayland(self):
    with patch.dict(a.os.environ, {
      "XDG_SESSION_TYPE": "wayland",
      "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"
    }):
      a.require_wayland()

  def test_wrong_session(self):
    with patch.dict(a.os.environ, {"XDG_SESSION_TYPE": "x11"}):
      with self.assertRaises(RuntimeError):
        a.require_wayland()

  def test_wrong_desktop(self):
    with patch.dict(a.os.environ, {
      "XDG_SESSION_TYPE": "wayland",
      "XDG_CURRENT_DESKTOP": "KDE"
    }):
      with self.assertRaises(RuntimeError):
        a.require_wayland()

  def test_id_validation(self):
    self.assertEqual(a.encode_window_id(ID), f"uint32:{ID}")
    for value in [-1, 2**32, True, 1.5, "invalid"]:
      with self.subTest(value=value):
        with self.assertRaises(ValueError):
          a.encode_window_id(value)

  def test_dbus_command(self):
    with patch.object(a, "require_wayland"), patch.object(
      a.subprocess, "run", return_value=Mock(stdout=" [] ")
    ) as run:
      self.assertEqual(a.read_dbus("List"), [])
      command = run.call_args.args[0]
      self.assertIn(a.DBUS_PATH, command)
      self.assertIn(f"{a.DBUS_INTERFACE}.List", command)
      self.assertTrue(run.call_args.kwargs["check"])

  def test_dbus_failures(self):
    failures = [
      subprocess.TimeoutExpired("dbus-send", 5),
      subprocess.CalledProcessError(1, "dbus-send", stderr="UnknownMethod"),
      FileNotFoundError()
    ]
    for failure in failures:
      with self.subTest(failure=failure), patch.object(
        a, "require_wayland"
      ), patch.object(a.subprocess, "run", side_effect=failure):
        with self.assertRaises(RuntimeError):
          a.call_dbus("List")

  def test_invalid_json(self):
    with patch.object(a, "call_dbus", return_value="invalid"):
      with self.assertRaises(RuntimeError):
        a.read_dbus("List")
    with patch.object(a, "_call_dbus", return_value="invalid"):
      with self.assertRaises(RuntimeError):
        a.call_nino_desktop("ListWorkspaces")

  def test_find_app(self):
    apps = {"firefox.desktop": {"name": "Firefox", "path": "/mock/firefox.desktop"}}
    with patch.object(a, "discover_apps", return_value=apps):
      self.assertEqual(a.find_app("FIREFOX"), apps["firefox.desktop"])
      with self.assertRaises(ValueError):
        a.find_app("nonexistent")

  def test_open_app(self):
    with patch.object(a, "find_app", return_value={
      "name": "Firefox", "path": "/mock/firefox.desktop"
    }), patch.object(a.subprocess, "run") as run:
      a.open_app("firefox")
      run.assert_called_once_with(
        ["gio", "launch", "/mock/firefox.desktop"], check=True, timeout=15
      )

  def test_open_file_and_directory(self):
    with tempfile.TemporaryDirectory() as folder:
      directory = Path(folder)
      file = directory / "example.txt"
      file.write_text("Nino")
      with patch.object(a, "find_app", return_value={
        "name": "Files", "path": "/mock/files.desktop"
      }), patch.object(a.subprocess, "run") as run:
        for path, kind in [(file, "file"), (directory, "directory")]:
          self.assertEqual(a.open_file("Files", str(path))["type"], kind)
          self.assertEqual(run.call_args.args[0][-1], path.as_uri())
        with self.assertRaises(FileNotFoundError):
          a.open_file("Files", str(directory / "missing"))

  def test_startup_confirmation(self):
    with tempfile.TemporaryDirectory() as folder:
      source = Path(folder) / "test.desktop"
      source.write_text("[Desktop Entry]\nName=Test\nType=Application\nExec=true\n")
      directory = Path(folder) / "autostart"
      with patch.object(a, "find_app", return_value={
        "name": "Test", "path": str(source)
      }), patch.object(a, "startup_directory", return_value=directory):
        with patch("builtins.input", return_value="n"):
          with self.assertRaises(PermissionError):
            a.manage_startup_app("Test", "enable")
        self.assertEqual(a.list_startup_apps(), [])
        with patch("builtins.input", return_value="y"):
          a.manage_startup_app("Test", "enable")
          self.assertEqual(len(a.list_startup_apps()), 1)
          a.manage_startup_app("Test", "disable")
          self.assertEqual(a.list_startup_apps(), [])


class WindowTests(unittest.TestCase):

  def setUp(self):
    reader = patch.object(a, "read_dbus", side_effect=lambda method, *args:
      WINDOWS if method == "List" else {"width": 800, "height": 600})
    writer = patch.object(a, "call_dbus")
    desktop = patch.object(a, "call_nino_desktop")
    self.reader = reader.start()
    self.writer = writer.start()
    self.desktop = desktop.start()
    self.addCleanup(reader.stop)
    self.addCleanup(writer.stop)
    self.addCleanup(desktop.stop)

  def test_window_info(self):
    self.assertEqual(a.list_windows()[0]["id"], ID)
    self.assertEqual(a.get_active_window()["id"], ID)
    self.assertEqual(a.get_window_title(ID), "Test Terminal")
    self.assertEqual(a.get_window_details(ID)["width"], 800)
    with self.assertRaises(ValueError):
      a.validate_window("123")

  def test_no_active_window(self):
    self.reader.side_effect = None
    self.reader.return_value = []
    self.assertIsNone(a.get_active_window())

  def test_close_without_confirmation(self):
    with patch("builtins.input", side_effect=AssertionError("Unexpected confirmation")):
      self.assertEqual(a.close_app(ID)["status"], "requested")
    self.writer.assert_called_once_with("Close", f"uint32:{ID}")

  def test_switch_window(self):
    a.switch_window(ID)
    self.writer.assert_called_once_with("Activate", f"uint32:{ID}")

  def test_manage_window(self):
    for action, methods in [
      ("maximize", ["Maximize"]),
      ("minimize", ["Minimize"]),
      ("restore", ["Unminimize", "Unmaximize", "Activate"])
    ]:
      self.writer.reset_mock()
      a.manage_window(ID, action)
      self.assertEqual(self.writer.call_args_list, [
        call(method, f"uint32:{ID}") for method in methods
      ])
    with self.assertRaises(ValueError):
      a.manage_window(ID, "invalid")

  def test_resize_and_move(self):
    a.resize_window(ID, 800, 600)
    self.writer.assert_called_with("Resize", f"uint32:{ID}", "uint32:800", "uint32:600")
    a.move_window(ID, -20, 50)
    self.writer.assert_called_with("Move", f"uint32:{ID}", "int32:-20", "int32:50")
    for function, args in [
      (a.resize_window, (ID, 0, 600)),
      (a.move_window, (ID, 2.5, 0))
    ]:
      with self.assertRaises(ValueError):
        function(*args)

  def test_above(self):
    a.set_window_above(ID, True)
    self.writer.assert_called_with("MakeAbove", f"uint32:{ID}")
    a.set_window_above(ID, False)
    self.writer.assert_called_with("UnmakeAbove", f"uint32:{ID}")
    with self.assertRaises(ValueError):
      a.set_window_above(ID, "false")

  def test_workspaces(self):
    with patch.object(a, "list_workspaces", return_value=[
      {"index": 0, "active": True}, {"index": 1, "active": False}
    ]):
      self.assertEqual(a.get_active_workspace()["index"], 0)
      a.switch_workspace(1)
      self.desktop.assert_called_with("SwitchWorkspace", "uint32:1")
      a.move_window_to_workspace(ID, 1)
      self.writer.assert_called_with("MoveToWorkspace", f"uint32:{ID}", "uint32:1")
      with self.assertRaises(ValueError):
        a.switch_workspace(99)

  def test_monitors(self):
    with patch.object(a, "list_monitors", return_value=[{"index": 0}, {"index": 1}]):
      a.move_window_to_monitor(ID, 1)
      self.desktop.assert_called_with("MoveToMonitor", f"uint32:{ID}", "uint32:1")
      with self.assertRaises(ValueError):
        a.move_window_to_monitor(ID, 99)

  def test_fullscreen(self):
    for enabled in (True, False):
      a.set_fullscreen(ID, enabled)
      self.desktop.assert_called_with(
        "SetFullscreen", f"uint32:{ID}", f"boolean:{str(enabled).lower()}"
      )


if __name__ == "__main__":
  unittest.main()
