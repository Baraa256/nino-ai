"""Stable public interface for the vision subsystem."""

import os
import atexit
from pathlib import Path
from .config import *
from .exceptions import *
from .models import ScreenFrame
from .session import ScreenSession
from .capture import Gst, GstVideo, validate_capture_timeout
from .processing import process_frame
from .geometry import (
  get_monitor_geometries,
  get_monitor_geometry,
  get_window_geometry,
  build_stream_geometry,
  processed_to_desktop,
  get_monitor_layout_signature,
  validate_monitor_layout
)
from .ocr import find_text
from .observation import (
  ObservationManager,
  compare_observations,
  wait_for_change
)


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
  observation_manager.reset()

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


def start_screen_stream(fps=DEFAULT_CAPTURE_FPS, node_id=None):
  require_screen_environment()

  if not get_screen_status()["active"]:
    raise ScreenSessionError("Start screen sharing before streaming")
  
  return screen_session.execute(
    screen_session.streamer.start(fps, node_id), timeout=DBUS_TIMEOUT
  )


def stop_screen_stream():
  if screen_session.thread is None:
    return screen_session.streamer.status()
  
  return screen_session.execute(
    screen_session.streamer.stop(), timeout=DBUS_TIMEOUT
  )


def pause_screen_stream():
  if not get_screen_status()["active"]:
    raise ScreenSessionError("Screen sharing is not active")
  
  return screen_session.execute(
    screen_session.streamer.pause(), timeout=CAPTURE_START_TIMEOUT + 5
  )


def resume_screen_stream():
  if not get_screen_status()["active"]:
    raise ScreenSessionError("Screen sharing is not active")
  
  return screen_session.execute(
    screen_session.streamer.resume(), timeout=DBUS_TIMEOUT
  )


def get_screen_stream_status():
  if screen_session.thread is None:
    return screen_session.streamer.status()
  
  return screen_session.execute(
    screen_session.streamer.get_status(), timeout=DBUS_TIMEOUT
  )


def get_processed_screen_frame(
  node_id=None,
  max_width=DEFAULT_IMAGE_WIDTH,
  quality=DEFAULT_JPEG_QUALITY,
  region=None,
  max_height=None
):
  frame = capture_screen(
    node_id=node_id
  )

  processed = process_frame(
    frame,
    max_width,
    quality,
    region,
    max_height
  )

  status = get_screen_status()

  if (
    not status["active"]
    or status["session_handle"] != frame.session_handle
  ):
    raise ScreenSessionError(
      "Screen session changed during processing"
    )

  return processed


def get_screen_stream_geometry():
  frame = get_latest_frame()

  status = get_screen_status()

  if (
    not status["active"]
    or status["session_handle"]
    != frame.session_handle
  ):
    raise ScreenSessionError(
      "Screen session changed"
    )

  for stream in status["streams"]:
    if stream["node_id"] == frame.node_id:
      return build_stream_geometry(
        frame,
        stream,
        get_monitor_geometries()
      )

  raise CoordinateMappingError(
    "Authorized stream not found"
  )


def map_screen_coordinates(
  processed_frame,
  x,
  y
):
  signature = get_monitor_layout_signature()

  geometry = get_screen_stream_geometry()

  point = processed_to_desktop(
    processed_frame,
    geometry,
    x,
    y
  )

  validate_monitor_layout(signature)

  status = get_screen_status()

  if (
    not status["active"]
    or status["session_handle"]
    != processed_frame.session_handle
  ):
    raise ScreenSessionError(
      "Screen session changed"
    )

  return {
    "x": point[0],
    "y": point[1],
    "node_id": geometry.node_id,
    "frame_id": processed_frame.frame_id,
    "monitor_index": geometry.monitor_index
  }


def recognize_screen_text(
  region=None,
  language=OCR_DEFAULT_LANGUAGE,
  psm=OCR_DEFAULT_PSM,
  min_confidence=OCR_MIN_CONFIDENCE,
  timeout=OCR_TIMEOUT,
  node_id=None
):
  frame = capture_screen(node_id=node_id)
  result = screen_session.ocr_engine.recognize(
    frame, region, language, psm, min_confidence, timeout
  )
  status = get_screen_status()
  if not status["active"] or status["session_handle"] != frame.session_handle:
    screen_session.ocr_engine.reset()
    raise ScreenSessionError("Screen session changed during OCR")
  return result


def extract_text(**kwargs):
  return recognize_screen_text(**kwargs).text


def find_screen_text(query, *, case_sensitive=False, **kwargs):
  result = recognize_screen_text(**kwargs)
  return result, find_text(result, query, case_sensitive=case_sensitive)


observation_manager = ObservationManager(
  capture=capture_screen,
  latest_frame=get_latest_frame,
  screen_status=get_screen_status,

  start_stream=start_screen_stream,
  stop_stream=stop_screen_stream,
  stream_status=get_screen_stream_status
)


def set_observation_mode(mode, node_id=None):
  return observation_manager.set_mode(
    mode,
    node_id
  ).metadata()


def get_observation_status():
  return observation_manager.get_status().metadata()


def observe_screen(
  *,
  force=False,
  max_age=OBSERVATION_MAX_FRAME_AGE,
  timeout=OBSERVATION_TIMEOUT
):
  return observation_manager.observe(
    force=force,
    max_age=max_age,
    timeout=timeout
  )


def wait_for_screen_change(
  baseline,
  timeout=OBSERVATION_TIMEOUT,
  threshold=OBSERVATION_CHANGE_THRESHOLD,
  interval=OBSERVATION_POLL_INTERVAL
):
  return wait_for_change(
    observation_manager,
    baseline,
    timeout,
    threshold,
    interval
  )


def stop_observation():
  return set_observation_mode(
    "disabled"
  )


atexit.register(screen_session.shutdown)
