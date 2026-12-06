import os
import json
import platform
import subprocess
import configparser
import psutil

from pathlib import Path

DBUS_DEST = "org.gnome.Shell"
DBUS_PATH = "/org/gnome/Shell/Extensions/Windows"
DBUS_INTERFACE = "org.gnome.Shell.Extensions.Windows"
DBUS_TIMEOUT = 5


def get_os():
  return {
    "system": platform.system(),
    "release": platform.release(),
    "desktop": os.getenv("XDG_CURRENT_DESKTOP"),
    "session": os.getenv("XDG_SESSION_TYPE")
  }


def discover_apps():
  data_home = os.getenv(
    "XDG_DATA_HOME",
    str(Path.home() / ".local/share")
  )
  data_dirs = os.getenv(
    "XDG_DATA_DIRS",
    "/usr/local/share:/usr/share"
  ).split(":")
  directories = [
    Path(data_home) / "applications",
    *[Path(d) / "applications" for d in data_dirs],
    Path("/var/lib/snapd/desktop/applications"),
    Path("/var/lib/flatpak/exports/share/applications"),
    Path.home() / ".local/share/flatpak/exports/share/applications"
  ]
  apps = {}
  seen = set()
  for directory in directories:
    if not directory.exists():
      continue
    for file in directory.rglob("*.desktop"):
      try:
        app_id = str(
          file.relative_to(directory)
        ).replace("/", "-")
        if app_id in seen:
          continue
        seen.add(app_id)
        config = configparser.ConfigParser(
          interpolation=None,
          strict=False
        )
        config.read(file, encoding="utf-8")
        entry = config["Desktop Entry"]
        if entry.get("Type") != "Application":
          continue
        if entry.getboolean("Hidden", False):
          continue
        if entry.getboolean("NoDisplay", False):
          continue
        name = entry.get("Name", file.stem)
        apps[app_id] = {
          "name": name,
          "path": str(file)
        }
      except (KeyError, ValueError, OSError,
              configparser.Error):
        continue
  return apps


def list_installed_apps():
  return [
    {"id": app_id, "name": app["name"]}
    for app_id, app in discover_apps().items()
  ]


def find_app(app_name):
  if not isinstance(app_name, str):
    raise ValueError("Application name must be text")
  query = app_name.strip().casefold()
  if not query:
    raise ValueError("Application name is empty")
  apps = discover_apps()
  exact = [
    app for app_id, app in apps.items()
    if query == app_id.casefold()
    or query == app_id.removesuffix(".desktop").casefold()
    or query == app["name"].casefold()
  ]
  matches = exact or [
    app for app_id, app in apps.items()
    if query in app["name"].casefold()
    or query in app_id.casefold()
  ]
  if not matches:
    raise ValueError(f"Application not found: {app_name}")
  if len(matches) > 1:
    names = ", ".join(app["name"] for app in matches)
    raise ValueError(f"Multiple matches: {names}")
  return matches[0]


def open_app(app_name):
  app = find_app(app_name)
  subprocess.run(
    ["gio", "launch", app["path"]],
    check=True,
    timeout=15
  )
  return {
    "application": app["name"],
    "status": "Launch requested successfully"
  }


def list_running_apps():
  processes = []
  for process in psutil.process_iter(
    ["pid", "name", "uids"]
  ):
    try:
      info = process.info
      if info["uids"].real != os.getuid():
        continue
      processes.append({
        "pid": info["pid"],
        "name": info["name"]
      })
    except (psutil.NoSuchProcess,
            psutil.AccessDenied, AttributeError):
      continue
  return processes


def require_wayland():
  session = os.environ.get("XDG_SESSION_TYPE", "")
  desktop = os.environ.get("XDG_CURRENT_DESKTOP", "")
  if session.lower() != "wayland":
    raise RuntimeError(
      "Wayland session is required."
    )
  if "gnome" not in desktop.lower():
    raise RuntimeError(
      "GNOME desktop is required."
    )


def _call_dbus(path, interface, method, *args):
  require_wayland()

  command = [
    "dbus-send",
    "--session",
    "--print-reply=literal",
    "--reply-timeout=4000",
    f"--dest={DBUS_DEST}",
    path,
    f"{interface}.{method}",
    *args
  ]

  try:
    result = subprocess.run(
      command,
      capture_output=True,
      text=True,
      timeout=DBUS_TIMEOUT,
      check=True
    )
    return result.stdout.strip()

  except subprocess.TimeoutExpired as error:
    raise RuntimeError(
      f"D-Bus operation timed out: {method}"
    ) from error

  except subprocess.CalledProcessError as error:
    raise RuntimeError(
      (error.stderr or "").strip()
      or f"D-Bus failed: {method}"
    ) from error

  except FileNotFoundError as error:
    raise RuntimeError("dbus-send is not installed.") from error


def call_dbus(method, *args):
  return _call_dbus(DBUS_PATH, DBUS_INTERFACE, method, *args)


def _checked_integer(value, name, minimum, maximum):
  if isinstance(value, bool):
    raise ValueError(f"{name} must be an integer")

  if isinstance(value, str):
    try:
      value = int(value, 10)
    except ValueError as error:
      raise ValueError(f"{name} must be an integer") from error

  if not isinstance(value, int):
    raise ValueError(f"{name} must be an integer")

  if not minimum <= value <= maximum:
    raise ValueError(f"{name} is out of range")

  return value


def encode_window_id(window_id):
  value = _checked_integer(window_id, "Window ID", 0, 4294967295)
  return f"uint32:{value}"


def read_dbus(method, *args):
  response = call_dbus(method, *args)
  try:
    return json.loads(response)
  except json.JSONDecodeError:
    raise RuntimeError(
      f"Invalid JSON response from {method}"
    )


def list_windows():
  windows = read_dbus("List")

  return [
    {
      "id": str(window["id"]),
      "title": window.get("title") or "",
      "application": window.get("wm_class") or "",
      "pid": window.get("pid"),
      "workspace": window.get("workspace"),
      "focus": bool(window.get("focus"))
    }
    for window in windows
  ]


def validate_window(window_id):
  normalized_id = encode_window_id(window_id).split(":", 1)[1]

  for window in list_windows():
    if window["id"] == normalized_id:
      return window

  raise ValueError(f"Window not found: {normalized_id}")


def close_app(window_id):
  window = validate_window(window_id)
  call_dbus(
    "Close",
    encode_window_id(window_id)
  )
  return {
    "window": window["title"],
    "action": "close",
    "status": "requested"
  }


def switch_window(window_id):
  window = validate_window(window_id)
  call_dbus(
    "Activate",
    encode_window_id(window_id)
  )
  return {
    "window": window["title"],
    "action": "switch",
    "status": "requested"
  }


def open_file(app_name, file_path):
  app = find_app(app_name)
  path = Path(file_path).expanduser().resolve()
  if not path.exists():
    raise FileNotFoundError(f"Path does not exist: {path}")
  if not path.is_file() and not path.is_dir():
    raise ValueError("Path is not a file or directory")
  subprocess.run(
    ["gio", "launch", app["path"], path.as_uri()],
    check=True,
    timeout=15
  )
  return {
    "application": app["name"],
    "file": str(path),
    "type": "directory" if path.is_dir() else "file",
    "status": "Open requested successfully"
  }


def manage_window(window_id, action):
  actions = {
    "maximize": ["Maximize"],
    "minimize": ["Minimize"],
    "restore": ["Unminimize", "Unmaximize", "Activate"]
  }
  action = action.lower().strip()
  if action not in actions:
    raise ValueError("Invalid window action.")
  window = validate_window(window_id)
  for method in actions[action]:
    call_dbus(
      method,
      encode_window_id(window_id)
    )
  return {
    "window": window["title"],
    "action": action,
    "status": "requested"
  }


def startup_directory():
  config_home = os.getenv(
    "XDG_CONFIG_HOME",
    str(Path.home() / ".config")
  )
  return Path(config_home) / "autostart"


def list_startup_apps():
  directory = startup_directory()
  return [
    file.name
    for file in directory.glob("*.desktop")
  ]


def manage_startup_app(app_name, action):
  if action not in ("enable", "disable"):
    raise ValueError("Invalid action")
  app = find_app(app_name)
  directory = startup_directory()
  directory.mkdir(parents=True, exist_ok=True)
  source = Path(app["path"])
  target = directory / f"nino-{source.name}"
  if action == "enable" and target.exists():
    return {"status": "Already enabled"}
  if action == "disable" and not target.exists():
    raise FileNotFoundError(
      "No Nino-managed startup entry"
    )
  answer = input(
    f'{action} startup for {app["name"]}? [y/N]: '
  )
  if answer.strip().lower() != "y":
    raise PermissionError("User canceled")
  if action == "enable":
    with target.open("x", encoding="utf-8") as file:
      file.write(source.read_text(encoding="utf-8"))
  else:
    target.unlink()
  return {
    "application": app["name"],
    "startup": action
  }


def call_nino_desktop(method, *args):
  response = _call_dbus(
    "/org/gnome/Shell/Extensions/NinoDesktop",
    "org.gnome.Shell.Extensions.NinoDesktop",
    method,
    *args
  )

  try:
    return json.loads(response)
  except json.JSONDecodeError as error:
    raise RuntimeError(
      f"Invalid JSON response from Nino Desktop: {method}"
    ) from error


def list_workspaces():
  return call_nino_desktop("ListWorkspaces")


def get_active_workspace():
  for workspace in list_workspaces():
    if workspace["active"]:
      return workspace
  return None


def switch_workspace(workspace_index):
  workspace_index = _checked_integer(
    workspace_index, "Workspace index", 0, 2147483647
  )
  if workspace_index not in [
    w["index"] for w in list_workspaces()
  ]:
    raise ValueError("Workspace not found")
  return call_nino_desktop(
    "SwitchWorkspace",
    f"uint32:{workspace_index}"
  )


def move_window_to_workspace(window_id, workspace_index):
  window = validate_window(window_id)
  workspace_index = _checked_integer(
    workspace_index, "Workspace index", 0, 2147483647
  )
  if workspace_index not in [
    w["index"] for w in list_workspaces()
  ]:
    raise ValueError("Workspace not found")
  call_dbus(
    "MoveToWorkspace",
    encode_window_id(window_id),
    f"uint32:{workspace_index}"
  )
  return {
    "window": window["title"],
    "workspace": workspace_index,
    "status": "Move requested"
  }


def list_monitors():
  return call_nino_desktop("ListMonitors")


def move_window_to_monitor(window_id, monitor_index):
  validate_window(window_id)
  monitor_index = _checked_integer(
    monitor_index, "Monitor index", 0, 2147483647
  )
  if monitor_index not in [
    m["index"] for m in list_monitors()
  ]:
    raise ValueError("Monitor not found")
  return call_nino_desktop(
    "MoveToMonitor",
    encode_window_id(window_id),
    f"uint32:{monitor_index}"
  )


def set_fullscreen(window_id, enabled):
  validate_window(window_id)
  if not isinstance(enabled, bool):
    raise ValueError("Enabled must be a boolean")
  value = "true" if enabled else "false"
  return call_nino_desktop(
    "SetFullscreen",
    encode_window_id(window_id),
    f"boolean:{value}"
  )


def get_active_window():
  return next(
    (window for window in list_windows() if window["focus"]),
    None
  )


def get_window_details(window_id):
  window = validate_window(window_id)
  details = read_dbus("Details", encode_window_id(window["id"]))

  return {
    **details,
    "id": window["id"],
    "title": window["title"]
  }


def get_window_title(window_id):
  return validate_window(window_id)["title"]


def resize_window(window_id, width, height):
  width = _checked_integer(width, "Width", 1, 2147483647)
  height = _checked_integer(height, "Height", 1, 2147483647)
  window = validate_window(window_id)

  call_dbus(
    "Resize",
    encode_window_id(window["id"]),
    f"uint32:{width}",
    f"uint32:{height}"
  )

  return {
    "window": window["title"],
    "width": width,
    "height": height,
    "status": "requested"
  }


def move_window(window_id, x, y):
  x = _checked_integer(x, "X coordinate", -2147483648, 2147483647)
  y = _checked_integer(y, "Y coordinate", -2147483648, 2147483647)
  window = validate_window(window_id)

  call_dbus(
    "Move",
    encode_window_id(window["id"]),
    f"int32:{x}",
    f"int32:{y}"
  )

  return {
    "window": window["title"],
    "x": x,
    "y": y,
    "status": "requested"
  }


def set_window_above(window_id, enabled):
  if not isinstance(enabled, bool):
    raise ValueError("Enabled must be a boolean")

  window = validate_window(window_id)
  method = "MakeAbove" if enabled else "UnmakeAbove"
  call_dbus(method, encode_window_id(window["id"]))

  return {
    "window": window["title"],
    "always_on_top": enabled,
    "status": "requested"
  }


def register_application_tools(registry):
  def register(function, description, parameters=None):
    parameters = parameters or {}
    declaration = {
      "name": function.__name__,
      "description": description
    }
    if parameters:
      declaration["parameters"] = {
        "type": "OBJECT",
        "properties": parameters,
        "required": list(parameters.keys())
      }
    registry.register(function, declaration)
  string = {"type": "STRING"}
  integer = {"type": "INTEGER"}
  boolean = {"type": "BOOLEAN"}
  # System information
  register(
    get_os,
    "Get operating system and desktop information"
  )
  # Application management
  register(
    list_installed_apps,
    "List discovered desktop applications"
  )
  register(
    open_app,
    "Launch an installed application",
    {"app_name": string}
  )
  register(
    list_running_apps,
    "List running user processes"
  )
  register(
    close_app,
    "Close the specified application window gracefully "
    "and immediately when requested by the user, "
    "without asking for additional confirmation. "
    "Preserve native unsaved-work warnings.",
    {"window_id": string}
  )
  register(
    open_file,
    "Open a local file or directory using "
    "the specified application",
    {
      "app_name": string,
      "file_path": string
    }
  )
  # Window information
  register(
    list_windows,
    "List graphical windows, IDs, application classes, focus, "
    "process IDs and workspaces under GNOME Wayland"
  )
  register(
    get_active_window,
    "Get the currently focused window"
  )
  register(
    get_window_details,
    "Get detailed information about a window",
    {"window_id": string}
  )
  register(
    get_window_title,
    "Get the title of a specified window",
    {"window_id": string}
  )
  # Window management
  register(
    switch_window,
    "Activate and focus a window by its ID",
    {"window_id": string}
  )
  register(
    manage_window,
    "Maximize, minimize or restore a window",
    {
      "window_id": string,
      "action": {
        "type": "STRING",
        "enum": ["maximize", "minimize", "restore"]
      }
    }
  )
  register(
    resize_window,
    "Resize a window to the specified width and height",
    {
      "window_id": string,
      "width": integer,
      "height": integer
    }
  )
  register(
    move_window,
    "Move a window to the specified screen coordinates",
    {
      "window_id": string,
      "x": integer,
      "y": integer
    }
  )
  register(
    set_window_above,
    "Enable or disable always-on-top for a window",
    {
      "window_id": string,
      "enabled": boolean
    }
  )
  register(
    set_fullscreen,
    "Enable or disable fullscreen mode for a window",
    {
      "window_id": string,
      "enabled": boolean
    }
  )
  # Workspace management
  register(
    list_workspaces,
    "List all available workspaces and their "
    "zero-based indexes"
  )
  register(
    get_active_workspace,
    "Get the currently active workspace"
  )
  register(
    switch_workspace,
    "Switch to a workspace using its zero-based index",
    {"workspace_index": integer}
  )
  register(
    move_window_to_workspace,
    "Move a window to another workspace "
    "using its zero-based index",
    {
      "window_id": string,
      "workspace_index": integer
    }
  )
  # Monitor management
  register(
    list_monitors,
    "List connected monitors, their dimensions, "
    "positions, indexes and primary status"
  )
  register(
    move_window_to_monitor,
    "Move a window to another monitor "
    "using its zero-based index",
    {
      "window_id": string,
      "monitor_index": integer
    }
  )
  # Startup application management
  register(
    list_startup_apps,
    "List user desktop startup entries"
  )
  register(
    manage_startup_app,
    "Enable or disable a Nino-managed startup entry",
    {
      "app_name": string,
      "action": {
        "type": "STRING",
        "enum": ["enable", "disable"]
      }
    }
  )
