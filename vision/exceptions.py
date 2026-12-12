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


class OCRError(ScreenError):
  pass


class OCRTimeoutError(OCRError):
  pass


class OCRBusyError(OCRError):
  pass


class ObservationError(ScreenError):
  pass


class ObservationTimeoutError(ObservationError):
  pass


class ObservationBusyError(ObservationError):
  pass


class ObservationCancelledError(ObservationError):
  pass


class StaleFrameError(ObservationError):
  pass