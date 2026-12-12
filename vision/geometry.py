import math

from .config import SOURCE_MONITOR
from .exceptions import (
  ScreenGeometryError,
  CoordinateMappingError
)
from .models import (
  Rectangle,
  MonitorGeometry,
  StreamGeometry
)


def parse_monitor_geometry(monitors):
  result = []

  for monitor in monitors:
    geometry = MonitorGeometry(
      index=monitor["index"],

      bounds=Rectangle(
        x=monitor["x"],
        y=monitor["y"],
        width=monitor["width"],
        height=monitor["height"]
      ),

      primary=monitor.get(
        "primary",
        False
      )
    )

    result.append(geometry)

  return result


def get_monitor_geometries():
  from tools.applications import list_monitors

  return parse_monitor_geometry(
    list_monitors()
  )


def get_monitor_geometry(index):
  if type(index) is not int:
    raise ValueError(
      "Invalid monitor index"
    )

  for monitor in get_monitor_geometries():
    if monitor.index == index:
      return monitor

  raise ScreenGeometryError(
    "Monitor was not found"
  )


def find_monitor_at_point(x, y):
  matches = [
    monitor
    for monitor in get_monitor_geometries()

    if monitor.bounds.contains(x, y)
  ]

  if not matches:
    raise ScreenGeometryError(
      "Point is outside all monitors"
    )

  if len(matches) != 1:
    raise ScreenGeometryError(
      "Monitor position is ambiguous"
    )

  return matches[0]


def get_window_geometry(window_id):
  from tools.applications import (
    call_dbus,
    validate_window,
    encode_window_id
  )

  import json

  validate_window(window_id)

  response = call_dbus(
    "GetFrameRect",
    encode_window_id(window_id)
  )

  try:
    result = json.loads(response)

    return Rectangle(
      x=result["x"],
      y=result["y"],
      width=result["width"],
      height=result["height"]
    )

  except (
    ValueError,
    KeyError,
    TypeError
  ) as error:
    raise ScreenGeometryError(
      "Invalid window geometry response"
    ) from error


def resolve_stream_monitor(stream, monitors):
  if stream.get("source_type") != SOURCE_MONITOR:
    raise CoordinateMappingError(
      "Desktop mapping requires a monitor stream"
    )

  position = stream.get("position")
  size = stream.get("size")

  if (
    not isinstance(position, (list, tuple))
    or len(position) != 2
    or not isinstance(size, (list, tuple))
    or len(size) != 2
  ):
    raise CoordinateMappingError(
      "Stream geometry is unavailable"
    )

  bounds = Rectangle(
    position[0],
    position[1],
    size[0],
    size[1]
  )

  matches = [
    monitor
    for monitor in monitors
    if monitor.bounds == bounds
  ]

  if len(matches) != 1:
    raise CoordinateMappingError(
      "Cannot uniquely identify stream monitor"
    )

  return matches[0]


def build_stream_geometry(
  frame,
  stream,
  monitors
):
  if frame.node_id != stream.get("node_id"):
    raise CoordinateMappingError(
      "Frame and stream do not match"
    )

  if (
    frame.width <= 0
    or frame.height <= 0
  ):
    raise CoordinateMappingError(
      "Invalid captured image dimensions"
    )

  monitor = resolve_stream_monitor(
    stream,
    monitors
  )

  return StreamGeometry(
    node_id=frame.node_id,

    session_handle=frame.session_handle,

    desktop_bounds=monitor.bounds,

    image_width=frame.width,
    image_height=frame.height,

    monitor_index=monitor.index
  )


def validate_point(x, y, width, height):
  for value in (x, y):
    if type(value) not in (int, float):
      raise ValueError(
        "Invalid coordinate type"
      )

    if not math.isfinite(value):
      raise ValueError(
        "Invalid coordinate value"
      )

  if not (
    0 <= x < width
    and 0 <= y < height
  ):
    raise CoordinateMappingError(
      "Coordinates outside image boundaries"
    )


def processed_to_original(
  frame,
  x,
  y
):
  validate_point(
    x,
    y,
    frame.width,
    frame.height
  )

  region = Rectangle(
    frame.origin_x,
    frame.origin_y,
    frame.region_width,
    frame.region_height
  )

  if (
    region.x < 0
    or region.y < 0
    or region.right > frame.source_width
    or region.bottom > frame.source_height
  ):
    raise CoordinateMappingError(
      "Invalid processed frame region"
    )

  original_x = (
    region.x
    + x * region.width / frame.width
  )

  original_y = (
    region.y
    + y * region.height / frame.height
  )

  return original_x, original_y


def original_to_desktop(
  geometry,
  x,
  y
):
  validate_point(
    x,
    y,
    geometry.image_width,
    geometry.image_height
  )

  bounds = geometry.desktop_bounds

  desktop_x = (
    bounds.x
    + x * bounds.width
    / geometry.image_width
  )

  desktop_y = (
    bounds.y
    + y * bounds.height
    / geometry.image_height
  )

  return (
    math.floor(desktop_x),
    math.floor(desktop_y)
  )


def desktop_to_original(
  geometry,
  x,
  y
):
  bounds = geometry.desktop_bounds

  if not bounds.contains(x, y):
    raise CoordinateMappingError(
      "Point is outside stream monitor"
    )

  original_x = (
    (x - bounds.x)
    * geometry.image_width
    / bounds.width
  )

  original_y = (
    (y - bounds.y)
    * geometry.image_height
    / bounds.height
  )

  return original_x, original_y


def processed_to_desktop(
  frame,
  geometry,
  x,
  y
):
  if frame.node_id != geometry.node_id:
    raise CoordinateMappingError(
      "Frame belongs to another stream"
    )

  if (
    frame.session_handle
    != geometry.session_handle
  ):
    raise CoordinateMappingError(
      "Frame belongs to another session"
    )

  if (
    frame.source_width
    != geometry.image_width

    or frame.source_height
    != geometry.image_height
  ):
    raise CoordinateMappingError(
      "Frame dimensions changed"
    )

  original_x, original_y = (
    processed_to_original(
      frame,
      x,
      y
    )
  )

  return original_to_desktop(
    geometry,
    original_x,
    original_y
  )


def get_monitor_layout_signature(
  monitors=None
):
  if monitors is None:
    monitors = get_monitor_geometries()

  return tuple(
    sorted(
      (
        monitor.index,
        monitor.bounds.x,
        monitor.bounds.y,
        monitor.bounds.width,
        monitor.bounds.height,
        monitor.primary
      )

      for monitor in monitors
    )
  )


def validate_monitor_layout(
  previous_signature
):
  current_signature = (
    get_monitor_layout_signature()
  )

  if current_signature != previous_signature:
    raise CoordinateMappingError(
      "Monitor configuration changed"
    )

  return True