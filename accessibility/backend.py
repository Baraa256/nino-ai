from collections import deque
from contextlib import contextmanager
from threading import Lock
from time import monotonic
from math import isfinite

from .config import *
from .exceptions import *
from .models import (
  ApplicationInfo,
  AccessibleElement,
  AccessibilityScan
)


class AccessibilityBackend:
  def __init__(self):
    self.api = None
    self.lock = Lock()

  def connect(self):
    if self.api is not None:
      return

    try:
      import gi

      gi.require_version("Atspi", "2.0")

      from gi.repository import Atspi

      Atspi.set_timeout(
        DBUS_TIMEOUT_MS,
        STARTUP_TIMEOUT_MS
      )

      status = Atspi.init()

      if status not in (0, 1):
        raise AccessibilityUnavailableError(
          f"AT-SPI initialization failed: {status}"
        )

      self.api = Atspi

    except Exception as error:
      raise AccessibilityUnavailableError(
        str(error)
      ) from error

  @contextmanager
  def operation(self, timeout):
    if (
      isinstance(timeout, bool)
      or not isinstance(timeout, (int, float))
      or not isfinite(timeout)
      or not 0 < timeout <= 30
    ):
      raise ValueError("Invalid timeout")

    if not self.lock.acquire(blocking=False):
      raise AccessibilityBusyError(
        "Another accessibility operation is running"
      )

    deadline = monotonic() + timeout

    try:
      self.connect()
      self.check_deadline(deadline)

      yield deadline

    except AccessibilityError:
      raise

    except Exception as error:
      raise AccessibilityError(
        str(error)
      ) from error

    finally:
      self.lock.release()

  def check_deadline(self, deadline):
    if monotonic() >= deadline:
      raise AccessibilityTimeoutError(
        "Accessibility operation timed out"
      )

  def call(self, deadline, function, *args):
    self.check_deadline(deadline)

    result = function(*args)

    self.check_deadline(deadline)

    return result

  def get_desktop(self, deadline):
    desktop = self.call(
      deadline,
      self.api.get_desktop,
      0
    )

    if desktop is None:
      raise AccessibilityUnavailableError(
        "Accessibility desktop unavailable"
      )

    return desktop

  def get_application_objects(self, deadline):
    desktop = self.get_desktop(deadline)

    count = self.call(
      deadline,
      desktop.get_child_count
    )

    if count > MAX_APPLICATIONS:
      raise AccessibilityError(
        "Application discovery limit exceeded"
      )

    for index in range(count):
      app = self.call(
        deadline,
        desktop.get_child_at_index,
        index
      )

      if app is not None:
        yield app

  def list_applications(
    self,
    timeout=DEFAULT_SCAN_TIMEOUT
  ):
    with self.operation(timeout) as deadline:
      applications = []

      for app in self.get_application_objects(deadline):
        name = self.call(
          deadline,
          app.get_name
        ) or ""

        pid = self.call(
          deadline,
          app.get_process_id
        )

        if pid > 0:
          applications.append(
            ApplicationInfo(
              name=name[:MAX_NAME_LENGTH],
              pid=pid
            )
          )

      return tuple(applications)

  def get_application(self, pid, deadline):
    if type(pid) is not int or pid <= 0:
      raise ValueError("Invalid application PID")

    matches = []

    for app in self.get_application_objects(deadline):
      current_pid = self.call(
        deadline,
        app.get_process_id
      )

      if current_pid == pid:
        matches.append(app)

    if not matches:
      raise ApplicationNotFoundError(
        f"Application {pid} not found"
      )

    if len(matches) != 1:
      raise AccessibilityError(
        "Application identity is ambiguous"
      )

    return matches[0]

  def get_states(self, node, deadline):
    states = self.call(
      deadline,
      node.get_state_set
    )

    state = self.api.StateType

    return {
      "enabled": states.contains(state.ENABLED),
      "sensitive": states.contains(state.SENSITIVE),
      "visible": states.contains(state.VISIBLE),
      "showing": states.contains(state.SHOWING),
      "focused": states.contains(state.FOCUSED),
      "checked": states.contains(state.CHECKED),
      "selected": states.contains(state.SELECTED),
      "editable": states.contains(state.EDITABLE),
      "defunct": states.contains(state.DEFUNCT),
      "active": states.contains(state.ACTIVE),
      "busy": states.contains(state.BUSY)
    }

  def get_actions(self, node, deadline):
    action = self.call(
      deadline,
      node.get_action_iface
    )

    if action is None:
      return ()

    count = self.call(
      deadline,
      action.get_n_actions
    )

    if count > MAX_ACTIONS:
      raise AccessibilityError(
        "Element action limit exceeded"
      )

    actions = []

    for index in range(count):
      name = self.call(
        deadline,
        action.get_action_name,
        index
      )

      actions.append(name or "")

    return tuple(actions)

  def describe_element(
    self,
    node,
    pid,
    path,
    states,
    deadline
  ):
    name = self.call(
      deadline,
      node.get_name
    ) or ""

    role = self.call(
      deadline,
      node.get_role_name
    ) or ""

    return AccessibleElement(
      application_pid=pid,
      path=path,

      name=name[:MAX_NAME_LENGTH],
      role=role,

      enabled=states["enabled"],
      sensitive=states["sensitive"],
      visible=states["visible"],
      showing=states["showing"],

      focused=states["focused"],
      checked=states["checked"],
      selected=states["selected"],
      editable=states["editable"],

      actions=self.get_actions(
        node,
        deadline
      )
    )

  def walk_tree(self, app, deadline, stats):
    queue = deque([(app, (), 0)])

    while queue:
      self.check_deadline(deadline)

      if stats["visited"] >= MAX_TREE_NODES:
        stats["truncated"] = True
        return

      node, path, depth = queue.popleft()

      stats["visited"] += 1

      states = self.get_states(
        node,
        deadline
      )

      if states["defunct"]:
        stats["truncated"] = True
        continue

      role = self.call(
        deadline,
        node.get_role
      )

      if role == self.api.Role.PASSWORD_TEXT:
        continue

      yield node, path, states

      count = self.call(
        deadline,
        node.get_child_count
      )

      if depth >= MAX_TREE_DEPTH:
        if count > 0:
          stats["truncated"] = True

        continue

      remaining = (
        MAX_TREE_NODES
        - stats["visited"]
        - len(queue)
      )

      if count > remaining:
        stats["truncated"] = True

      for index in range(min(count, remaining)):
        child = self.call(
          deadline,
          node.get_child_at_index,
          index
        )

        if child is None:
          stats["truncated"] = True
          continue

        queue.append((
          child,
          path + (index,),
          depth + 1
        ))

  def scan_application(
    self,
    pid,
    query=None,
    role=None,
    exact=True,
    timeout=DEFAULT_SCAN_TIMEOUT
  ):
    started = monotonic()

    if query is not None:
      if not isinstance(query, str) or not query.strip():
        raise ValueError("Invalid search query")

    stats = {
      "visited": 0,
      "truncated": False
    }

    elements = []

    with self.operation(timeout) as deadline:
      app = self.get_application(
        pid,
        deadline
      )

      try:
        for node, path, states in self.walk_tree(
          app,
          deadline,
          stats
        ):
          if not (
            states["visible"]
            and states["showing"]
          ):
            continue

          if query is not None:
            name = self.call(
              deadline,
              node.get_name
            ) or ""

            if not matches_text(name, query, exact):
              continue

          if role is not None:
            current_role = self.call(
              deadline,
              node.get_role_name
            )

            if current_role != role:
              continue

          if len(elements) >= MAX_RESULTS:
            stats["truncated"] = True
            break

          elements.append(
            self.describe_element(
              node,
              pid,
              path,
              states,
              deadline
            )
          )

      except AccessibilityTimeoutError:
        stats["truncated"] = True

    return AccessibilityScan(
      elements=tuple(elements),
      visited_nodes=stats["visited"],
      elapsed_ms=(
        monotonic() - started
      ) * 1000,
      truncated=stats["truncated"]
    )

  def resolve_unique(
    self,
    pid,
    name,
    role,
    deadline
  ):
    if not isinstance(name, str) or not name.strip():
      raise ValueError("Invalid element name")

    app = self.get_application(
      pid,
      deadline
    )

    stats = {
      "visited": 0,
      "truncated": False
    }

    matches = []

    for node, path, states in self.walk_tree(
      app,
      deadline,
      stats
    ):
      if not (
        states["visible"]
        and states["showing"]
      ):
        continue

      current_name = self.call(
        deadline,
        node.get_name
      ) or ""

      if not matches_text(current_name, name):
        continue

      current_role = self.call(
        deadline,
        node.get_role_name
      )

      if role is not None and current_role != role:
        continue

      matches.append((node, path))

      if len(matches) > 1:
        raise AmbiguousElementError(
          f"Multiple elements named {name}"
        )

    if stats["truncated"]:
      raise AccessibilityError(
        "Incomplete search: uniqueness not established"
      )

    if not matches:
      raise ElementNotFoundError(name)

    return matches[0]

  def read_text(
    self,
    pid,
    name,
    role=None,
    timeout=DEFAULT_SCAN_TIMEOUT
  ):
    with self.operation(timeout) as deadline:
      node, _ = self.resolve_unique(
        pid,
        name,
        role,
        deadline
      )

      text = self.call(
        deadline,
        node.get_text_iface
      )

      if text is None:
        raise AccessibilityError(
          "Element does not expose a text interface"
        )

      count = self.call(
        deadline,
        text.get_character_count
      )

      return self.call(
        deadline,
        self.api.Text.get_text,
        text,
        0,
        min(count, MAX_TEXT_LENGTH)
      )

  def require_active_window(
    self,
    node,
    deadline
  ):
    current = node

    for _ in range(MAX_TREE_DEPTH + 1):
      if current is None:
        break

      role = self.call(
        deadline,
        current.get_role
      )

      if role in (
        self.api.Role.FRAME,
        self.api.Role.DIALOG,
        self.api.Role.WINDOW
      ):
        states = self.get_states(
          current,
          deadline
        )

        if not states["active"]:
          raise AccessibilityActionError(
            "Target window is not active"
          )

        return

      current = self.call(
        deadline,
        current.get_parent
      )

    raise AccessibilityActionError(
      "Could not establish active window"
    )

  def perform_action(
    self,
    pid,
    name,
    role,
    action_name="click",
    *,
    authorized=False,
    timeout=DEFAULT_SCAN_TIMEOUT
  ):
    if authorized is not True:
      raise AccessibilityActionError(
        "Action authorization required"
      )

    if action_name not in ALLOWED_ACTIONS:
      raise AccessibilityActionError(
        "Unsupported action"
      )

    with self.operation(timeout) as deadline:
      node, _ = self.resolve_unique(
        pid,
        name,
        role,
        deadline
      )

      self.require_active_window(
        node,
        deadline
      )

      node.clear_cache()

      states = self.get_states(
        node,
        deadline
      )

      if not (
        states["sensitive"]
        and states["visible"]
        and states["showing"]
      ) or states["defunct"] or states["busy"]:
        raise AccessibilityActionError(
          "Element is not actionable"
        )

      current_name = self.call(
        deadline,
        node.get_name
      ) or ""

      current_role = self.call(
        deadline,
        node.get_role_name
      )

      if (
        not matches_text(current_name, name)
        or current_role != role
      ):
        raise AccessibilityActionError(
          "Target element changed"
        )

      actions = self.get_actions(
        node,
        deadline
      )

      indices = [
        index
        for index, value in enumerate(actions)
        if value == action_name
      ]

      if len(indices) != 1:
        raise AccessibilityActionError(
          "Action missing or ambiguous"
        )

      action = self.call(
        deadline,
        node.get_action_iface
      )

      self.check_deadline(deadline)

      if not action.do_action(indices[0]):
        raise AccessibilityActionError(
          "Application rejected the action"
        )

      return {
        "accepted": True,
        "verified": False,
        "application_pid": pid,
        "element": name,
        "action": action_name
      }


def matches_text(value, query, exact=True):
  value = value.casefold().strip()
  query = query.casefold().strip()

  if exact:
    return value == query

  return query in value