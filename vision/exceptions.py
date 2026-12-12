"""Vision exception hierarchy."""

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


class ScreenGeometryError(ScreenError):
  pass


class CoordinateMappingError(ScreenGeometryError):
  pass