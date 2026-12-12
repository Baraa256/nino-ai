"""ScreenCast portal and session lifecycle."""

import os
import uuid
import asyncio
import threading
import copy
from dbus_next import Message, MessageType, Variant
from dbus_next.aio import MessageBus
from .capture import ScreenCapture
from .config import (
  CAPTURE_TIMEOUT,
  CURSOR_EMBEDDED,
  CURSOR_HIDDEN,
  CURSOR_METADATA,
  DBUS_DEST,
  DBUS_INTERFACE,
  DBUS_PATH,
  DBUS_TIMEOUT,
  PORTAL_DEST,
  PORTAL_PATH,
  PROPERTIES_INTERFACE,
  REQUEST_INTERFACE,
  REQUEST_TIMEOUT,
  SCREENCAST_INTERFACE,
  SESSION_INTERFACE,
  SESSION_START_TIMEOUT,
  SESSION_STOP_TIMEOUT,
  SOURCE_MONITOR,
  SOURCE_VIRTUAL,
  SOURCE_WINDOW,
)
from .exceptions import (
  ScreenBackendError,
  ScreenError,
  ScreenPermissionError,
  ScreenSessionError,
  ScreenTimeoutError,
)
from .streaming import ScreenStreamer
from .ocr import OCREngine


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
    self.capture_backend = ScreenCapture(self)
    self.streamer = ScreenStreamer(self)
    self.ocr_engine = OCREngine()

  def run_loop(self):
    self.loop = asyncio.new_event_loop()

    asyncio.set_event_loop(self.loop)

    self.operation_lock = asyncio.Lock()
    self.capture_backend.capture_lock = asyncio.Lock()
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
    self.ocr_engine.reset()
    self.streamer.cancel_now()

    try:
      self.capture_backend.close_capture_pipeline()

    finally:
      if self.pipewire_fd is not None:
        os.close(self.pipewire_fd)

        self.pipewire_fd = None

      self.session_handle = None

      self.streams = []

      self.capture_backend.latest_frame = None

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
        self.capture_backend.pipeline is not None
      ),

      "capture_node_id": (
        self.capture_backend.pipeline_node_id
      ),

      "latest_frame": (
        self.capture_backend.latest_frame.metadata()
        if self.capture_backend.latest_frame is not None
        else None
      ),

      "streaming": self.streamer.status()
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

  @property
  def appsink(self):
    return self.capture_backend.appsink

  @property
  def capture_lock(self):
    return self.capture_backend.capture_lock

  @property
  def latest_frame(self):
    return self.capture_backend.latest_frame

  @property
  def pipeline(self):
    return self.capture_backend.pipeline

  @property
  def pipeline_node_id(self):
    return self.capture_backend.pipeline_node_id

  def close_capture_pipeline(self):
    return self.capture_backend.close_capture_pipeline()

  def create_capture_pipeline(self, node_id):
    return self.capture_backend.create_capture_pipeline(node_id)

  def check_pipeline_errors(self):
    return self.capture_backend.check_pipeline_errors()

  async def pull_sample(self, timeout=CAPTURE_TIMEOUT):
    return await self.capture_backend.pull_sample(timeout)

  def sample_to_image(self, sample):
    return self.capture_backend.sample_to_image(sample)

  def create_screen_frame(self, image, node_id):
    return self.capture_backend.create_screen_frame(image, node_id)

  async def capture(self, node_id=None, timeout=CAPTURE_TIMEOUT):
    return await self.capture_backend.capture(node_id, timeout)

  async def get_cached_frame(self):
    return await self.capture_backend.get_cached_frame()
