"""Shared vision data models."""

from dataclasses import dataclass
from datetime import datetime, timezone
from PIL import Image


@dataclass
class ScreenFrame:
  frame_id: str
  node_id: int
  session_handle: str

  timestamp: float
  monotonic_timestamp: float

  width: int
  height: int

  image: Image.Image

  def metadata(self):
    return {
      "frame_id": self.frame_id,
      "node_id": self.node_id,

      "timestamp": self.timestamp,

      "captured_at": datetime.fromtimestamp(
        self.timestamp,
        tz=timezone.utc
      ).isoformat(),

      "width": self.width,
      "height": self.height
    }

  def copy(self):
    return ScreenFrame(
      frame_id=self.frame_id,
      node_id=self.node_id,
      session_handle=self.session_handle,

      timestamp=self.timestamp,
      monotonic_timestamp=self.monotonic_timestamp,

      width=self.width,
      height=self.height,

      image=self.image.copy()
    )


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


@dataclass(frozen=True)
class Rectangle:
  x: int
  y: int

  width: int
  height: int

  def __post_init__(self):
    values = (
      self.x,
      self.y,
      self.width,
      self.height
    )

    if any(type(v) is not int for v in values):
      raise ValueError(
        "Rectangle values must be integers"
      )

    if self.width <= 0 or self.height <= 0:
      raise ValueError(
        "Invalid rectangle dimensions"
      )

  @property
  def right(self):
    return self.x + self.width

  @property
  def bottom(self):
    return self.y + self.height

  def contains(self, x, y):
    return (
      self.x <= x < self.right
      and self.y <= y < self.bottom
    )

  def metadata(self):
    return {
      "x": self.x,
      "y": self.y,
      "width": self.width,
      "height": self.height
    }


@dataclass(frozen=True)
class MonitorGeometry:
  index: int
  bounds: Rectangle

  primary: bool = False

  def metadata(self):
    return {
      "index": self.index,
      **self.bounds.metadata(),
      "primary": self.primary
    }


@dataclass(frozen=True)
class StreamGeometry:
  node_id: int
  session_handle: str

  desktop_bounds: Rectangle

  image_width: int
  image_height: int

  monitor_index: int

  @property
  def scale_x(self):
    return (
      self.image_width
      / self.desktop_bounds.width
    )

  @property
  def scale_y(self):
    return (
      self.image_height
      / self.desktop_bounds.height
    )

  def metadata(self):
    return {
      "node_id": self.node_id,

      "monitor_index": self.monitor_index,

      "desktop_bounds": (
        self.desktop_bounds.metadata()
      ),

      "image_width": self.image_width,
      "image_height": self.image_height,

      "scale_x": self.scale_x,
      "scale_y": self.scale_y
    }
