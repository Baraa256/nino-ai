import os
import uuid
import asyncio
import atexit
import threading
import copy
import gi
import time
import math

from dataclasses import dataclass
from pathlib import Path
from datetime import datetime, timezone
from PIL import Image

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")

from gi.repository import Gst, GstVideo

from dbus_next import Message, MessageType, Variant
from dbus_next.aio import MessageBus


PORTAL_DEST = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"

SCREENCAST_INTERFACE = "org.freedesktop.portal.ScreenCast"
REQUEST_INTERFACE = "org.freedesktop.portal.Request"
SESSION_INTERFACE = "org.freedesktop.portal.Session"

SOURCE_MONITOR = 1
SOURCE_WINDOW = 2
SOURCE_VIRTUAL = 4

CURSOR_HIDDEN = 1
CURSOR_EMBEDDED = 2
CURSOR_METADATA = 4

REQUEST_TIMEOUT = 120
CAPTURE_TIMEOUT = 5

DEFAULT_CAPTURE_FPS = 5
DEFAULT_TRANSMISSION_FPS = 1

DEFAULT_IMAGE_WIDTH = 1280
DEFAULT_JPEG_QUALITY = 80

DBUS_DEST = "org.freedesktop.DBus"
DBUS_PATH = "/org/freedesktop/DBus"
DBUS_INTERFACE = "org.freedesktop.DBus"

PROPERTIES_INTERFACE = "org.freedesktop.DBus.Properties"

DBUS_TIMEOUT = 5
SESSION_START_TIMEOUT = 420
SESSION_STOP_TIMEOUT = 15

CAPTURE_START_TIMEOUT = 10
CAPTURE_POLL_INTERVAL = 0.1

SCREENSHOT_FORMATS = {
  ".png": "PNG",
  ".jpg": "JPEG",
  ".jpeg": "JPEG"
}

Gst.init(None)

# Errors Handling.
class ScreenError(RuntimeError):
  pass


class ScreenPermissionError(ScreenError):
  pass


class ScreenSessionError(ScreenError):
  pass


class ScreenCaptureError(ScreenError):
  pass


class ScreenTimeoutError(ScreenError):
  pass


class ScreenBackendError(ScreenError):
  pass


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


class ScreenSession:
  def __init__(self):
    self.loop = None
    self.thread = None

    self.bus = None
    self.portal_owner = None

    self.session_handle = None
    self.pipewire_fd = None

    self.streams = []
    self.pending_requests = {}

    self.active = False
    self.starting = False

    self.operation_lock = None

    self.thread_lock = threading.Lock()
    self.ready = threading.Event()

    self.pipeline = None
    self.appsink = None
    self.pipeline_node_id = None

    self.latest_frame = None

    self.capture_lock = None

  def run_loop(self):
    self.loop = asyncio.new_event_loop()

    asyncio.set_event_loop(self.loop)

    self.operation_lock = asyncio.Lock()
    self.capture_lock = asyncio.Lock()
    self.ready.set()

    try:
      self.loop.run_forever()

    finally:
      tasks = asyncio.all_tasks(self.loop)

      for task in tasks:
        task.cancel()

      if tasks:
        self.loop.run_until_complete(
          asyncio.gather(
            *tasks,
            return_exceptions=True
          )
        )

      self.loop.close()

  def ensure_thread(self):
    with self.thread_lock:
      if self.thread and self.thread.is_alive():
        return

      self.ready.clear()

      self.thread = threading.Thread(
        target=self.run_loop,
        name="nino-screen-session",
        daemon=True
      )

      self.thread.start()

      if not self.ready.wait(timeout=5):
        raise ScreenBackendError(
          "Screen event loop failed to start"
        )

  def execute(
    self,
    coroutine,
    timeout=SESSION_START_TIMEOUT
  ):
    try:
      self.ensure_thread()

    except Exception:
      coroutine.close()
      raise

    future = asyncio.run_coroutine_threadsafe(
      coroutine,
      self.loop
    )

    try:
      return future.result(timeout=timeout)

    except TimeoutError as error:
      future.cancel()

      raise ScreenTimeoutError(
        "Screen operation timed out"
      ) from error

  async def call(
    self,
    interface,
    member,
    signature="",
    body=None,
    path=PORTAL_PATH,
    destination=PORTAL_DEST
  ):
    if self.bus is None:
      raise ScreenBackendError(
        "D-Bus is not connected"
      )

    message = Message(
      destination=destination,
      path=path,
      interface=interface,
      member=member,
      signature=signature,
      body=body or []
    )

    try:
      reply = await asyncio.wait_for(
        self.bus.call(message),
        timeout=DBUS_TIMEOUT
      )

    except asyncio.TimeoutError as error:
      raise ScreenTimeoutError(
        f"D-Bus call timed out: {member}"
      ) from error

    if reply is None:
      raise ScreenBackendError(
        f"No D-Bus response: {member}"
      )

    if reply.message_type == MessageType.ERROR:
      raise ScreenBackendError(
        str(reply.body)
      )

    return reply

  async def connect(self):
    if self.bus is not None:
      return

    try:
      self.bus = MessageBus(
        negotiate_unix_fd=True
      )

      await asyncio.wait_for(
        self.bus.connect(),
        timeout=DBUS_TIMEOUT
      )

      reply = await self.call(
        DBUS_INTERFACE,
        "StartServiceByName",
        "su",
        [PORTAL_DEST, 0],
        path=DBUS_PATH,
        destination=DBUS_DEST
      )

      reply = await self.call(
        DBUS_INTERFACE,
        "GetNameOwner",
        "s",
        [PORTAL_DEST],
        path=DBUS_PATH,
        destination=DBUS_DEST
      )

      self.portal_owner = reply.body[0]

      self.bus.add_message_handler(
        self.handle_message
      )

      await self.subscribe_signals()

    except Exception:
      if self.bus is not None:
        self.bus.disconnect()

      self.bus = None
      self.portal_owner = None

      raise

  async def subscribe_signals(self):
    rules = [
      (
        "type='signal',"
        f"sender='{PORTAL_DEST}',"
        f"interface='{REQUEST_INTERFACE}',"
        "member='Response'"
      ),
      (
        "type='signal',"
        f"sender='{PORTAL_DEST}',"
        f"interface='{SESSION_INTERFACE}',"
        "member='Closed'"
      )
    ]

    for rule in rules:
      await self.call(
        DBUS_INTERFACE,
        "AddMatch",
        "s",
        [rule],
        path=DBUS_PATH,
        destination=DBUS_DEST
      )

  def handle_message(self, message):
    if message.message_type != MessageType.SIGNAL:
      return

    if message.sender != self.portal_owner:
      return

    if (
      message.interface == REQUEST_INTERFACE
      and message.member == "Response"
    ):
      future = self.pending_requests.get(
        message.path
      )

      if future and not future.done():
        future.set_result(message.body)

    elif (
      message.interface == SESSION_INTERFACE
      and message.member == "Closed"
    ):
      if message.path == self.session_handle:
        self.reset_session()

  def generate_token(self):
    return f"nino_{uuid.uuid4().hex}"

  def get_request_path(self, token):
    sender = self.bus.unique_name

    sender = sender.lstrip(":").replace(".", "_")

    return f"{PORTAL_PATH}/request/{sender}/{token}"

  async def request(
    self,
    member,
    signature,
    body,
    token
  ):
    request_path = self.get_request_path(
      token
    )

    future = self.loop.create_future()

    self.pending_requests[request_path] = future

    try:
      reply = await self.call(
        SCREENCAST_INTERFACE,
        member,
        signature,
        body
      )

      actual_path = reply.body[0]

      if actual_path != request_path:
        raise ScreenSessionError(
          "Unexpected portal request path"
        )

      response, results = await asyncio.wait_for(
        future,
        timeout=REQUEST_TIMEOUT
      )

      if response == 1:
        raise ScreenPermissionError(
          "Screen sharing request canceled"
        )

      if response != 0:
        raise ScreenSessionError(
          f"Portal request failed: {member}"
        )

      return results

    except (asyncio.TimeoutError, asyncio.CancelledError):
      try:
        await self.call(
          REQUEST_INTERFACE,
          "Close",
          path=request_path
        )

      except ScreenError:
        pass

      raise

    finally:
      self.pending_requests.pop(
        request_path,
        None
      )

  async def get_property(self, name):
    reply = await self.call(
      PROPERTIES_INTERFACE,
      "Get",
      "ss",
      [
        SCREENCAST_INTERFACE,
        name
      ]
    )

    return reply.body[0].value

  async def get_capabilities(self):
    await self.connect()

    source_types = await self.get_property(
      "AvailableSourceTypes"
    )

    cursor_modes = await self.get_property(
      "AvailableCursorModes"
    )

    version = await self.get_property(
      "version"
    )

    return {
      "version": version,

      "sources": {
        "monitor": bool(
          source_types & SOURCE_MONITOR
        ),
        "window": bool(
          source_types & SOURCE_WINDOW
        ),
        "virtual": bool(
          source_types & SOURCE_VIRTUAL
        )
      },

      "cursor_modes": {
        "hidden": bool(
          cursor_modes & CURSOR_HIDDEN
        ),
        "embedded": bool(
          cursor_modes & CURSOR_EMBEDDED
        ),
        "metadata": bool(
          cursor_modes & CURSOR_METADATA
        )
      }
    }

  async def create_session(self):
    token = self.generate_token()

    session_token = self.generate_token()

    options = {
      "handle_token": Variant(
        "s", token
      ),

      "session_handle_token": Variant(
        "s", session_token
      )
    }

    results = await self.request(
      "CreateSession",
      "a{sv}",
      [options],
      token
    )

    self.session_handle = results[
      "session_handle"
    ].value

  async def validate_sources(
    self,
    source_type,
    cursor_mode
  ):
    if type(source_type) is not int:
      raise ValueError("Invalid source type")

    if source_type not in (
      SOURCE_MONITOR,
      SOURCE_WINDOW,
      SOURCE_MONITOR | SOURCE_WINDOW
    ):
      raise ValueError(
        "Unsupported source selection"
      )

    if cursor_mode not in (
      CURSOR_HIDDEN,
      CURSOR_EMBEDDED
    ):
      raise ValueError(
        "Unsupported cursor mode"
      )

    sources = await self.get_property(
      "AvailableSourceTypes"
    )

    cursors = await self.get_property(
      "AvailableCursorModes"
    )

    if source_type & sources != source_type:
      raise ScreenSessionError(
        "Requested screen source is unavailable"
      )

    if cursor_mode & cursors != cursor_mode:
      raise ScreenSessionError(
        "Requested cursor mode is unavailable"
      )

  async def select_sources(
    self,
    source_type,
    multiple,
    cursor_mode
  ):
    token = self.generate_token()

    options = {
      "handle_token": Variant(
        "s", token
      ),

      "types": Variant(
        "u", source_type
      ),

      "multiple": Variant(
        "b", multiple
      ),

      "cursor_mode": Variant(
        "u", cursor_mode
      )
    }

    await self.request(
      "SelectSources",
      "oa{sv}",
      [
        self.session_handle,
        options
      ],
      token
    )

  def parse_streams(self, streams):
    parsed = []

    for node_id, properties in streams:
      stream = {
        "node_id": node_id
      }

      for name, value in properties.items():
        stream[name] = value.value

      parsed.append(stream)

    return parsed

  async def start_session(self):
    token = self.generate_token()

    options = {
      "handle_token": Variant(
        "s", token
      )
    }

    results = await self.request(
      "Start",
      "osa{sv}",
      [
        self.session_handle,
        "",
        options
      ],
      token
    )

    streams = results.get("streams")

    if streams is None:
      raise ScreenSessionError(
        "No screen streams were returned"
      )

    self.streams = self.parse_streams(
      streams.value
    )

    if not self.streams:
      raise ScreenSessionError(
        "No screen sources were selected"
      )

  async def open_pipewire_remote(self):
    reply = await self.call(
      SCREENCAST_INTERFACE,
      "OpenPipeWireRemote",
      "oa{sv}",
      [
        self.session_handle,
        {}
      ]
    )

    try:
      fd_index = reply.body[0]

      if not 0 <= fd_index < len(reply.unix_fds):
        raise ScreenBackendError(
          "Invalid PipeWire file descriptor"
        )

      self.pipewire_fd = os.dup(
        reply.unix_fds[fd_index]
      )

    finally:
      for fd in reply.unix_fds:
        os.close(fd)

  def reset_session(self):
    self.active = False

    try:
      self.close_capture_pipeline()

    finally:
      if self.pipewire_fd is not None:
        os.close(self.pipewire_fd)

        self.pipewire_fd = None

      self.session_handle = None

      self.streams = []

      self.latest_frame = None

  async def close_session(self):
    handle = self.session_handle

    try:
      if handle and self.bus:
        await self.call(
          SESSION_INTERFACE,
          "Close",
          path=handle
        )

    finally:
      self.reset_session()

  async def start(
    self,
    source_type=SOURCE_MONITOR,
    multiple=False,
    cursor_mode=CURSOR_HIDDEN
  ):
    async with self.operation_lock:
      if self.active:
        return self.status()

      if type(multiple) is not bool:
        raise ValueError(
          "Multiple must be a boolean"
        )

      self.starting = True

      try:
        await self.connect()

        await self.validate_sources(
          source_type,
          cursor_mode
        )

        await self.create_session()

        await self.select_sources(
          source_type,
          multiple,
          cursor_mode
        )

        await self.start_session()

        await self.open_pipewire_remote()

        if self.session_handle is None:
          raise ScreenSessionError(
            "Screen session was closed"
          )

        self.active = True

        self.starting = False

        return self.status()

      except BaseException:
        try:
          await self.close_session()

        except Exception:
          self.reset_session()

        raise

      finally:
        self.starting = False

  async def stop(self):
    async with self.operation_lock:
      await self.close_session()

      return self.status()

  def status(self):
    return {
      "active": self.active,

      "starting": self.starting,

      "session_handle": self.session_handle,

      "pipewire_connected": (
        self.pipewire_fd is not None
      ),

      "stream_count": len(self.streams),

      "streams": copy.deepcopy(
        self.streams
      ),

      "capture_initialized": (
        self.pipeline is not None
      ),

      "capture_node_id": (
        self.pipeline_node_id
      ),

      "latest_frame": (
        self.latest_frame.metadata()
        if self.latest_frame is not None
        else None
      )
    }
  
  async def get_status(self):
    return self.status()

  async def disconnect(self):
    try:
      await self.stop()

    finally:
      if self.bus is not None:
        self.bus.disconnect()

        self.bus = None

      self.portal_owner = None

  def shutdown(self):
    if not self.thread:
      return

    if not self.thread.is_alive():
      return

    try:
      self.execute(
        self.disconnect(),
        timeout=SESSION_STOP_TIMEOUT
      )

    finally:
      if self.loop and self.loop.is_running():
        self.loop.call_soon_threadsafe(
          self.loop.stop
        )

      self.thread.join(timeout=5)

  def require_active_session(self):
    if not self.active:
      raise ScreenSessionError(
        "Screen sharing is not active"
      )

    if self.session_handle is None:
      raise ScreenSessionError(
        "Screen session is unavailable"
      )

    if self.pipewire_fd is None:
      raise ScreenBackendError(
        "PipeWire connection is unavailable"
      )

    if not self.streams:
      raise ScreenSessionError(
        "No authorized screen streams"
      )

  # Screen Capturing.
  def select_stream(self, node_id=None):
    self.require_active_session()

    if node_id is None:
      return self.streams[0]

    if type(node_id) is not int:
      raise ValueError("Invalid PipeWire node ID")

    for stream in self.streams:
      if stream["node_id"] == node_id:
        return stream

    raise ScreenSessionError(
      "Requested screen stream is not authorized"
    )

  def close_capture_pipeline(self):
    pipeline = self.pipeline

    self.pipeline = None
    self.appsink = None
    self.pipeline_node_id = None

    self.latest_frame = None

    if pipeline is not None:
      pipeline.set_state(Gst.State.NULL)

  def create_capture_pipeline(self, node_id):
    self.require_active_session()

    self.select_stream(node_id)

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
      self.pipewire_fd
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

    session_handle = self.session_handle

    while True:
      self.require_active_session()

      if session_handle != self.session_handle:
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
    self.require_active_session()

    return ScreenFrame(
      frame_id=uuid.uuid4().hex,

      node_id=node_id,

      session_handle=self.session_handle,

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
      self.require_active_session()

      stream = self.select_stream(
        node_id
      )

      selected_node = stream["node_id"]

      session_handle = self.session_handle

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

        self.require_active_session()

        if self.session_handle != session_handle:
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
    self.require_active_session()

    if self.latest_frame is None:
      raise ScreenCaptureError(
        "No screen frame has been captured"
      )

    if (
      self.latest_frame.session_handle
      != self.session_handle
    ):
      raise ScreenCaptureError(
        "Cached frame belongs to an old session"
      )

    return self.latest_frame.copy()
  
screen_session = ScreenSession()


def require_screen_environment():
  session = os.environ.get(
    "XDG_SESSION_TYPE", ""
  ).lower()

  desktop = os.environ.get(
    "XDG_CURRENT_DESKTOP", ""
  ).lower()

  if session != "wayland":
    raise ScreenBackendError(
      "Wayland session is required"
    )

  if "gnome" not in desktop:
    raise ScreenBackendError(
      "GNOME desktop is required"
    )

  if os.geteuid() == 0:
    raise ScreenPermissionError(
      "Do not run screen sharing as root"
    )


def get_screen_capabilities():
  require_screen_environment()

  return screen_session.execute(
    screen_session.get_capabilities(),
    timeout=30
  )


def start_screen_sharing(
  source="monitor",
  multiple=False,
  show_cursor=False
):
  require_screen_environment()

  sources = {
    "monitor": SOURCE_MONITOR,

    "window": SOURCE_WINDOW,

    "all": (
      SOURCE_MONITOR | SOURCE_WINDOW
    )
  }

  if not isinstance(source, str):
    raise ValueError("Invalid screen source")

  if source not in sources:
    raise ValueError("Invalid screen source")

  if type(show_cursor) is not bool:
    raise ValueError(
      "Show cursor must be a boolean"
    )

  cursor_mode = (
    CURSOR_EMBEDDED
    if show_cursor
    else CURSOR_HIDDEN
  )

  return screen_session.execute(
    screen_session.start(
      source_type=sources[source],
      multiple=multiple,
      cursor_mode=cursor_mode
    )
  )


def stop_screen_sharing():
  if screen_session.thread is None:
    return screen_session.status()

  return screen_session.execute(
    screen_session.stop(),
    timeout=SESSION_STOP_TIMEOUT
  )


def get_screen_status():
  if screen_session.thread is None:
    return screen_session.status()

  return screen_session.execute(
    screen_session.get_status(),
    timeout=DBUS_TIMEOUT
  )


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


def capture_screen(
  node_id=None,
  timeout=CAPTURE_TIMEOUT
):
  require_screen_environment()

  validate_capture_timeout(timeout)

  if not get_screen_status()["active"]:
    raise ScreenSessionError(
      "Start screen sharing before capturing"
    )

  return screen_session.execute(
    screen_session.capture(
      node_id=node_id,
      timeout=timeout
    ),

    timeout=max(
      timeout,
      CAPTURE_START_TIMEOUT
    ) + 5
  )


def get_latest_frame():
  if not get_screen_status()["active"]:
    raise ScreenSessionError(
      "Screen sharing is not active"
    )

  return screen_session.execute(
    screen_session.get_cached_frame(),

    timeout=DBUS_TIMEOUT
  )


def get_screen_frame_info():
  frame = get_latest_frame()

  return frame.metadata()


def get_screen_resolution():
  frame = get_latest_frame()

  return {
    "width": frame.width,
    "height": frame.height
  }


def list_screen_streams():
  status = get_screen_status()

  return status["streams"]


def validate_screenshot_path(file_path):
  if not isinstance(file_path, (str, Path)):
    raise ValueError(
      "Invalid screenshot path"
    )

  path = Path(file_path).expanduser()

  extension = path.suffix.lower()

  if extension not in SCREENSHOT_FORMATS:
    raise ValueError(
      "Supported formats: PNG, JPG, JPEG"
    )

  path = path.resolve()

  if not path.parent.is_dir():
    raise FileNotFoundError(
      "Screenshot directory does not exist"
    )

  if path.exists():
    raise FileExistsError(
      "Screenshot file already exists"
    )

  return path


def save_screenshot(
  file_path,
  node_id=None,
  quality=DEFAULT_JPEG_QUALITY
):
  path = validate_screenshot_path(
    file_path
  )

  if type(quality) is not int:
    raise ValueError("Invalid JPEG quality")

  if not 1 <= quality <= 100:
    raise ValueError(
      "Quality must be between 1 and 100"
    )

  frame = capture_screen(
    node_id=node_id
  )

  image_format = SCREENSHOT_FORMATS[
    path.suffix.lower()
  ]

  options = {}

  if image_format == "JPEG":
    options["quality"] = quality

  with path.open("xb") as file:
    try:
      frame.image.save(
        file,
        format=image_format,
        **options
      )

    except Exception:
      file.close()
      path.unlink(missing_ok=True)
      raise

  return {
    "saved": True,

    "path": str(path),

    "format": image_format,

    "file_size": path.stat().st_size,

    "frame": frame.metadata()
  }


atexit.register(
  screen_session.shutdown
)

# Screen Capturing Lifecycle:

# Validate session
#       ↓
# Select authorized stream
#       ↓
# Initialize or reuse pipeline
#       ↓
# Retrieve video sample
#       ↓
# Convert buffer into RGB image
#       ↓
# Create ScreenFrame
#       ↓
# Update cached frame
#       ↓
# Return independent frame copy