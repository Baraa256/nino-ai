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
