import unittest

from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image

from vision.observation import (
  ObservationManager,
  ObservationMode,
  get_frame_age,
  validate_observation_frame,
  compare_observations
)

from vision.exceptions import *


class TestObservation(unittest.TestCase):
  def setUp(self):
    self.session = {
      "active": True,
      "session_handle": "test-session",
      "streams": [
        {"node_id": 10}
      ]
    }

    self.streaming = {
      "running": False
    }

    self.capture = Mock(
      side_effect=lambda **kwargs: self.make_frame()
    )

    self.latest = Mock(return_value=None)

    self.start = Mock(
      side_effect=self.start_stream
    )

    self.stop = Mock(
      side_effect=self.stop_stream
    )

    self.manager = ObservationManager(
      capture=self.capture,
      latest_frame=self.latest,
      screen_status=lambda: self.session,
      start_stream=self.start,
      stop_stream=self.stop,
      stream_status=lambda: self.streaming
    )

  def make_frame(
    self,
    age=0,
    color="white",
    session="test-session",
    node_id=10
  ):
    return SimpleNamespace(
      frame_id="frame-1",
      node_id=node_id,
      session_handle=session,

      monotonic_timestamp=monotonic() - age,

      width=640,
      height=480,

      image=Image.new(
        "RGB",
        (640, 480),
        color
      )
    )

  def start_stream(self, **kwargs):
    self.streaming["running"] = True

  def stop_stream(self):
    self.streaming["running"] = False

  def test_initial_mode(self):
    self.assertEqual(
      self.manager.mode,
      ObservationMode.DISABLED
    )

  def test_disabled_observation(self):
    with self.assertRaises(ObservationError):
      self.manager.observe()

    self.capture.assert_not_called()

  def test_on_demand_mode(self):
    self.manager.set_mode("on_demand")

    self.start.assert_not_called()

  def test_passive_mode(self):
    self.manager.set_mode("passive")

    self.start.assert_called_once_with(
      fps=1,
      node_id=10
    )

  def test_active_mode(self):
    self.manager.set_mode("active")

    self.start.assert_called_once_with(
      fps=5,
      node_id=10
    )

  def test_interaction_mode(self):
    self.manager.set_mode("interaction")

    self.start.assert_called_once_with(
      fps=10,
      node_id=10
    )

  def test_mode_transition(self):
    self.manager.set_mode("passive")
    self.manager.set_mode("active")

    self.stop.assert_called_once()

    self.assertEqual(
      self.manager.mode,
      ObservationMode.ACTIVE
    )

  def test_stop_observation(self):
    self.manager.set_mode("active")
    self.manager.set_mode("disabled")

    self.assertFalse(
      self.streaming["running"]
    )

  def test_cached_frame(self):
    self.manager.set_mode("on_demand")

    self.latest.return_value = (
      self.make_frame()
    )

    result = self.manager.observe()

    self.assertTrue(result.reused)
    self.capture.assert_not_called()

  def test_stale_cached_frame(self):
    self.manager.set_mode("on_demand")

    self.latest.return_value = (
      self.make_frame(age=10)
    )

    result = self.manager.observe()

    self.assertFalse(result.reused)
    self.capture.assert_called_once()

  def test_force_capture(self):
    self.manager.set_mode("on_demand")

    self.latest.return_value = (
      self.make_frame()
    )

    result = self.manager.observe(
      force=True
    )

    self.assertFalse(result.reused)
    self.capture.assert_called_once()

  def test_wrong_session_frame(self):
    self.manager.set_mode("on_demand")

    self.latest.return_value = (
      self.make_frame(session="old-session")
    )

    result = self.manager.observe()

    self.assertFalse(result.reused)
    self.capture.assert_called_once()

  def test_wrong_stream_frame(self):
    self.manager.set_mode("on_demand")

    self.latest.return_value = (
      self.make_frame(node_id=99)
    )

    result = self.manager.observe()

    self.assertFalse(result.reused)

  def test_invalid_mode(self):
    with self.assertRaises(ValueError):
      self.manager.set_mode("invalid")

  def test_inactive_session(self):
    self.session["active"] = False

    with self.assertRaises(ScreenSessionError):
      self.manager.set_mode("active")

  def test_session_revocation(self):
    self.manager.set_mode("on_demand")
    self.session["active"] = False

    with self.assertRaises(
      ObservationCancelledError
    ):
      self.manager.observe()

  def test_external_stream_protection(self):
    self.streaming["running"] = True

    with self.assertRaises(
      ObservationBusyError
    ):
      self.manager.set_mode("active")

    self.stop.assert_not_called()

  def test_busy_operation(self):
    self.manager.lock.acquire()

    try:
      with self.assertRaises(
        ObservationBusyError
      ):
        self.manager.observe()

    finally:
      self.manager.lock.release()

  def test_reset_generation(self):
    generation = self.manager.generation

    self.manager.reset()

    with self.assertRaises(
      ObservationCancelledError
    ):
      self.manager.check_generation(
        generation
      )

  def test_invalid_frame_age(self):
    self.manager.set_mode("on_demand")

    with self.assertRaises(ValueError):
      self.manager.observe(max_age=-1)

  def test_identical_observations(self):
    first = SimpleNamespace(
      frame=self.make_frame(color="white")
    )

    second = SimpleNamespace(
      frame=self.make_frame(color="white")
    )

    result = compare_observations(
      first,
      second
    )

    self.assertFalse(result["changed"])

  def test_different_observations(self):
    first = SimpleNamespace(
      frame=self.make_frame(color="white")
    )

    second = SimpleNamespace(
      frame=self.make_frame(color="black")
    )

    result = compare_observations(
      first,
      second
    )

    self.assertTrue(result["changed"])

  def test_statistics(self):
    self.manager.set_mode("on_demand")

    self.latest.return_value = (
      self.make_frame()
    )

    self.manager.observe()

    status = self.manager.get_status()

    self.assertEqual(
      status.observations,
      1
    )

    self.assertEqual(
      status.cache_hits,
      1
    )

  def test_capture_failure_recovery(self):
    self.manager.set_mode("on_demand")

    self.capture.side_effect = (
      ScreenError("Test failure")
    )

    with self.assertRaises(ScreenError):
      self.manager.observe()

    self.assertFalse(
      self.manager.lock.locked()
    )

    self.capture.side_effect = (
      lambda **kwargs: self.make_frame()
    )

    self.manager.observe()


if __name__ == "__main__":
  unittest.main()