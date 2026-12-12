import unittest

from time import monotonic
from unittest.mock import Mock

from accessibility.backend import (
  AccessibilityBackend,
  matches_text
)

from accessibility.models import (
  ApplicationInfo,
  AccessibleElement,
  AccessibilityScan
)

from accessibility.exceptions import *


class TestAccessibility(unittest.TestCase):
  def setUp(self):
    self.backend = AccessibilityBackend()

  def test_lazy_connection(self):
    self.assertIsNone(self.backend.api)

  def test_application_model(self):
    app = ApplicationInfo("Firefox", 123)

    self.assertEqual(
      app.metadata()["pid"],
      123
    )

  def test_element_model(self):
    element = AccessibleElement(
      application_pid=123,
      path=(0, 1),
      name="Save",
      role="push button",
      enabled=True,
      sensitive=True,
      visible=True,
      showing=True,
      focused=False,
      checked=False,
      selected=False,
      editable=False,
      actions=("click",)
    )

    self.assertEqual(element.name, "Save")
    self.assertTrue(element.enabled)

  def test_scan_model(self):
    scan = AccessibilityScan(
      elements=(),
      visited_nodes=10,
      elapsed_ms=5.0,
      truncated=True
    )

    self.assertTrue(scan.truncated)

  def test_exact_matching(self):
    self.assertTrue(
      matches_text("Settings", "Settings")
    )

  def test_case_insensitive_matching(self):
    self.assertTrue(
      matches_text("Settings", "settings")
    )

  def test_substring_matching(self):
    self.assertTrue(
      matches_text(
        "Open Settings",
        "Settings",
        exact=False
      )
    )

  def test_exact_match_rejection(self):
    self.assertFalse(
      matches_text(
        "Open Settings",
        "Settings"
      )
    )

  def test_expired_deadline(self):
    with self.assertRaises(
      AccessibilityTimeoutError
    ):
      self.backend.check_deadline(
        monotonic() - 1
      )

  def test_invalid_timeout(self):
    with self.assertRaises(ValueError):
      with self.backend.operation(-1):
        pass

  def test_busy_backend(self):
    self.backend.lock.acquire()

    try:
      with self.assertRaises(
        AccessibilityBusyError
      ):
        with self.backend.operation(1):
          pass

    finally:
      self.backend.lock.release()

  def test_lock_released_after_error(self):
    self.backend.connect = Mock(
      side_effect=AccessibilityUnavailableError
    )

    with self.assertRaises(
      AccessibilityUnavailableError
    ):
      with self.backend.operation(1):
        pass

    self.assertFalse(
      self.backend.lock.locked()
    )

  def test_unauthorized_action(self):
    with self.assertRaises(
      AccessibilityActionError
    ):
      self.backend.perform_action(
        123,
        "Save",
        "push button"
      )

  def test_unsupported_action(self):
    with self.assertRaises(
      AccessibilityActionError
    ):
      self.backend.perform_action(
        123,
        "Save",
        "push button",
        "unknown",
        authorized=True
      )

  def test_incomplete_unique_search(self):
    self.backend.get_application = Mock()

    def incomplete_walk(app, deadline, stats):
      stats["truncated"] = True
      return iter(())

    self.backend.walk_tree = incomplete_walk

    with self.assertRaises(AccessibilityError):
      self.backend.resolve_unique(
        123,
        "Save",
        "push button",
        monotonic() + 5
      )


if __name__ == "__main__":
  unittest.main()