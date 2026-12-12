import unittest

from types import SimpleNamespace

from vision.geometry import *

from vision.exceptions import (
  CoordinateMappingError
)


class GeometryTests(unittest.TestCase):
  def setUp(self):
    self.bounds = Rectangle(
      1920, 0, 1280, 720
    )

    self.monitor = MonitorGeometry(
      1, self.bounds
    )

    self.geometry = StreamGeometry(
      node_id=10,
      session_handle="session",
      desktop_bounds=self.bounds,
      image_width=1920,
      image_height=1080,
      monitor_index=1
    )

    self.frame = SimpleNamespace(
      node_id=10,
      session_handle="session",

      source_width=1920,
      source_height=1080,

      width=1280,
      height=720,

      origin_x=0,
      origin_y=0,

      region_width=1920,
      region_height=1080
    )

  def test_rectangle(self):
    self.assertEqual(
      self.bounds.right,
      3200
    )

  def test_contains(self):
    self.assertTrue(
      self.bounds.contains(2000, 100)
    )

    self.assertFalse(
      self.bounds.contains(3200, 100)
    )

  def test_invalid_rectangle(self):
    with self.assertRaises(ValueError):
      Rectangle(0, 0, -100, 100)

  def test_display_scaling(self):
    self.assertEqual(
      self.geometry.scale_x,
      1.5
    )

    self.assertEqual(
      self.geometry.scale_y,
      1.5
    )

  def test_processed_to_original(self):
    self.assertEqual(
      processed_to_original(
        self.frame,
        640,
        360
      ),
      (960, 540)
    )

  def test_original_to_desktop(self):
    self.assertEqual(
      original_to_desktop(
        self.geometry,
        960,
        540
      ),
      (2560, 360)
    )

  def test_desktop_to_original(self):
    self.assertEqual(
      desktop_to_original(
        self.geometry,
        2560,
        360
      ),
      (960, 540)
    )

  def test_complete_mapping(self):
    self.assertEqual(
      processed_to_desktop(
        self.frame,
        self.geometry,
        640,
        360
      ),
      (2560, 360)
    )

  def test_invalid_point(self):
    with self.assertRaises(
      CoordinateMappingError
    ):
      processed_to_original(
        self.frame,
        1280,
        720
      )

  def test_negative_coordinates(self):
    bounds = Rectangle(
      -1280, 0, 1280, 720
    )

    self.assertTrue(
      bounds.contains(-500, 100)
    )

  def test_session_mismatch(self):
    self.frame.session_handle = "old"

    with self.assertRaises(
      CoordinateMappingError
    ):
      processed_to_desktop(
        self.frame,
        self.geometry,
        100,
        100
      )

  def test_stream_mismatch(self):
    self.frame.node_id = 99

    with self.assertRaises(
      CoordinateMappingError
    ):
      processed_to_desktop(
        self.frame,
        self.geometry,
        100,
        100
      )

  def test_crop_mapping(self):
    self.frame.origin_x = 100
    self.frame.origin_y = 200

    self.frame.region_width = 800
    self.frame.region_height = 400

    self.frame.width = 400
    self.frame.height = 200

    self.assertEqual(
      processed_to_original(
        self.frame,
        200,
        100
      ),
      (500, 400)
    )

  def test_monitor_matching(self):
    stream = {
      "source_type": 1,
      "position": [1920, 0],
      "size": [1280, 720]
    }

    result = resolve_stream_monitor(
      stream,
      [self.monitor]
    )

    self.assertEqual(result.index, 1)

  def test_window_mapping_rejected(self):
    stream = {
      "source_type": 2
    }

    with self.assertRaises(
      CoordinateMappingError
    ):
      resolve_stream_monitor(
        stream,
        [self.monitor]
      )

  def test_ambiguous_monitors(self):
    stream = {
      "source_type": 1,
      "position": [1920, 0],
      "size": [1280, 720]
    }

    another = MonitorGeometry(
      2,
      self.bounds
    )

    with self.assertRaises(
      CoordinateMappingError
    ):
      resolve_stream_monitor(
        stream,
        [self.monitor, another]
      )


if __name__ == "__main__":
  unittest.main()