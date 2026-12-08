import asyncio
import atexit
import threading
import uuid
import math
import os
import time
import logging

from dbus_next import Message, MessageType, Variant
from dbus_next.aio import MessageBus
from pathlib import Path
from tools.applications import (
  call_nino_desktop,
  list_monitors,
  require_wayland
)
from functools import wraps
from tools.applications import list_windows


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
KEY_CODES = {
  "escape": 1,

  "1": 2,
  "2": 3,
  "3": 4,
  "4": 5,
  "5": 6,
  "6": 7,
  "7": 8,
  "8": 9,
  "9": 10,
  "0": 11,

  "-": 12,
  "=": 13,

  "backspace": 14,
  "tab": 15,

  "q": 16,
  "w": 17,
  "e": 18,
  "r": 19,
  "t": 20,
  "y": 21,
  "u": 22,
  "i": 23,
  "o": 24,
  "p": 25,

  "[": 26,
  "]": 27,

  "enter": 28,
  "ctrl": 29,

  "a": 30,
  "s": 31,
  "d": 32,
  "f": 33,
  "g": 34,
  "h": 35,
  "j": 36,
  "k": 37,
  "l": 38,

  ";": 39,
  "'": 40,
  "`": 41,

  "shift": 42,
  "\\": 43,

  "z": 44,
  "x": 45,
  "c": 46,
  "v": 47,
  "b": 48,
  "n": 49,
  "m": 50,

  ",": 51,
  ".": 52,
  "/": 53,

  "right_shift": 54,
  "alt": 56,
  "space": 57,
  "caps_lock": 58,

  "f1": 59,
  "f2": 60,
  "f3": 61,
  "f4": 62,
  "f5": 63,
  "f6": 64,
  "f7": 65,
  "f8": 66,
  "f9": 67,
  "f10": 68,

  "num_lock": 69,
  "scroll_lock": 70,

  "f11": 87,
  "f12": 88,

  "right_ctrl": 97,
  "print_screen": 99,
  "right_alt": 100,

  "home": 102,
  "up": 103,
  "page_up": 104,
  "left": 105,
  "right": 106,
  "end": 107,
  "down": 108,
  "page_down": 109,
  "insert": 110,
  "delete": 111,

  "super": 125,
  "right_super": 126
}
KEY_ALIASES = {
  "esc": "escape",
  "return": "enter",
  "control": "ctrl",
  "left_ctrl": "ctrl",
  "left_shift": "shift",
  "left_alt": "alt",
  "left_super": "super",
  "windows": "super",
  "win": "super",
  "meta": "super",
  "del": "delete",
  "pgup": "page_up",
  "pgdn": "page_down",
  "spacebar": "space",
  "capslock": "caps_lock"
}
SHIFTED_CHARACTERS = {
  "!": "1",
  "@": "2",
  "#": "3",
  "$": "4",
  "%": "5",
  "^": "6",
  "&": "7",
  "*": "8",
  "(": "9",
  ")": "0",
  "_": "-",
  "+": "=",
  "{": "[",
  "}": "]",
  "|": "\\",
  ":": ";",
  '"': "'",
  "<": ",",
  ">": ".",
  "?": "/",
  "~": "`"
}
logger = logging.getLogger("nino.desktop")
INPUT_OPERATION_TIMEOUT = 45


class DesktopControlError(RuntimeError):
  pass


class DesktopPermissionError(DesktopControlError):
  pass


class DesktopBackendError(DesktopControlError):
  pass


class DesktopOperationTimeout(DesktopControlError):
  pass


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

    self.input_blocked = True
    self.stopping = False
    self.starting = False

    self.operation_lock = asyncio.Lock()
    self.close_lock = asyncio.Lock()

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
    self.input_blocked = True

    self.bus = await MessageBus(
      negotiate_unix_fd=True
    ).connect()

    reply = await self.bus.call(
      Message(
        destination="org.freedesktop.DBus",
        path="/org/freedesktop/DBus",
        interface="org.freedesktop.DBus",
        member="AddMatch",
        signature="s",
        body=[
          "type='signal',"
          "sender='org.freedesktop.portal.Desktop',"
          "interface='org.freedesktop.portal.Session',"
          "member='Closed'"
        ]
      )
    )

    if reply.message_type == MessageType.ERROR:
      self.bus.disconnect()
      self.bus = None

      raise DesktopControlError(
        "Could not subscribe to portal signals"
      )

    self.bus.add_message_handler(
      self.handle_session_closed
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
    if self.stopping or self.starting:
      raise DesktopControlError(
        "Desktop session is changing state"
      )

    if self.operation_lock.locked():
      raise DesktopControlError(
        "Previous desktop operation is still running"
      )

    if self.active and self.input_blocked:
      raise DesktopControlError(
        "Stop desktop control before restarting"
      )

    self.starting = True

    try:
      result = await self._start_impl()

      if self.active:
        self.input_blocked = False

        logger.info(
          "Desktop control authorized"
        )

      return result

    finally:
      self.starting = False

  async def _start_impl(self):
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
    self.input_blocked = True

    async with self.close_lock:
      self.stopping = True

      try:
        result = await self._close_impl()

        logger.info(
          "Desktop control session closed"
        )

        return result

      finally:
        self.stopping = False

  async def _close_impl(self):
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

      if self.input_blocked or not self.active:
        await self.close_eis()

        raise DesktopPermissionError(
          "Session stopped during backend connection"
        )

      asyncio.create_task(
        self.watch_backend(
          self.eis_process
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
      try:
        process.terminate()

        await asyncio.wait_for(
          process.wait(),
          timeout=2
        )

      except asyncio.TimeoutError:
        try:
          process.kill()

        except ProcessLookupError:
          pass

        await process.wait()

      except ProcessLookupError:
        await process.wait()

    logger.info(
      "Native input backend stopped"
    )

  async def _send_input(self, mode, x, y):
    if not self.active or self.input_blocked:
      raise DesktopPermissionError(
        "Desktop control is not available"
      )

    await self.connect_eis()

    if self.input_blocked or not self.active:
      raise DesktopPermissionError(
        "Desktop control has stopped"
      )

    command = f"{mode} {x} {y}\n"

    process = self.eis_process

    if process is None:
      raise DesktopBackendError(
        "Input backend unavailable"
      )

    for _ in range(40):
      if not self.active or self.input_blocked:
        raise DesktopPermissionError(
          "Desktop control has stopped"
        )

      if process.returncode is not None:
        self.input_blocked = True

        raise DesktopBackendError(
          "Input backend disconnected"
        )

      try:
        process.stdin.write(command.encode())

        await asyncio.wait_for(
          process.stdin.drain(),
          timeout=3
        )

        response = await asyncio.wait_for(
          process.stdout.readline(),
          timeout=3
        )

      except (
        asyncio.TimeoutError,
        OSError,
        asyncio.CancelledError
      ) as error:
        self.input_blocked = True

        if process.returncode is None:
          try:
            process.kill()
          except ProcessLookupError:
            pass

        logger.warning(
          "Native input communication interrupted"
        )

        if isinstance(error, asyncio.CancelledError):
          raise

        raise DesktopBackendError(
          "Input backend communication failed"
        ) from error

      if not response:
        self.input_blocked = True

        raise DesktopBackendError(
          "Native input backend disconnected"
        )

      response = response.decode().strip()

      if response == "OK":
        return

      if mode == "Q" and response.startswith("STATE "):
        _, keys, buttons = response.split()

        return {
          "held_keys": int(keys),
          "held_buttons": int(buttons)
        }

      if response != "UNAVAILABLE":
        raise DesktopControlError(response)

      await asyncio.sleep(0.05)

    raise DesktopControlError(
      "Requested input capability unavailable"
    )

  async def send_input(self, mode, x, y):
    async with self.motion_lock:
      return await self._send_input(
        mode, x, y
      )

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

  async def perform_key_tap(
    self,
    code,
    duration=0.05
  ):
    async with self.motion_lock:
      await self._send_input("K", code, 1)

      try:
        await asyncio.sleep(duration)

      finally:
        await self._send_input("K", code, 0)

  async def perform_typing(
    self,
    sequence,
    interval
  ):
    shift = KEY_CODES["shift"]

    async with self.motion_lock:
      for code, requires_shift in sequence:
        if requires_shift:
          await self._send_input(
            "K", shift, 1
          )

        try:
          await self._send_input(
            "K", code, 1
          )

          try:
            await asyncio.sleep(0.01)

          finally:
            await self._send_input(
              "K", code, 0
            )

        finally:
          if requires_shift:
            await self._send_input(
              "K", shift, 0
            )

        await asyncio.sleep(interval)

  async def perform_hotkey(
    self,
    codes,
    duration=0.05
  ):
    pressed = []
    cleanup_errors = []

    async with self.motion_lock:
      try:
        for code in codes:
          await self._send_input(
            "K", code, 1
          )

          pressed.append(code)

          await asyncio.sleep(0.02)

        await asyncio.sleep(duration)

      finally:
        for code in reversed(pressed):
          try:
            await self._send_input(
              "K", code, 0
            )

          except Exception as error:
            cleanup_errors.append(error)

        if cleanup_errors:
          await self.close()

          raise RuntimeError(
            "Failed to release shortcut keys. "
            "Desktop control session closed."
          ) from cleanup_errors[0]

  async def _move_pointer_verified(self, x, y):
    await self._send_input("A", x, y)

    for _ in range(10):
      await asyncio.sleep(0.05)

      position = await asyncio.to_thread(
        get_mouse_position
      )

      if (
        position["x"] == x and
        position["y"] == y
      ):
        return

    raise RuntimeError(
      f"Mouse did not reach ({x}, {y})"
    )

  async def perform_click_at(
    self,
    x,
    y,
    button,
    count=1
  ):
    async with self.motion_lock:
      await self._move_pointer_verified(x, y)

      for index in range(count):
        await self._send_input(
          "B", button, 1
        )

        try:
          await asyncio.sleep(0.05)

        finally:
          try:
            await self._send_input(
              "B", button, 0
            )

          except Exception:
            await self.close()
            raise

        if index < count - 1:
          await asyncio.sleep(0.1)

  async def _follow_mouse_path(
    self,
    points,
    duration
  ):
    loop = asyncio.get_running_loop()

    start_time = loop.time()

    steps = len(points)

    for index, (x, y) in enumerate(points, 1):
      target_time = (
        start_time + duration * index / steps
      )

      remaining = target_time - loop.time()

      if remaining > 0:
        await asyncio.sleep(remaining)

      await self._send_input("A", x, y)

  async def perform_drag(
    self,
    x1,
    y1,
    x2,
    y2,
    button,
    duration,
    relative=False
  ):
    async with self.motion_lock:
      if x1 is None and y1 is None:
        position = await asyncio.to_thread(
          get_mouse_position
        )

        x1 = position["x"]
        y1 = position["y"]

      if relative:
        x2 += x1
        y2 += y1

      points = await asyncio.to_thread(
        generate_mouse_path,
        x1, y1, x2, y2, duration
      )

      await self._move_pointer_verified(
        x1, y1
      )

      await self._send_input(
        "B", button, 1
      )

      try:
        await asyncio.sleep(0.1)

        await self._follow_mouse_path(
          points,
          duration
        )

        await self._move_pointer_verified(
          x2, y2
        )

        await asyncio.sleep(0.1)

      finally:
        try:
          await self._send_input(
            "B", button, 0
          )

        except Exception:
          await self.close()
          raise

      return {
        "source": {"x": x1, "y": y1},
        "destination": {"x": x2, "y": y2},
        "status": "Drag operation submitted"
      }

  async def run_input_operation(self, coroutine):
    if not self.active or self.input_blocked:
      coroutine.close()

      raise DesktopPermissionError(
        "Start desktop control first"
      )

    if self.operation_lock.locked():
      coroutine.close()

      raise DesktopControlError(
        "Another desktop operation is running"
      )

    async with self.operation_lock:
      try:
        return await asyncio.wait_for(
          coroutine,
          timeout=INPUT_OPERATION_TIMEOUT
        )

      except asyncio.TimeoutError as error:
        logger.warning(
          "Desktop operation timed out"
        )

        await self.close()

        raise DesktopOperationTimeout(
          "Desktop operation exceeded its time limit"
        ) from error

      except DesktopBackendError:
        logger.error(
          "Desktop backend failed"
        )

        await self.close()
        raise

      except asyncio.CancelledError:
        await self.close()
        raise

  def execute_input(self, coroutine):
    return self.execute(
      self.run_input_operation(coroutine)
    )

  async def perform_smooth_move(
    self, x, y, duration
  ):
    async with self.motion_lock:
      position = await asyncio.to_thread(
        get_mouse_position
      )

      points = await asyncio.to_thread(
        generate_mouse_path,
        position["x"],
        position["y"],
        x,
        y,
        duration
      )

      await self._follow_mouse_path(
        points, duration
      )

      await self._move_pointer_verified(x, y)

      return {
        "status": "Smooth movement submitted",
        "position": {"x": x, "y": y}
      }

  async def emergency_stop(self):
    self.input_blocked = True

    logger.warning(
      "Emergency desktop stop requested"
    )

    await self.close()

    return {
      "status": "Emergency stop completed",
      "active": False
    }

  async def watch_backend(self, process):
    await process.wait()

    if self.eis_process is not process:
      return

    if self.stopping:
      return

    self.input_blocked = True

    logger.warning(
      "Native input backend disconnected"
    )

    await self.close()

  def handle_session_closed(self, message):
    if message.message_type != MessageType.SIGNAL:
      return

    if message.interface != (
      "org.freedesktop.portal.Session"
    ):
      return

    if message.member != "Closed":
      return

    if message.path != self.session:
      return

    self.input_blocked = True

    logger.warning(
      "Desktop permission session revoked"
    )

    if not self.stopping:
      asyncio.create_task(
        self.close()
      )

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


def emergency_stop():
  return desktop_session.execute(
    desktop_session.emergency_stop()
  )


def get_desktop_control_status():
  return desktop_session.status()


# MOUSE device actions.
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

  desktop_session.execute_input(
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

  desktop_session.execute_input(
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

  duration = validate_drag_duration(
    duration
  )

  return desktop_session.execute_input(
    desktop_session.perform_smooth_move(
      x, y, duration
    )
  )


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

  desktop_session.execute_input(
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

  desktop_session.execute_input(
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

  desktop_session.execute_input(
    desktop_session.perform_click(code)
  )

  return {
    "button": button,
    "clicks": 1,
    "status": "Mouse click submitted"
  }


def double_click(button="left"):
  code = validate_button(button)

  desktop_session.execute_input(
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

  desktop_session.execute_input(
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

# KEYBOARD device actions.
def validate_key(key):
  if not isinstance(key, str):
    raise ValueError("Invalid keyboard key")

  key = key.lower().strip()

  key = KEY_ALIASES.get(key, key)

  if key not in KEY_CODES:
    raise ValueError(
      f"Unsupported keyboard key: {key}"
    )

  return KEY_CODES[key]


def list_supported_keys():
  return {
    "keys": sorted(KEY_CODES.keys()),
    "aliases": KEY_ALIASES.copy(),
    "total": len(KEY_CODES)
  }


def press_key(key):
  code = validate_key(key)

  desktop_session.execute_input(
    desktop_session.send_input(
      "K", code, 1
    )
  )

  return {
    "key": key,
    "status": "Key press submitted"
  }


def release_key(key):
  code = validate_key(key)

  desktop_session.execute_input(
    desktop_session.send_input(
      "K", code, 0
    )
  )

  return {
    "key": key,
    "status": "Key release submitted"
  }


def tap_key(key):
  code = validate_key(key)

  desktop_session.execute_input(
    desktop_session.perform_key_tap(code)
  )

  return {
    "key": key,
    "status": "Key tap submitted"
  }


def hold_key(key, duration=1.0):
  code = validate_key(key)

  if not isinstance(duration, (int, float)):
    raise ValueError("Invalid duration")

  if not 0.01 <= duration <= 10:
    raise ValueError(
      "Duration must be between 0.01 and 10 seconds"
    )

  desktop_session.execute_input(
    desktop_session.perform_key_tap(
      code,
      duration
    )
  )

  return {
    "key": key,
    "duration": duration,
    "status": "Key hold submitted"
  }


def resolve_character(character):
  if len(character) != 1:
    raise ValueError("Expected one character")

  special = {
    " ": "space",
    "\n": "enter",
    "\t": "tab"
  }

  if character in special:
    return KEY_CODES[special[character]], False

  if "A" <= character <= "Z":
    return KEY_CODES[character.lower()], True

  if character in SHIFTED_CHARACTERS:
    key = SHIFTED_CHARACTERS[character]

    return KEY_CODES[key], True

  if character in KEY_CODES:
    return KEY_CODES[character], False

  raise ValueError(
    f"Unsupported character: {character!r}"
  )


def type_text(text, interval=0.03):
  if not isinstance(text, str):
    raise ValueError("Text must be a string")

  if len(text) > 200:
    raise ValueError(
      "Maximum text length is 200 characters"
    )

  if not 0.01 <= interval <= 0.1:
    raise ValueError(
      "Invalid typing interval"
    )

  sequence = [
    resolve_character(character)
    for character in text
  ]

  desktop_session.execute_input(
    desktop_session.perform_typing(
      sequence,
      interval
    )
  )

  return {
    "status": "Text input submitted",
    "characters": len(text)
  }

# KEYBOARD shortcuts and combinations.
def validate_key_combination(keys):
  if not isinstance(keys, (list, tuple)):
    raise ValueError(
      "Keys must be a list or tuple"
    )

  if not 2 <= len(keys) <= 5:
    raise ValueError(
      "A combination must contain 2 to 5 keys"
    )

  codes = [
    validate_key(key)
    for key in keys
  ]

  if len(codes) != len(set(codes)):
    raise ValueError(
      "Duplicate keys are not allowed"
    )

  return codes


def hotkey(*keys):
  codes = validate_key_combination(keys)

  desktop_session.execute_input(
    desktop_session.perform_hotkey(codes)
  )

  return {
    "keys": list(keys),
    "combination": "+".join(keys),
    "status": "Keyboard shortcut submitted"
  }


def key_combination(combination):
  if not isinstance(combination, str):
    raise ValueError(
      "Combination must be a string"
    )

  keys = [
    key.strip().lower()
    for key in combination.split("+")
  ]

  if not all(keys):
    raise ValueError(
      "Invalid keyboard combination"
    )

  return hotkey(*keys)


# HOT_KYES
def copy():
  return hotkey("ctrl", "c")

def paste():
  return hotkey("ctrl", "v")

def cut():
  return hotkey("ctrl", "x")

def undo():
  return hotkey("ctrl", "z")

def redo():
  return hotkey("ctrl", "shift", "z")

def select_all():
  return hotkey("ctrl", "a")

def save():
  return hotkey("ctrl", "s")

def find():
  return hotkey("ctrl", "f")

# BROWSER TAB management.
def new_tab():
  return hotkey("ctrl", "t")

def close_tab():
  return hotkey("ctrl", "w")

def reopen_tab():
  return hotkey("ctrl", "shift", "t")

def next_tab():
  return hotkey("ctrl", "tab")

def previous_tab():
  return hotkey("ctrl", "shift", "tab")

# GNOME shortcuts.
def switch_application():
  return hotkey("super", "tab")

def open_activities():
  return tap_key("super")

def open_screenshot_tool():
  return tap_key("print_screen")


def validate_drag_duration(duration):
  if type(duration) not in (int, float):
    raise ValueError("Invalid drag duration")

  if not 0.1 <= duration <= 5:
    raise ValueError(
      "Drag duration must be between 0.1 and 5 seconds"
    )

  return float(duration)


def generate_mouse_path(
  x1, y1, x2, y2, duration
):
  monitors = list_monitors()

  steps = max(1, int(duration * 60))

  points = [(x1, y1)]

  for step in range(1, steps + 1):
    progress = step / steps

    progress = progress * progress * (
      3 - 2 * progress
    )

    x = round(
      x1 + (x2 - x1) * progress
    )

    y = round(
      y1 + (y2 - y1) * progress
    )

    points.append((x, y))

  for x, y in points:
    valid = any(
      monitor["x"] <= x <
      monitor["x"] + monitor["width"]

      and

      monitor["y"] <= y <
      monitor["y"] + monitor["height"]

      for monitor in monitors
    )

    if not valid:
      raise ValueError(
        f"Drag path leaves the desktop at ({x}, {y})"
      )

  return points[1:]


def click_at(x, y, button="left"):
  x = int(x)
  y = int(y)

  validate_coordinates(x, y)

  code = validate_button(button)

  desktop_session.execute_input(
    desktop_session.perform_click_at(
      x, y, code
    )
  )

  return {
    "x": x,
    "y": y,
    "button": button,
    "status": "Click submitted"
  }


def double_click_at(x, y, button="left"):
  x = int(x)
  y = int(y)

  validate_coordinates(x, y)

  code = validate_button(button)

  desktop_session.execute_input(
    desktop_session.perform_click_at(
      x, y, code, count=2
    )
  )

  return {
    "x": x,
    "y": y,
    "button": button,
    "status": "Double click submitted"
  }


def right_click_at(x, y):
  return click_at(x, y, "right")


def middle_click_at(x, y):
  return click_at(x, y, "middle")


def drag_and_drop(
  x1,
  y1,
  x2,
  y2,
  duration=1.0,
  button="left"
):
  x1 = int(x1)
  y1 = int(y1)
  x2 = int(x2)
  y2 = int(y2)

  validate_coordinates(x1, y1)
  validate_coordinates(x2, y2)

  duration = validate_drag_duration(
    duration
  )

  code = validate_button(button)

  return desktop_session.execute_input(
    desktop_session.perform_drag(
      x1,
      y1,
      x2,
      y2,
      code,
      duration
    )
  )


def drag_mouse(
  x,
  y,
  duration=1.0,
  button="left"
):
  x = int(x)
  y = int(y)

  validate_coordinates(x, y)

  duration = validate_drag_duration(
    duration
  )

  code = validate_button(button)

  return desktop_session.execute_input(
    desktop_session.perform_drag(
      None,
      None,
      x,
      y,
      code,
      duration
    )
  )


def drag_relative(
  dx,
  dy,
  duration=1.0,
  button="left"
):
  dx = int(dx)
  dy = int(dy)

  duration = validate_drag_duration(
    duration
  )

  code = validate_button(button)

  return desktop_session.execute_input(
    desktop_session.perform_drag(
      None,
      None,
      dx,
      dy,
      code,
      duration,
      relative=True
    )
  )


def select_region(
  x1,
  y1,
  x2,
  y2,
  duration=0.8
):
  result = drag_and_drop(
    x1,
    y1,
    x2,
    y2,
    duration=duration,
    button="left"
  )

  result["status"] = (
    "Region selection gesture submitted"
  )

  return result


def release_all_inputs():
  desktop_session.execute_input(
    desktop_session.send_input(
      "U", 0, 0
    )
  )

  return {
    "status": "Input release submitted"
  }


def get_input_state():
  return desktop_session.execute_input(
    desktop_session.send_input(
      "Q", 0, 0
    )
  )


def format_desktop_error(error):
  if isinstance(error, DesktopPermissionError):
    code = "PERMISSION_ERROR"

  elif isinstance(error, DesktopBackendError):
    code = "BACKEND_ERROR"

  elif isinstance(error, DesktopOperationTimeout):
    code = "TIMEOUT"

  elif isinstance(error, ValueError):
    code = "INVALID_ARGUMENT"

  elif isinstance(error, DesktopControlError):
    code = "DESKTOP_CONTROL_ERROR"

  else:
    code = "UNKNOWN_ERROR"

  return {
    "success": False,
    "error": code,
    "message": str(error)
  }


# ----------------------------------------------
def get_focused_window():
  result = list_windows()

  if isinstance(result, dict):
    result = result.get("windows", [])

  if not isinstance(result, list):
    raise DesktopControlError(
      "Unexpected window information"
    )

  for window in result:
    focused = (
      window.get("focus")
      or window.get("focused")
      or window.get("is_focused")
    )

    if focused:
      return window

  raise DesktopControlError(
    "Could not identify the focused window"
  )


def verify_focused_window(window_id):
  window = get_focused_window()

  actual_id = window.get("id")

  if actual_id is None:
    actual_id = window.get("window_id")

  if actual_id is None:
    raise DesktopControlError(
      "Focused window has no identifier"
    )

  if str(actual_id) != str(window_id):
    raise DesktopControlError(
      "The expected window is not focused"
    )

  return window


def desktop_tool(function, require_focus=False):
  def wrapper(**arguments):
    try:
      if require_focus:
        window_id = arguments.pop(
          "expected_window_id", None
        )

        if window_id is None:
          raise ValueError(
            "Expected window ID is required"
          )

        verify_focused_window(window_id)

      result = function(**arguments)

      return {
        "success": True,
        "result": result
      }

    except Exception as error:
      return format_desktop_error(error)

  wrapper.__name__ = function.__name__

  return wrapper


# Registeration Process.
def register_desktop_tools(registry):

  def register(
    function,
    description,
    parameters=None,
    optional=None,
    require_focus=False
  ):
    parameters = dict(parameters or {})
    optional = set(optional or [])

    if require_focus:
      parameters["expected_window_id"] = {
        "type": "STRING",
        "description": (
          "ID of the intended focused window"
        )
      }

    declaration = {
      "name": function.__name__,
      "description": description
    }

    if parameters:
      declaration["parameters"] = {
        "type": "OBJECT",
        "properties": parameters,
        "required": [
          name for name in parameters
          if name not in optional
        ]
      }

    registry.register(
      desktop_tool(function, require_focus),
      declaration
    )

  string = {"type": "STRING"}

  integer = {"type": "INTEGER"}

  number = {"type": "NUMBER"}

  button = {
    "type": "STRING",
    "enum": ["left", "right", "middle"]
  }

  coordinates = {
    "x": integer,
    "y": integer
  }

  drag_coordinates = {
    "x1": integer,
    "y1": integer,
    "x2": integer,
    "y2": integer
  }

  # Methods to register.
  register(
    start_desktop_control,
    "Start an authorized Wayland desktop control session "
    "when explicitly requested by the user"
  )

  register(
    stop_desktop_control,
    "Stop the active desktop control session"
  )

  register(
    get_desktop_control_status,
    "Get the desktop control session status"
  )

  register(
    emergency_stop,
    "Immediately stop desktop input and close the session"
  )

  register(
    release_all_inputs,
    "Release all held keyboard keys and mouse buttons"
  )

  register(
    get_input_state,
    "Get the number of held keys and mouse buttons"
  )

  # Register information and movement tools
  register(
    get_focused_window,
    "Get the currently focused application window"
  )

  register(
    get_mouse_position,
    "Get the current cursor coordinates"
  )

  register(
    move_mouse,
    "Move the cursor to absolute desktop coordinates",
    coordinates
  )

  register(
    move_mouse_relative,
    "Move the cursor relative to its current position",
    {
      "dx": integer,
      "dy": integer
    }
  )

  register(
    move_mouse_smooth,
    "Move the cursor smoothly to a desktop position",
    {
      **coordinates,
      "duration": number
    },
    optional=["duration"]
  )

  # Register mouse buttons and clicking
  register(
    click_mouse,
    "Click at the current cursor position",
    {"button": button},
    optional=["button"],
    require_focus=True
  )

  register(
    double_click,
    "Double click at the current cursor position",
    {"button": button},
    optional=["button"],
    require_focus=True
  )

  register(
    right_click,
    "Right click at the current cursor position",
    require_focus=True
  )

  register(
    middle_click,
    "Middle click at the current cursor position",
    require_focus=True
  )

  register(
    mouse_press,
    "Press and hold a mouse button only when requested",
    {"button": button},
    optional=["button"],
    require_focus=True
  )

  register(
    mouse_release,
    "Release a previously held mouse button",
    {"button": button},
    optional=["button"]
  )

  # Register coordinate-based clicking
  register(
    click_at,
    "Click at known desktop coordinates",
    {
      **coordinates,
      "button": button
    },
    optional=["button"],
    require_focus=True
  )

  register(
    double_click_at,
    "Double click at known desktop coordinates",
    {
      **coordinates,
      "button": button
    },
    optional=["button"],
    require_focus=True
  )

  register(
    right_click_at,
    "Right click at known desktop coordinates",
    coordinates,
    require_focus=True
  )

  register(
    middle_click_at,
    "Middle click at known desktop coordinates",
    coordinates,
    require_focus=True
  )

  # Register scrolling tools
  register(
    scroll_mouse,
    "Scroll horizontally or vertically",
    {
      "dx": integer,
      "dy": integer
    },
    optional=["dx", "dy"],
    require_focus=True
  )

  register(
    scroll_up,
    "Scroll upward by a number of wheel steps",
    {"amount": integer},
    optional=["amount"],
    require_focus=True
  )

  register(
    scroll_down,
    "Scroll downward by a number of wheel steps",
    {"amount": integer},
    optional=["amount"],
    require_focus=True
  )

  register(
    scroll_left,
    "Scroll horizontally to the left",
    {"amount": integer},
    optional=["amount"],
    require_focus=True
  )

  register(
    scroll_right,
    "Scroll horizontally to the right",
    {"amount": integer},
    optional=["amount"],
    require_focus=True
  )

  # Register keyboard tools
  register(
    list_supported_keys,
    "List supported keyboard keys and aliases"
  )

  register(
    press_key,
    "Press and hold a keyboard key when explicitly requested",
    {"key": string},
    require_focus=True
  )

  register(
    release_key,
    "Release a previously held keyboard key",
    {"key": string}
  )

  register(
    tap_key,
    "Press and release a keyboard key",
    {"key": string},
    require_focus=True
  )

  register(
    hold_key,
    "Hold a keyboard key for a specified duration",
    {
      "key": string,
      "duration": number
    },
    optional=["duration"],
    require_focus=True
  )

  register(
    type_text,
    "Type up to 200 supported ASCII characters into "
    "the focused application using the English US layout",
    {
      "text": string,
      "interval": number
    },
    optional=["interval"],
    require_focus=True
  )

  register(
    key_combination,
    "Execute a keyboard shortcut such as Ctrl+C or Alt+Tab",
    {"combination": string},
    require_focus=True
  )

  # Register drag-and-drop tools
  register(
    drag_and_drop,
    "Drag from known source coordinates to known "
    "destination coordinates",
    {
      **drag_coordinates,
      "duration": number,
      "button": button
    },
    optional=["duration", "button"],
    require_focus=True
  )

  register(
    drag_mouse,
    "Drag from the current cursor position "
    "to known destination coordinates",
    {
      **coordinates,
      "duration": number,
      "button": button
    },
    optional=["duration", "button"],
    require_focus=True
  )

  register(
    drag_relative,
    "Drag relative to the current cursor position",
    {
      "dx": integer,
      "dy": integer,
      "duration": number,
      "button": button
    },
    optional=["duration", "button"],
    require_focus=True
  )

  register(
    select_region,
    "Select a region by dragging between known coordinates",
    {
      **drag_coordinates,
      "duration": number
    },
    optional=["duration"],
    require_focus=True
  )

  # Register convenience shortcuts
  shortcuts = [
    (copy, "Copy selected content"),
    (paste, "Paste clipboard content"),
    (cut, "Cut selected content"),
    (undo, "Undo the previous action"),
    (redo, "Redo the previous action"),
    (select_all, "Select all content"),
    (save, "Save the active document"),
    (find, "Open the search interface"),
    (new_tab, "Open a new browser tab"),
    (close_tab, "Close the active browser tab"),
    (reopen_tab, "Reopen a recently closed tab"),
    (next_tab, "Switch to the next tab"),
    (previous_tab, "Switch to the previous tab")
  ]

  for function, description in shortcuts:
    register(
      function,
      description,
      require_focus=True
    )

  register(
    switch_application,
    "Switch between open applications using a GNOME shortcut"
  )

  register(
    open_activities,
    "Open the GNOME Activities overview"
  )

  register(
    open_screenshot_tool,
    "Open the GNOME screenshot interface"
  )

atexit.register(cleanup_desktop)