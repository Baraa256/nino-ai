from .backend import AccessibilityBackend
from .config import *
from .exceptions import *

backend = AccessibilityBackend()


def list_accessible_applications(
  timeout=DEFAULT_SCAN_TIMEOUT
):
  return backend.list_applications(timeout)


def get_accessible_elements(
  pid,
  timeout=DEFAULT_SCAN_TIMEOUT
):
  return backend.scan_application(
    pid,
    timeout=timeout
  )


def find_accessible_elements(
  pid,
  query,
  role=None,
  exact=True,
  timeout=DEFAULT_SCAN_TIMEOUT
):
  return backend.scan_application(
    pid,
    query=query,
    role=role,
    exact=exact,
    timeout=timeout
  )


def read_accessible_text(
  pid,
  name,
  role=None,
  timeout=DEFAULT_SCAN_TIMEOUT
):
  return backend.read_text(
    pid,
    name,
    role,
    timeout
  )


def perform_accessible_action(
  pid,
  name,
  role,
  action_name="click",
  *,
  authorized=False,
  timeout=DEFAULT_SCAN_TIMEOUT
):
  return backend.perform_action(
    pid,
    name,
    role,
    action_name,
    authorized=authorized,
    timeout=timeout
  )