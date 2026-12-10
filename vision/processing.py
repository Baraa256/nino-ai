"""Pure image processing and bounded visual frame selection."""
import math
import time
from dataclasses import dataclass
from io import BytesIO

import numpy as np
from PIL import Image

from .config import (
  DEFAULT_IMAGE_WIDTH, DEFAULT_JPEG_QUALITY,
  DEFAULT_TRANSMISSION_FPS, FRAME_CHANGE_THRESHOLD,
  FRAME_REFRESH_INTERVAL
)


def _image(image):
  if not isinstance(image, Image.Image):
    raise ValueError('Expected a Pillow image')
  return image


def _integer(value, name, minimum=1):
  if type(value) is not int or value < minimum:
    raise ValueError(f'Invalid {name}')


def _number(value, name, minimum, maximum):
  if type(value) not in (int, float) or not math.isfinite(value) or not minimum <= value <= maximum:
    raise ValueError(f'Invalid {name}')


def resize_frame(image, max_width=DEFAULT_IMAGE_WIDTH, max_height=None):
  image = _image(image)
  _integer(max_width, 'maximum width')
  if max_height is not None:
    _integer(max_height, 'maximum height')
  scale = min(1.0, max_width / image.width, max_height / image.height if max_height else 1.0)
  size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
  return image.resize(size, Image.Resampling.LANCZOS) if size != image.size else image.copy()


def crop_frame(image, x, y, width, height):
  image = _image(image)
  for value, name, minimum in ((x, 'x', 0), (y, 'y', 0), (width, 'width', 1), (height, 'height', 1)):
    _integer(value, name, minimum)
  if x + width > image.width or y + height > image.height:
    raise ValueError('Crop exceeds image bounds')
  return image.crop((x, y, x + width, y + height))


def convert_frame(image, mode='RGB'):
  if mode not in ('RGB', 'L', 'RGBA'):
    raise ValueError('Unsupported image mode')
  return _image(image).convert(mode)


def encode_frame(image, image_format='JPEG', quality=DEFAULT_JPEG_QUALITY):
  image = _image(image)
  if image_format not in ('JPEG', 'PNG'):
    raise ValueError('Unsupported image format')
  _integer(quality, 'quality')
  if quality > 100:
    raise ValueError('Quality must be between 1 and 100')
  with BytesIO() as output:
    if image_format == 'JPEG':
      image.convert('RGB').save(output, format='JPEG', quality=quality)
    else:
      image.save(output, format='PNG')
    return output.getvalue()


def compare_frames(before, after):
  before, after = _image(before), _image(after)
  if before.size != after.size:
    raise ValueError('Frame dimensions differ')
  # Full resolution comparison: preserve small UI changes and avoid uint8 wraparound.
  a = np.asarray(before.convert('RGB'), dtype=np.uint8)
  b = np.asarray(after.convert('RGB'), dtype=np.uint8)
  delta = np.abs(a.astype(np.int16) - b.astype(np.int16))
  return float(delta.mean() / 255.0)


def is_duplicate_frame(before, after):
  return _image(before).size == _image(after).size and compare_frames(before, after) == 0.0


def detect_screen_change(before, after, threshold=FRAME_CHANGE_THRESHOLD):
  _number(threshold, 'change threshold', 0.000001, 1.0)
  if _image(before).size != _image(after).size:
    return True
  return compare_frames(before, after) >= threshold


@dataclass(frozen=True)
class ProcessedFrame:
  frame_id: str
  node_id: int
  session_handle: str
  source_width: int
  source_height: int
  width: int
  height: int
  origin_x: int
  origin_y: int
  region_width: int
  region_height: int
  mime_type: str
  data: bytes

  def metadata(self):
    return {key: value for key, value in vars(self).items() if key not in ('data', 'session_handle')} | {'encoded_bytes': len(self.data)}


def process_frame(frame, max_width=DEFAULT_IMAGE_WIDTH, quality=DEFAULT_JPEG_QUALITY, region=None, max_height=None):
  image = _image(frame.image)
  x, y, width, height = 0, 0, image.width, image.height
  
  if region is not None:
    if not isinstance(region, (list, tuple)) or len(region) != 4:
      raise ValueError('Region must contain x, y, width, height')
    x, y, width, height = region
    image = crop_frame(image, x, y, width, height)
  
  resized = resize_frame(image, max_width, max_height)
  
  return ProcessedFrame(
    frame.frame_id, frame.node_id, frame.session_handle,
    frame.image.width, frame.image.height, resized.width, resized.height,
    x, y, width, height, 'image/jpeg', encode_frame(resized, quality=quality)
  )


class AdaptiveFrameSelector:
  """One consumer's state. Use serially and reset when sharing stops."""
  def __init__(self, fps=DEFAULT_TRANSMISSION_FPS, threshold=FRAME_CHANGE_THRESHOLD, refresh_interval=FRAME_REFRESH_INTERVAL):
    _number(fps, 'transmission FPS', 0.1, 30)
    _number(threshold, 'change threshold', 0.000001, 1.0)
    _number(refresh_interval, 'refresh interval', 0.1, 3600)
    
    self.period = 1 / fps
    self.threshold = threshold
    self.refresh_interval = refresh_interval
    self.reset()

  def reset(self):
    self.previous = None
    self.source = None
    self.last_selected_at = None
    self.last_frame_id = None
    self.selected = 0
    self.skipped = 0

  def select(self, frame, *, force=False):
    image = _image(frame.image)
    now = time.monotonic()
    source = (frame.session_handle, frame.node_id, image.size)
    
    if source != self.source:
      self.reset()
      self.source = source
    
    elapsed = None if self.last_selected_at is None else now - self.last_selected_at
    
    if elapsed is not None and elapsed < self.period:
      self.skipped += 1
      return False
    
    if self.previous is not None and not force:
      if frame.frame_id == self.last_frame_id or (elapsed < self.refresh_interval and not detect_screen_change(self.previous, image, self.threshold)):
        self.skipped += 1
        return False
    
    self.previous = image.convert('RGB')
    self.last_selected_at = now
    self.last_frame_id = frame.frame_id
    self.selected += 1
    return True

  def status(self):
    return {'selected': self.selected, 'skipped': self.skipped, 'last_frame_id': self.last_frame_id}
