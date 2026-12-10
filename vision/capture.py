"""Authorized PipeWire frame capture."""

import asyncio
import math
import time
import uuid
import gi
from PIL import Image

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gst, GstVideo

from .config import (
  CAPTURE_POLL_INTERVAL,
  CAPTURE_START_TIMEOUT,
  CAPTURE_TIMEOUT,
)
from .exceptions import (
  ScreenBackendError,
  ScreenCaptureError,
  ScreenSessionError,
  ScreenTimeoutError,
)
from .models import ScreenFrame

Gst.init(None)


def validate_capture_timeout(timeout):
  if type(timeout) not in (int, float):
    raise ValueError("Invalid capture timeout")

  if not math.isfinite(timeout):
    raise ValueError("Invalid capture timeout")

  if not 0.1 <= timeout <= 30:
    raise ValueError(
      "Capture timeout must be between "
      "0.1 and 30 seconds"
    )


class ScreenCapture:
  def __init__(self, session):
    self.session = session
    self.appsink = None
    self.capture_lock = None
    self.latest_frame = None
    self.pipeline = None
    self.pipeline_node_id = None

  def close_capture_pipeline(self):
    pipeline = self.pipeline

    self.pipeline = None
    self.appsink = None
    self.pipeline_node_id = None

    self.latest_frame = None

    if pipeline is not None:
      pipeline.set_state(Gst.State.NULL)

  def create_capture_pipeline(self, node_id):
    self.session.require_active_session()

    self.session.select_stream(node_id)

    if self.pipeline is not None:
      if self.pipeline_node_id == node_id:
        return

      raise ScreenSessionError(
        "Another capture stream is already selected"
      )

    pipeline = Gst.parse_launch(
      "pipewiresrc name=screen_source "
      "! videoconvert "
      "! video/x-raw,format=RGB "
      "! appsink name=screen_sink "
      "max-buffers=1 drop=true "
      "sync=false wait-on-eos=false"
    )

    source = pipeline.get_by_name(
      "screen_source"
    )

    sink = pipeline.get_by_name(
      "screen_sink"
    )

    if source is None or sink is None:
      pipeline.set_state(Gst.State.NULL)

      raise ScreenBackendError(
        "Failed to create capture elements"
      )

    source.set_property(
      "fd",
      self.session.pipewire_fd
    )

    source.set_property(
      "path",
      str(node_id)
    )

    self.pipeline = pipeline
    self.appsink = sink
    self.pipeline_node_id = node_id

    try:
      result = pipeline.set_state(
        Gst.State.PLAYING
      )

      if result == Gst.StateChangeReturn.FAILURE:
        raise ScreenBackendError(
          "Failed to start capture pipeline"
        )

    except Exception:
      self.close_capture_pipeline()
      raise

  def check_pipeline_errors(self):
    if self.pipeline is None:
      raise ScreenBackendError(
        "Capture pipeline is unavailable"
      )

    bus = self.pipeline.get_bus()

    message = bus.pop_filtered(
      Gst.MessageType.ERROR
      | Gst.MessageType.EOS
    )

    if message is None:
      return

    if message.type == Gst.MessageType.ERROR:
      error, debug = message.parse_error()

      raise ScreenBackendError(
        f"GStreamer error: {error.message}"
      )

    if message.type == Gst.MessageType.EOS:
      raise ScreenCaptureError(
        "Screen stream ended"
      )

  async def pull_sample(
    self,
    timeout=CAPTURE_TIMEOUT
  ):
    validate_capture_timeout(timeout)

    deadline = time.monotonic() + timeout

    session_handle = self.session.session_handle

    while True:
      self.session.require_active_session()

      if session_handle != self.session.session_handle:
        raise ScreenSessionError(
          "Screen session changed"
        )

      self.check_pipeline_errors()

      sample = self.appsink.emit(
        "try-pull-sample",
        0
      )

      if sample is not None:
        return sample

      remaining = deadline - time.monotonic()

      if remaining <= 0:
        raise ScreenTimeoutError(
          "Timed out waiting for a screen frame"
        )

      await asyncio.sleep(
        min(CAPTURE_POLL_INTERVAL, remaining)
      )

  def sample_to_image(self, sample):
    caps = sample.get_caps()
    buffer = sample.get_buffer()

    if caps is None or buffer is None:
      raise ScreenCaptureError(
        "Invalid GStreamer sample"
      )

    structure = caps.get_structure(0)

    if structure.get_string("format") != "RGB":
      raise ScreenCaptureError(
        "Unexpected pixel format"
      )

    info = GstVideo.VideoInfo.new_from_caps(
      caps
    )

    if info is None:
      raise ScreenCaptureError(
        "Invalid video information"
      )

    width = info.width
    height = info.height

    stride = info.stride[0]
    offset = info.offset[0]

    meta = GstVideo.buffer_get_video_meta(
      buffer
    )

    if meta is not None:
      stride = meta.stride[0]
      offset = meta.offset[0]

    if width <= 0 or height <= 0:
      raise ScreenCaptureError(
        "Invalid frame dimensions"
      )

    if stride < width * 3 or offset < 0:
      raise ScreenCaptureError(
        "Invalid frame memory layout"
      )

    success, map_info = buffer.map(
      Gst.MapFlags.READ
    )

    if not success:
      raise ScreenCaptureError(
        "Failed to map video buffer"
      )

    try:
      data = bytes(map_info.data)

      required_size = (
        offset
        + (height - 1) * stride
        + width * 3
      )

      if len(data) < required_size:
        raise ScreenCaptureError(
          "Incomplete video buffer"
        )

      rows = []

      for y in range(height):
        start = offset + y * stride

        rows.append(
          data[start:start + width * 3]
        )

      image = Image.frombytes(
        "RGB",
        (width, height),
        b"".join(rows)
      )

      return image

    finally:
      buffer.unmap(map_info)

  def create_screen_frame(
    self,
    image,
    node_id
  ):
    self.session.require_active_session()

    return ScreenFrame(
      frame_id=uuid.uuid4().hex,
      node_id=node_id,
      session_handle=self.session.session_handle,
      timestamp=time.time(),
      monotonic_timestamp=time.monotonic(),
      width=image.width,
      height=image.height,
      image=image
    )

  async def capture(
    self,
    node_id=None,
    timeout=CAPTURE_TIMEOUT
  ):
    validate_capture_timeout(timeout)

    async with self.capture_lock:
      self.session.require_active_session()

      stream = self.session.select_stream(
        node_id
      )

      selected_node = stream["node_id"]

      session_handle = self.session.session_handle

      initializing = self.pipeline is None

      try:
        self.create_capture_pipeline(
          selected_node
        )

        sample = await self.pull_sample(
          timeout=(
            max(timeout, CAPTURE_START_TIMEOUT)
            if initializing
            else timeout
          )
        )

        self.session.require_active_session()

        if self.session.session_handle != session_handle:
          raise ScreenSessionError(
            "Screen session changed during capture"
          )

        image = self.sample_to_image(
          sample
        )

        frame = self.create_screen_frame(
          image,
          selected_node
        )

        self.latest_frame = frame

        return frame.copy()

      except ScreenTimeoutError:
        raise

      except Exception:
        self.close_capture_pipeline()
        raise

  async def get_cached_frame(self):
    self.session.require_active_session()

    if self.latest_frame is None:
      raise ScreenCaptureError(
        "No screen frame has been captured"
      )

    if (
      self.latest_frame.session_handle
      != self.session.session_handle
    ):
      raise ScreenCaptureError(
        "Cached frame belongs to an old session"
      )

    return self.latest_frame.copy()
