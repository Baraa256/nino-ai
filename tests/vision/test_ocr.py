import subprocess
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
from vision.ocr import OCREngine, find_text, parse_tsv, prepare_ocr_image, run_tesseract
from vision.models import Rectangle
from vision.exceptions import OCRError, OCRBusyError, OCRTimeoutError

HEADER = 'level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n'
TSV = HEADER + '5\t1\t1\t1\t1\t1\t2\t3\t20\t10\t95\tHello\n5\t1\t1\t1\t1\t2\t25\t3\t30\t10\t90\tWorld\n'


class OCRTests(unittest.TestCase):
  def setUp(self):
    self.engine = OCREngine()
    self.frame = SimpleNamespace(frame_id='a', node_id=1, session_handle='session',
                                 monotonic_timestamp=time.monotonic(), image=Image.new('RGB', (100, 100), 'white'))

  def test_crop(self):
    image, bounds = prepare_ocr_image(self.frame.image, (10, 20, 60, 40))
    self.assertEqual(image.size, (60, 40))
    self.assertEqual(image.mode, 'L')
    self.assertEqual(bounds.x, 10)

  def test_invalid_crop(self):
    with self.assertRaises(ValueError):
      prepare_ocr_image(self.frame.image, (90, 0, 20, 20))

  def test_offsets(self):
    words = parse_tsv(TSV, Rectangle(10, 20, 60, 40), 50)
    self.assertEqual(words[0].bounds, Rectangle(12, 23, 20, 10))

  def test_confidence(self):
    self.assertEqual(len(parse_tsv(TSV, Rectangle(0, 0, 100, 100), 92)), 1)

  def test_bad_output(self):
    with self.assertRaises(OCRError):
      parse_tsv('bad', Rectangle(0, 0, 100, 100), 50)

  @patch('vision.ocr.run_tesseract', return_value=TSV)
  def test_text_and_phrase(self, run):
    result = self.engine.recognize(self.frame)
    self.assertEqual(result.text, 'Hello World')
    match, = find_text(result, 'hello world')
    self.assertEqual(match.bounds, Rectangle(2, 3, 53, 10))
    self.assertEqual(find_text(result, 'missing'), ())

  @patch('vision.ocr.run_tesseract', return_value=TSV)
  def test_cache_rebinds_frame(self, run):
    self.engine.recognize(self.frame)
    self.frame.frame_id = 'b'
    result = self.engine.recognize(self.frame)
    self.assertTrue(result.cached)
    self.assertEqual(result.frame_id, 'b')
    self.assertEqual(run.call_count, 1)

  @patch('vision.ocr.run_tesseract', return_value=TSV)
  def test_pixel_change(self, run):
    self.engine.recognize(self.frame)
    self.frame.image.putpixel((0, 0), (0, 0, 0))
    self.assertFalse(self.engine.recognize(self.frame).cached)
    self.assertEqual(run.call_count, 2)

  @patch('vision.ocr.run_tesseract', return_value=TSV)
  def test_session_change(self, run):
    self.engine.recognize(self.frame)
    self.frame.session_handle = 'new'
    self.assertFalse(self.engine.recognize(self.frame).cached)

  @patch('vision.ocr.run_tesseract', return_value=TSV)
  def test_reset(self, run):
    self.engine.recognize(self.frame)
    self.engine.reset()
    self.assertFalse(self.engine.recognize(self.frame).cached)

  def test_busy(self):
    self.engine._job.acquire()
    try:
      with self.assertRaises(OCRBusyError):
        self.engine.recognize(self.frame)
    finally:
      self.engine._job.release()

  @patch('vision.ocr.subprocess.run', side_effect=subprocess.TimeoutExpired('tesseract', 1))
  def test_timeout(self, run):
    with self.assertRaises(OCRTimeoutError):
      run_tesseract(self.frame.image, 'eng', 11, 1)

  def test_invalid_language(self):
    with self.assertRaises(ValueError):
      self.engine.recognize(self.frame, language='unknown')

  @patch('vision.ocr.run_tesseract', return_value=TSV)
  def test_cache_bound(self, run):
    from vision.config import OCR_CACHE_SIZE
    for i in range(OCR_CACHE_SIZE+2):
      self.frame.image.putpixel((0, 0), (i, i, i))
      self.engine.recognize(self.frame)
    self.assertLessEqual(len(self.engine._cache), OCR_CACHE_SIZE)


if __name__ == '__main__':
  unittest.main()
