class AccessibilityError(Exception):
  pass


class AccessibilityUnavailableError(AccessibilityError):
  pass


class AccessibilityTimeoutError(AccessibilityError):
  pass


class AccessibilityBusyError(AccessibilityError):
  pass


class ApplicationNotFoundError(AccessibilityError):
  pass


class ElementNotFoundError(AccessibilityError):
  pass


class AmbiguousElementError(AccessibilityError):
  pass


class AccessibilityActionError(AccessibilityError):
  pass