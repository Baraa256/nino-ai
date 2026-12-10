"""Vision configuration."""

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
