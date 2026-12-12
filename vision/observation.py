from threading import Lock, RLock
from time import monotonic, sleep
from math import isfinite

from .config import *
from .exceptions import *

from .models import (
  ObservationMode,
  ObservationResult,
  ObservationStatus
)

from .processing import (
  resize_frame,
  compare_frames
)


MODE_FPS = {
  ObservationMode.DISABLED: 0,
  ObservationMode.ON_DEMAND: 0,
  ObservationMode.PASSIVE: OBSERVATION_PASSIVE_FPS,
  ObservationMode.ACTIVE: OBSERVATION_ACTIVE_FPS,
  ObservationMode.INTERACTION: OBSERVATION_INTERACTION_FPS,
  ObservationMode.VERIFICATION: 0
}


class ObservationManager:
  def __init__(
    self,
    capture,
    latest_frame,
    screen_status,
    start_stream,
    stop_stream,
    stream_status
  ):
    self.capture = capture
    self.latest_frame = latest_frame

    self.screen_status = screen_status
    self.start_stream = start_stream
    self.stop_stream = stop_stream
    self.stream_status = stream_status

    self.lock = Lock()
    self.state_lock = RLock()

    self.mode = ObservationMode.DISABLED
    self.node_id = None
    self.session_handle = None

    self.generation = 0
    self.owns_stream = False

    self.observations = 0
    self.captures = 0
    self.cache_hits = 0
    self.failures = 0

  def reset(self):
    with self.state_lock:
      self.generation += 1

      self.mode = ObservationMode.DISABLED
      self.node_id = None
      self.session_handle = None
      self.owns_stream = False

  def check_generation(self, generation):
    with self.state_lock:
      if generation != self.generation:
        raise ObservationCancelledError(
          "Observation state changed"
        )

  def acquire_operation(self):
    if not self.lock.acquire(blocking=False):
      raise ObservationBusyError(
        "Another observation operation is running"
      )

  def set_mode(self, mode, node_id=None):
    mode = ObservationMode(mode)

    self.acquire_operation()

    try:
      with self.state_lock:
        generation = self.generation
        owned = self.owns_stream
        previous_session = self.session_handle

      status = self.screen_status()

      if mode != ObservationMode.DISABLED:
        if not status["active"]:
          raise ScreenSessionError(
            "Screen sharing is inactive"
          )

        streams = status["streams"]

        if node_id is None:
          if len(streams) != 1:
            raise ObservationError(
              "Specify a screen stream"
            )

          node_id = streams[0]["node_id"]

        if not any(
          stream["node_id"] == node_id
          for stream in streams
        ):
          raise ObservationError(
            "Invalid screen stream"
          )

      session_handle = (
        status["session_handle"]
        if status["active"]
        else None
      )

      streaming = self.stream_status()

      if streaming["running"]:
        if not (
          owned
          and previous_session == session_handle
        ):
          raise ObservationBusyError(
            "Streaming is controlled externally"
          )

        self.stop_stream()

      with self.state_lock:
        self.check_generation(generation)

        self.mode = ObservationMode.DISABLED
        self.node_id = None
        self.session_handle = None
        self.owns_stream = False

      fps = MODE_FPS[mode]
      started = False

      try:
        self.check_generation(generation)

        if fps > 0:
          self.start_stream(
            fps=fps,
            node_id=node_id
          )

          started = True

          if not self.stream_status()["running"]:
            raise ObservationError(
              "Streaming failed to start"
            )

        current = self.screen_status()

        if mode != ObservationMode.DISABLED:
          if (
            not current["active"]
            or current["session_handle"] != session_handle
          ):
            raise ObservationCancelledError(
              "Screen session changed"
            )

        with self.state_lock:
          self.check_generation(generation)

          self.mode = mode
          self.node_id = (
            node_id
            if mode != ObservationMode.DISABLED
            else None
          )

          self.session_handle = (
            session_handle
            if mode != ObservationMode.DISABLED
            else None
          )

          self.owns_stream = started
          self.generation += 1

      except Exception:
        if started:
          current = self.screen_status()

          if (
            current["active"]
            and current["session_handle"] == session_handle
          ):
            self.stop_stream()

        self.reset()
        raise

    finally:
      self.lock.release()

    return self.get_status()

  def get_status(self):
    with self.state_lock:
      return ObservationStatus(
        mode=self.mode,
        node_id=self.node_id,
        observations=self.observations,
        captures=self.captures,
        cache_hits=self.cache_hits,
        failures=self.failures
      )

  def get_valid_cached_frame(
    self,
    status,
    node_id,
    max_age
  ):
    try:
      frame = self.latest_frame()

      validate_observation_frame(
        frame,
        status,
        node_id,
        max_age
      )

      return frame

    except ScreenError:
      return None

  def capture_fresh_frame(
    self,
    session_handle,
    node_id,
    max_age,
    deadline,
    generation
  ):
    for _ in range(OBSERVATION_MAX_RETRIES):
      self.check_generation(generation)

      remaining = deadline - monotonic()

      if remaining < 0.1:
        raise ObservationTimeoutError(
          "Observation deadline reached"
        )

      status = self.screen_status()

      if (
        not status["active"]
        or status["session_handle"] != session_handle
      ):
        raise ObservationCancelledError(
          "Screen session changed"
        )

      frame = self.capture(
        node_id=node_id,
        timeout=remaining
      )

      with self.state_lock:
        self.captures += 1

      self.check_generation(generation)

      if monotonic() >= deadline:
        raise ObservationTimeoutError(
          "Capture exceeded observation deadline"
        )

      status = self.screen_status()

      if status["session_handle"] != session_handle:
        raise ObservationCancelledError(
          "Screen session changed"
        )

      try:
        validate_observation_frame(
          frame,
          status,
          node_id,
          max_age
        )

        return frame

      except StaleFrameError:
        continue

    raise StaleFrameError(
      "Unable to obtain a valid frame"
    )

  def observe(
    self,
    *,
    force=False,
    max_age=OBSERVATION_MAX_FRAME_AGE,
    timeout=OBSERVATION_TIMEOUT
  ):
    max_age = validate_number(
      max_age,
      "maximum frame age",
      0.01,
      30.0
    )

    timeout = validate_number(
      timeout,
      "observation timeout",
      0.1,
      OBSERVATION_MAX_TIMEOUT
    )

    started = monotonic()
    deadline = started + timeout

    self.acquire_operation()

    try:
      with self.state_lock:
        mode = self.mode
        node_id = self.node_id
        session_handle = self.session_handle
        generation = self.generation

      if mode == ObservationMode.DISABLED:
        raise ObservationError(
          "Observation is disabled"
        )

      status = self.screen_status()

      if (
        not status["active"]
        or status["session_handle"] != session_handle
      ):
        self.reset()

        raise ObservationCancelledError(
          "Screen session changed"
        )

      frame = None

      if not force:
        frame = self.get_valid_cached_frame(
          status,
          node_id,
          max_age
        )

      reused = frame is not None

      if frame is None:
        frame = self.capture_fresh_frame(
          session_handle,
          node_id,
          max_age,
          deadline,
          generation
        )

      if monotonic() >= deadline:
        raise ObservationTimeoutError(
          "Observation deadline reached"
        )

      age = validate_observation_frame(
        frame,
        self.screen_status(),
        node_id,
        max_age
      )

      with self.state_lock:
        self.check_generation(generation)

        self.observations += 1

        if reused:
          self.cache_hits += 1

        return ObservationResult(
          frame=frame,
          mode=mode,
          reused=reused,
          age_ms=age * 1000,
          elapsed_ms=(
            monotonic() - started
          ) * 1000
        )

    except Exception:
      with self.state_lock:
        self.failures += 1

      raise

    finally:
      self.lock.release()


def validate_number(
  value,
  name,
  minimum,
  maximum
):
  if (
    isinstance(value, bool)
    or not isinstance(value, (int, float))
    or not isfinite(value)
    or not minimum <= value <= maximum
  ):
    raise ValueError(f"Invalid {name}")

  return float(value)


def get_frame_age(frame):
  age = monotonic() - frame.monotonic_timestamp

  if age < 0:
    raise StaleFrameError(
      "Invalid frame timestamp"
    )

  return age


def validate_observation_frame(
  frame,
  status,
  node_id,
  max_age
):
  if frame is None:
    raise StaleFrameError(
      "No frame available"
    )

  if not status["active"]:
    raise ScreenSessionError(
      "Screen sharing is inactive"
    )

  if frame.session_handle != status["session_handle"]:
    raise StaleFrameError(
      "Frame belongs to another session"
    )

  if node_id is not None and frame.node_id != node_id:
    raise StaleFrameError(
      "Frame belongs to another stream"
    )

  streams = status["streams"]

  if not any(
    stream["node_id"] == frame.node_id
    for stream in streams
  ):
    raise StaleFrameError(
      "Frame stream is no longer authorized"
    )

  age = get_frame_age(frame)

  if age > max_age:
    raise StaleFrameError(
      f"Frame is too old: {age:.3f}s"
    )

  return age


def compare_observations(
  before,
  after,
  threshold=OBSERVATION_CHANGE_THRESHOLD
):
  threshold = validate_number(
    threshold,
    "change threshold",
    0.0,
    1.0
  )

  first = before.frame
  second = after.frame

  if (
    first.session_handle != second.session_handle
    or first.node_id != second.node_id
  ):
    raise ObservationError(
      "Cannot compare different screen sources"
    )

  if (
    first.width != second.width
    or first.height != second.height
  ):
    return {
      "changed": True,
      "difference": 1.0
    }

  first_image = resize_frame(
    first.image,
    max_width=OBSERVATION_MAX_COMPARISON_WIDTH
  )

  second_image = resize_frame(
    second.image,
    max_width=OBSERVATION_MAX_COMPARISON_WIDTH
  )

  difference = compare_frames(
    first_image,
    second_image
  )

  return {
    "changed": difference > threshold,
    "difference": difference
  }


def wait_for_change(
  manager,
  baseline,
  timeout=OBSERVATION_TIMEOUT,
  threshold=OBSERVATION_CHANGE_THRESHOLD,
  interval=OBSERVATION_POLL_INTERVAL
):
  timeout = validate_number(
    timeout,
    "timeout",
    0.1,
    OBSERVATION_MAX_TIMEOUT
  )

  interval = validate_number(
    interval,
    "polling interval",
    0.1,
    5.0
  )

  threshold = validate_number(
    threshold,
    "change threshold",
    0.0,
    1.0
  )

  deadline = monotonic() + timeout

  with manager.state_lock:
    generation = manager.generation

  while monotonic() < deadline:
    manager.check_generation(generation)

    remaining = deadline - monotonic()

    if remaining < 0.1:
      break

    current = manager.observe(
      force=True,
      timeout=remaining
    )

    manager.check_generation(generation)

    comparison = compare_observations(
      baseline,
      current,
      threshold
    )

    if comparison["changed"]:
      return current, comparison

    remaining = deadline - monotonic()

    if remaining > 0:
      sleep(min(interval, remaining))

  raise ObservationTimeoutError(
    "No significant visual change detected"
  )