"""Continuous capture on the owning ScreenSession event loop."""
import asyncio
import math
import time

from .config import CAPTURE_TIMEOUT, DEFAULT_CAPTURE_FPS
from .exceptions import ScreenSessionError, ScreenTimeoutError


def validate_stream_fps(fps):
  if type(fps) not in (int, float) or not math.isfinite(fps) or not 1 <= fps <= 30:
    raise ValueError("Streaming FPS must be between 1 and 30")


class ScreenStreamer:
  def __init__(self, session):
    self.session = session
    self.task = None
    self.paused = False
    self.fps = DEFAULT_CAPTURE_FPS
    self.node_id = None
    self.frame_count = 0
    self.missed_intervals = 0
    self.timeouts = 0
    self.started_at = None
    self.ended_at = None
    self.last_error = None
    self.last_frame_id = None

  def status(self):
    running = self.task is not None and not self.task.done()
    elapsed = 0.0 if self.started_at is None else max(
      0.0, (self.ended_at if self.ended_at is not None else time.monotonic()) - self.started_at
    )
    return {
      "running": running,
      "paused": running and self.paused,
      "fps": self.fps,
      "node_id": self.node_id,
      "frame_count": self.frame_count,
      "missed_intervals": self.missed_intervals,
      "timeouts": self.timeouts,
      "elapsed_seconds": round(elapsed, 3),
      "average_fps": round(self.frame_count / elapsed, 2) if elapsed else 0.0,
      "last_frame_id": self.last_frame_id,
      "last_error": self.last_error
    }

  async def start(self, fps=DEFAULT_CAPTURE_FPS, node_id=None):
    validate_stream_fps(fps)
    stream = self.session.select_stream(node_id)
    selected = stream["node_id"]
    backend = self.session.capture_backend
    if backend.pipeline_node_id is not None and backend.pipeline_node_id != selected:
      raise ScreenSessionError("Another capture stream is already selected")
    if self.task is not None and not self.task.done():
      if self.node_id == selected and self.fps == fps:
        return self.status()
      raise ScreenSessionError("Stop streaming before changing stream or FPS")
    self.fps = fps
    self.node_id = selected
    self.paused = False
    self.frame_count = 0
    self.missed_intervals = 0
    self.timeouts = 0
    self.started_at = time.monotonic()
    self.ended_at = None
    self.last_error = None
    self.last_frame_id = None
    self.task = asyncio.create_task(self._run(self.session.session_handle))
    return self.status()

  async def _run(self, session_handle):
    current_task = asyncio.current_task()
    period = 1.0 / self.fps
    consecutive_timeouts = 0
    try:
      while True:
        self.session.require_active_session()
        if self.session.session_handle != session_handle:
          raise ScreenSessionError("Screen session changed")
        if self.paused:
          await asyncio.sleep(min(period, 0.1))
          continue
        started = time.monotonic()
        try:
          frame = await self.session.capture_backend.capture(
            node_id=self.node_id, timeout=CAPTURE_TIMEOUT
          )
        except ScreenTimeoutError:
          self.timeouts += 1
          consecutive_timeouts += 1
          if consecutive_timeouts >= 3:
            raise
        else:
          consecutive_timeouts = 0
          if self.task is current_task and not self.paused:
            self.frame_count += 1
            self.last_frame_id = frame.frame_id
        elapsed = time.monotonic() - started
        self.missed_intervals += max(0, math.ceil(elapsed / period) - 1)
        await asyncio.sleep(max(0.0, period - elapsed))
    except asyncio.CancelledError:
      raise
    except Exception as error:
      if self.task is current_task:
        self.last_error = f"{type(error).__name__}: {error}"
    finally:
      if self.task is current_task:
        self.task = None
        self.paused = False
        self.ended_at = time.monotonic()

  def cancel_now(self):
    """Called synchronously before session resources are released."""
    task = self.task
    self.task = None
    self.paused = False
    self.last_frame_id = None
    if task is not None:
      self.ended_at = time.monotonic()
      task.cancel()
    return task

  async def stop(self):
    task = self.cancel_now()
    if task is not None:
      await asyncio.gather(task, return_exceptions=True)
    return self.status()

  async def pause(self):
    if self.task is None or self.task.done():
      raise ScreenSessionError("Screen streaming is not running")
    self.paused = True
    # Drain any in-flight capture before acknowledging pause.
    async with self.session.capture_backend.capture_lock:
      pass
    return self.status()

  async def resume(self):
    self.session.require_active_session()
    if self.task is None or self.task.done():
      raise ScreenSessionError("Screen streaming is not running")
    self.paused = False
    return self.status()

  async def get_status(self):
    return self.status()
