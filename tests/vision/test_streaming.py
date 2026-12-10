import asyncio
import unittest
from types import SimpleNamespace

from vision.exceptions import ScreenSessionError, ScreenTimeoutError
from vision.streaming import ScreenStreamer, validate_stream_fps


class FakeCapture:
  def __init__(self):
    self.capture_lock = asyncio.Lock()
    self.pipeline_node_id = None
    self.count = 0
    self.fail = None

  async def capture(self, node_id=None, timeout=5):
    async with self.capture_lock:
      await asyncio.sleep(0)
      if self.fail is not None:
        raise self.fail
      self.count += 1
      return SimpleNamespace(frame_id=str(self.count))


class FakeSession:
  def __init__(self):
    self.active = True
    self.session_handle = "session-1"
    self.capture_backend = FakeCapture()

  def require_active_session(self):
    if not self.active:
      raise ScreenSessionError("Screen sharing is not active")

  def select_stream(self, node_id):
    self.require_active_session()
    if node_id is not None and (type(node_id) is not int or node_id != 7):
      raise ScreenSessionError("Unauthorized stream")
    return {"node_id": 7}


class StreamingTests(unittest.IsolatedAsyncioTestCase):
  async def asyncSetUp(self):
    self.session = FakeSession()
    self.streamer = ScreenStreamer(self.session)

  async def asyncTearDown(self):
    await self.streamer.stop()

  async def wait_until(self, condition):
    async with asyncio.timeout(2):
      while not condition():
        await asyncio.sleep(0.01)

  def test_invalid_fps(self):
    for value in (0, -1, 31, True, None, "5", float("nan"), float("inf")):
      with self.subTest(value=value), self.assertRaises(ValueError):
        validate_stream_fps(value)

  async def test_unauthorized(self):
    self.session.active = False
    with self.assertRaises(ScreenSessionError):
      await self.streamer.start()

  async def test_invalid_node(self):
    with self.assertRaises(ScreenSessionError):
      await self.streamer.start(node_id=999)

  async def test_pipeline_conflict(self):
    self.session.capture_backend.pipeline_node_id = 8
    with self.assertRaises(ScreenSessionError):
      await self.streamer.start()

  async def test_capture_and_stop(self):
    await self.streamer.start(fps=20)
    await self.wait_until(lambda: self.streamer.frame_count >= 3)
    status = await self.streamer.stop()
    self.assertFalse(status["running"])
    count = self.session.capture_backend.count
    await asyncio.sleep(0.1)
    self.assertEqual(self.session.capture_backend.count, count)

  async def test_pause_resume(self):
    await self.streamer.start(fps=20)
    await self.wait_until(lambda: self.streamer.frame_count >= 1)
    await self.streamer.pause()
    count = self.session.capture_backend.count
    await asyncio.sleep(0.15)
    self.assertEqual(self.session.capture_backend.count, count)
    await self.streamer.resume()
    await self.wait_until(lambda: self.session.capture_backend.count > count)

  async def test_repeated_start(self):
    await self.streamer.start(fps=10)
    task = self.streamer.task
    await self.streamer.start(fps=10)
    self.assertIs(self.streamer.task, task)
    with self.assertRaises(ScreenSessionError):
      await self.streamer.start(fps=20)

  async def test_revocation_hook(self):
    await self.streamer.start(fps=20)
    await self.wait_until(lambda: self.streamer.frame_count >= 1)
    self.session.active = False
    task = self.streamer.cancel_now()
    await asyncio.gather(task, return_exceptions=True)
    self.assertFalse(self.streamer.status()["running"])
    self.assertIsNone(self.streamer.last_frame_id)

  async def test_capture_failure(self):
    self.session.capture_backend.fail = RuntimeError("backend failed")
    await self.streamer.start(fps=20)
    await self.wait_until(lambda: not self.streamer.status()["running"])
    self.assertIn("backend failed", self.streamer.last_error)

  async def test_repeated_timeouts(self):
    self.session.capture_backend.fail = ScreenTimeoutError("timeout")
    await self.streamer.start(fps=20)
    await self.wait_until(lambda: not self.streamer.status()["running"])
    self.assertEqual(self.streamer.timeouts, 3)

  async def test_restart(self):
    await self.streamer.start(fps=20)
    await self.wait_until(lambda: self.streamer.frame_count >= 1)
    await self.streamer.stop()
    await self.streamer.start(fps=10)
    self.assertTrue(self.streamer.status()["running"])
    self.assertEqual(self.streamer.frame_count, 0)
