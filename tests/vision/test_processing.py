import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
from PIL import Image
from vision import processing as p


def frame(color='black', id='1', session='s', size=(200, 100)):
  return SimpleNamespace(image=Image.new('RGB', size, color), frame_id=id, node_id=1, session_handle=session)


class ProcessingTests(unittest.TestCase):
  def test_resize(self):
    image = frame(size=(1920, 1080)).image
    self.assertEqual(p.resize_frame(image, 1280).size, (1280, 720))
    self.assertEqual(image.size, (1920, 1080))

  def test_no_upscale(self):
    self.assertEqual(p.resize_frame(frame().image, 1280).size, (200, 100))

  def test_height_limit(self):
    self.assertEqual(p.resize_frame(frame().image, 1280, 50).size, (100, 50))

  def test_crop(self):
    self.assertEqual(p.crop_frame(frame().image, 10, 20, 30, 40).size, (30, 40))

  def test_invalid_crop(self):
    with self.assertRaises(ValueError):
      p.crop_frame(frame().image, 190, 0, 20, 20)

  def test_convert(self):
    self.assertEqual(p.convert_frame(frame().image, 'L').mode, 'L')

  def test_jpeg(self):
    with Image.open(BytesIO(p.encode_frame(frame().image))) as image:
      self.assertEqual(image.format, 'JPEG')
      self.assertEqual(image.size, (200, 100))

  def test_png(self):
    with Image.open(BytesIO(p.encode_frame(frame().image, 'PNG'))) as image:
      self.assertEqual(image.format, 'PNG')

  def test_invalid_quality(self):
    with self.assertRaises(ValueError):
      p.encode_frame(frame().image, quality=101)

  def test_duplicate(self):
    self.assertTrue(p.is_duplicate_frame(frame().image, frame().image))

  def test_difference(self):
    self.assertEqual(p.compare_frames(frame().image, frame('white').image), 1.0)

  def test_small_change(self):
    a = frame().image
    b = a.copy()
    b.putpixel((0, 0), (255, 255, 255))
    self.assertFalse(p.is_duplicate_frame(a, b))
    self.assertFalse(p.detect_screen_change(a, b))

  def test_dimension_change(self):
    self.assertTrue(p.detect_screen_change(frame().image, frame(size=(20, 20)).image))

  def test_processed_metadata(self):
    result = p.process_frame(frame(), max_width=50, region=(10, 20, 100, 60))
    self.assertEqual((result.width, result.height), (50, 30))
    self.assertEqual((result.origin_x, result.origin_y), (10, 20))
    self.assertEqual((result.region_width, result.region_height), (100, 60))
    self.assertEqual(result.metadata()['encoded_bytes'], len(result.data))
    self.assertNotIn('data', result.metadata())

  def test_adaptive_selection(self):
    selector = p.AdaptiveFrameSelector(fps=1, refresh_interval=5)
    with patch.object(p.time, 'monotonic', side_effect=[0, .5, 1, 2, 7]):
      self.assertTrue(selector.select(frame()))
      self.assertFalse(selector.select(frame('white', '2')))
      self.assertFalse(selector.select(frame(id='3')))
      self.assertTrue(selector.select(frame('white', '4')))
      self.assertTrue(selector.select(frame('white', '5')))
    self.assertEqual(selector.status()['selected'], 3)

  def test_session_change(self):
    selector = p.AdaptiveFrameSelector()
    self.assertTrue(selector.select(frame()))
    self.assertTrue(selector.select(frame(session='new')))
    selector.reset()
    self.assertIsNone(selector.previous)

  def test_force_rate_limit(self):
    selector = p.AdaptiveFrameSelector()
    with patch.object(p.time, 'monotonic', side_effect=[0, .5, 1]):
      self.assertTrue(selector.select(frame()))
      self.assertFalse(selector.select(frame(id='2'), force=True))
      self.assertTrue(selector.select(frame(id='3'), force=True))


if __name__ == '__main__':
  unittest.main()
