import asyncio
import atexit
import threading
import uuid
import math
import os
import time

from dbus_next import Message, MessageType, Variant
from dbus_next.aio import MessageBus
from pathlib import Path
from tools.applications import (
  call_nino_desktop,
  list_monitors,
  require_wayland
)


PORTAL_DEST = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
REMOTE_INTERFACE = "org.freedesktop.portal.RemoteDesktop"
REQUEST_INTERFACE = "org.freedesktop.portal.Request"
SESSION_INTERFACE = "org.freedesktop.portal.Session"

KEYBOARD = 1
POINTER = 2

REQUESTED_DEVICES = KEYBOARD | POINTER
REQUEST_TIMEOUT = 120

MOUSE_BUTTONS = {
  "left": 272,
  "right": 273,
  "middle": 274
}

class DesktopSession:
  def __init__(self):
    self.bus = None
    self.session = None
    self.devices = 0
    self.active = False

    self.loop = None
    self.thread = None
    self.ready = threading.Event()
    self.lock = threading.Lock()

    self.eis_process = None
    self.eis_attempted = False
    self.motion_lock = asyncio.Lock()

  def _run_loop(self):
    self.loop = asyncio.new_event_loop()
    asyncio.set_event_loop(self.loop)

    self.ready.set()
    self.loop.run_forever()

  def _ensure_loop(self):
    with self.lock:
      if self.thread and self.thread.is_alive():
        return

      self.ready.clear()

      self.thread = threading.Thread(
        target=self._run_loop,
        daemon=True
      )

      self.thread.start()

      if not self.ready.wait(timeout=5):
        raise RuntimeError(
          "Desktop event loop failed to start."
        )

  def execute(self, coroutine):
    self._ensure_loop()

    future = asyncio.run_coroutine_threadsafe(
      coroutine,
      self.loop
    )

    return future.result()

  async def connect(self):
    require_wayland()

    if self.bus and self.bus.connected:
      return

    self.session = None
    self.devices = 0
    self.active = False

    self.bus = await MessageBus(
      negotiate_unix_fd=True
    ).connect()

    self.bus.add_message_handler(
      self._handle_session_event
    )

  def _handle_session_event(self, message):
    if (
      message.message_type == MessageType.SIGNAL
      and message.path == self.session
      and message.interface == SESSION_INTERFACE
      and message.member == "Closed"
    ):
      self.session = None
      self.devices = 0
      self.active = False

  async def request(
    self,
    method,
    signature,
    body,
    options
  ):
    await self.connect()

    options = dict(options)

    token = "nino_" + uuid.uuid4().hex

    options["handle_token"] = Variant(
      "s", token
    )

    sender = self.bus.unique_name[1:].replace(
      ".", "_"
    )

    path = (
      f"{PORTAL_PATH}/request/"
      f"{sender}/{token}"
    )

    future = asyncio.get_running_loop().create_future()

    def handler(message):
      if (
        message.message_type == MessageType.SIGNAL
        and message.path == path
        and message.interface == REQUEST_INTERFACE
        and message.member == "Response"
        and not future.done()
      ):
        future.set_result(message.body)

    self.bus.add_message_handler(handler)

    try:
      reply = await asyncio.wait_for(
        self.bus.call(Message(
          destination=PORTAL_DEST,
          path=PORTAL_PATH,
          interface=REMOTE_INTERFACE,
          member=method,
          signature=signature,
          body=[*body, options]
        )),
        timeout=10
      )

      if reply.message_type == MessageType.ERROR:
        raise RuntimeError(str(reply.body))

      code, results = await asyncio.wait_for(
        future,
        timeout=REQUEST_TIMEOUT
      )

      if code == 1:
        raise PermissionError(
          "Desktop request canceled."
        )

      if code != 0:
        raise RuntimeError(
          f"Portal request failed: {method}"
        )

      return results

    except asyncio.TimeoutError:
      try:
        await asyncio.wait_for(
          self.bus.call(Message(
            destination=PORTAL_DEST,
            path=path,
            interface=REQUEST_INTERFACE,
            member="Close"
          )),
          timeout=3
        )
      except Exception:
        pass

      raise RuntimeError(
        f"Portal request timed out: {method}"
      )

    finally:
      self.bus.remove_message_handler(handler)

  async def start(self):
    if (
      self.active
      and self.bus
      and self.bus.connected
    ):
      return self.status()

    await self.connect()

    try:
      result = await self.request(
        "CreateSession",
        "a{sv}",
        [],
        {
          "session_handle_token": Variant(
            "s",
            "nino_" + uuid.uuid4().hex
          )
        }
      )

      self.session = result[
        "session_handle"
      ].value

      await self.request(
        "SelectDevices",
        "oa{sv}",
        [self.session],
        {
          "types": Variant(
            "u", REQUESTED_DEVICES
          )
        }
      )

      result = await self.request(
        "Start",
        "osa{sv}",
        [self.session, ""],
        {}
      )

      self.devices = result["devices"].value

      if (
        self.devices & REQUESTED_DEVICES
        != REQUESTED_DEVICES
      ):
        raise PermissionError(
          "Keyboard and mouse access are required."
        )

      self.active = True

      return self.status()

    except Exception:
      await self.close()
      raise

  def status(self):
    active = bool(
      self.active
      and self.bus
      and self.bus.connected
    )

    return {
      "active": active,
      "session": self.session if active else None,
      "keyboard": active and bool(
        self.devices & KEYBOARD
      ),
      "mouse": active and bool(
        self.devices & POINTER
      )
    }

  async def close(self):
    await self.close_eis()
    
    session = self.session

    self.active = False
    self.session = None
    self.devices = 0

    if not session:
      return

    if not self.bus or not self.bus.connected:
      return

    reply = await asyncio.wait_for(
      self.bus.call(Message(
        destination=PORTAL_DEST,
        path=session,
        interface=SESSION_INTERFACE,
        member="Close"
      )),
      timeout=5
    )

    if reply.message_type == MessageType.ERROR:
      raise RuntimeError(str(reply.body))

  async def disconnect(self):
    try:
      await self.close()

    finally:
      if self.bus:
        self.bus.disconnect()
        self.bus = None

  async def connect_eis(self):
    if not self.active:
      raise RuntimeError(
        "Desktop control is not active"
      )

    if self.eis_process is not None:
      if self.eis_process.returncode is None:
        return

    if self.eis_attempted:
      raise RuntimeError(
        "Restart the desktop control session"
      )

    executable = (
      Path(__file__).parent / "native" / "input"
    )

    if not executable.is_file():
      raise RuntimeError(
        "Compile the native input backend first"
      )

    self.eis_attempted = True

    reply = await self.bus.call(
      Message(
        destination="org.freedesktop.portal.Desktop",
        path="/org/freedesktop/portal/desktop",
        interface="org.freedesktop.portal.RemoteDesktop",
        member="ConnectToEIS",
        signature="oa{sv}",
        body=[self.session, {}]
      )
    )

    if reply.message_type == MessageType.ERROR:
      raise RuntimeError(
        f"EIS connection failed: {reply.body}"
      )

    try:
      fd = reply.unix_fds[reply.body[0]]

      self.eis_process = (
        await asyncio.create_subprocess_exec(
          str(executable),
          str(fd),
          pass_fds=(fd,),
          stdin=asyncio.subprocess.PIPE,
          stdout=asyncio.subprocess.PIPE
        )
      )
    finally:
      for fd in reply.unix_fds:
        os.close(fd)

  async def close_eis(self):
    process = self.eis_process

    self.eis_process = None
    self.eis_attempted = False

    if process is None:
      return

    if process.returncode is None:
      process.terminate()

      try:
        await asyncio.wait_for(
          process.wait(),
          timeout=2
        )

      except asyncio.TimeoutError:
        process.kill()
        await process.wait()

  async def _send_input(self, mode, x, y):
    await self.connect_eis()

    command = f"{mode} {x} {y}\n"
    process = self.eis_process

    for _ in range(40):
      if not self.active:
        raise RuntimeError(
          "Desktop control session ended"
        )

      try:
        process.stdin.write(command.encode())
        await process.stdin.drain()

        response = await asyncio.wait_for(
          process.stdout.readline(),
          timeout=3
        )

      except (
        asyncio.TimeoutError,
        BrokenPipeError,
        ConnectionResetError
      ) as error:
        if process.returncode is None:
          process.kill()

        await process.wait()

        raise RuntimeError(
          "Input backend failed. Restart desktop control."
        ) from error

      if not response:
        raise RuntimeError(
          "Native input backend disconnected"
        )

      response = response.decode().strip()

      if response == "OK":
        return

      if response != "UNAVAILABLE":
        raise RuntimeError(response)

      await asyncio.sleep(0.05)

    raise RuntimeError(
      "Requested input capability unavailable"
    )

  async def send_input(self, mode, x, y):
    async with self.motion_lock:
      await self._send_input(mode, x, y)

  async def send_motion(self, mode, x, y):
    await self.send_input(mode, x, y)

  async def perform_click(self, button, count=1):
    async with self.motion_lock:
      for index in range(count):
        await self._send_input("B", button, 1)

        try:
          await asyncio.sleep(0.05)

        finally:
          await self._send_input("B", button, 0)

        if index < count - 1:
          await asyncio.sleep(0.1)


desktop_session = DesktopSession()


def start_desktop_control():
  return desktop_session.execute(
    desktop_session.start()
  )


def get_desktop_status():
  return desktop_session.status()


def stop_desktop_control():
  desktop_session.execute(
    desktop_session.close()
  )

  return {
    "status": "Desktop control stopped"
  }


def cleanup_desktop():
  if desktop_session.loop is None:
    return

  try:
    future = asyncio.run_coroutine_threadsafe(
      desktop_session.disconnect(),
      desktop_session.loop
    )

    future.result(timeout=6)

  except Exception:
    pass

  finally:
    desktop_session.loop.call_soon_threadsafe(
      desktop_session.loop.stop
    )

    desktop_session.thread.join(timeout=2)


def get_mouse_position():
  result = call_nino_desktop("GetPointer")

  return {
    "x": int(result["x"]),
    "y": int(result["y"])
  }


def validate_coordinates(x, y):
  if not math.isfinite(x) or not math.isfinite(y):
    raise ValueError("Invalid coordinates")

  monitors = list_monitors()

  for monitor in monitors:
    left = monitor["x"]
    top = monitor["y"]

    right = left + monitor["width"]
    bottom = top + monitor["height"]

    if left <= x < right and top <= y < bottom:
      return True

  raise ValueError(
    f"Coordinates ({x}, {y}) are outside all monitors"
  )


def move_mouse(x, y):
  x = int(x)
  y = int(y)

  validate_coordinates(x, y)

  desktop_session.execute(
    desktop_session.send_motion("A", x, y)
  )

  return {
    "status": "Mouse movement submitted",
    "x": x,
    "y": y
  }


def move_mouse_relative(dx, dy):
  dx = int(dx)
  dy = int(dy)

  desktop_session.execute(
    desktop_session.send_motion("R", dx, dy)
  )

  return {
    "status": "Relative mouse movement submitted",
    "dx": dx,
    "dy": dy
  }


def move_mouse_smooth(x, y, duration=0.5):
  x = int(x)
  y = int(y)

  validate_coordinates(x, y)

  if not 0.05 <= duration <= 10:
    raise ValueError("Invalid movement duration")

  position = get_mouse_position()

  start_x = position["x"]
  start_y = position["y"]

  steps = max(1, int(duration * 60))
  points = []

  for step in range(1, steps + 1):
    progress = step / steps

    progress = progress * progress * (
      3 - 2 * progress
    )

    current_x = round(
      start_x + (x - start_x) * progress
    )

    current_y = round(
      start_y + (y - start_y) * progress
    )

    validate_coordinates(current_x, current_y)

    points.append((current_x, current_y))

  start_time = time.monotonic()

  for step, (current_x, current_y) in enumerate(points, 1):
    move_mouse(current_x, current_y)

    remaining = (
      start_time + duration * step / steps
      - time.monotonic()
    )

    if remaining > 0:
      time.sleep(remaining)

  return {
    "status": "Smooth movement submitted",
    "target": {"x": x, "y": y},
    "position": get_mouse_position()
  }


def validate_button(button):
  if not isinstance(button, str):
    raise ValueError("Invalid mouse button")

  button = button.lower().strip()

  if button not in MOUSE_BUTTONS:
    raise ValueError(
      f"Unsupported mouse button: {button}"
    )

  return MOUSE_BUTTONS[button]


def mouse_press(button="left"):
  code = validate_button(button)

  desktop_session.execute(
    desktop_session.send_input(
      "B", code, 1
    )
  )

  return {
    "button": button,
    "status": "Mouse press submitted"
  }


def mouse_release(button="left"):
  code = validate_button(button)

  desktop_session.execute(
    desktop_session.send_input(
      "B", code, 0
    )
  )

  return {
    "button": button,
    "status": "Mouse release submitted"
  }


def click_mouse(button="left"):
  code = validate_button(button)

  desktop_session.execute(
    desktop_session.perform_click(code)
  )

  return {
    "button": button,
    "clicks": 1,
    "status": "Mouse click submitted"
  }


def double_click(button="left"):
  code = validate_button(button)

  desktop_session.execute(
    desktop_session.perform_click(
      code,
      count=2
    )
  )

  return {
    "button": button,
    "clicks": 2,
    "status": "Double click submitted"
  }


def right_click():
  return click_mouse("right")


def middle_click():
  return click_mouse("middle")


def scroll_mouse(dx=0, dy=0):
  if type(dx) is not int or type(dy) is not int:
    raise ValueError(
      "Scroll steps must be integers"
    )

  if abs(dx) > 100 or abs(dy) > 100:
    raise ValueError(
      "Maximum scroll distance is 100 steps per axis"
    )

  if dx == 0 and dy == 0:
    return {
      "status": "No scrolling requested"
    }

  desktop_session.execute(
    desktop_session.send_input(
      "S",
      dx * 120,
      dy * 120
    )
  )

  return {
    "horizontal": dx,
    "vertical": dy,
    "status": "Scrolling submitted"
  }


def validate_scroll_amount(amount):
  if type(amount) is not int:
    raise ValueError(
      "Scroll amount must be an integer"
    )

  if not 1 <= amount <= 100:
    raise ValueError(
      "Scroll amount must be between 1 and 100"
    )


def scroll_up(amount=3):
  validate_scroll_amount(amount)

  return scroll_mouse(0, -amount)


def scroll_down(amount=3):
  validate_scroll_amount(amount)

  return scroll_mouse(0, amount)


def scroll_left(amount=3):
  validate_scroll_amount(amount)

  return scroll_mouse(-amount, 0)


def scroll_right(amount=3):
  validate_scroll_amount(amount)

  return scroll_mouse(amount, 0)


atexit.register(cleanup_desktop)