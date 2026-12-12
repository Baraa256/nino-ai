from dataclasses import dataclass, asdict


@dataclass(frozen=True)
class ApplicationInfo:
  name: str
  pid: int

  def metadata(self):
    return asdict(self)


@dataclass(frozen=True)
class AccessibleElement:
  application_pid: int
  path: tuple[int, ...]

  name: str
  role: str

  enabled: bool
  sensitive: bool
  visible: bool
  showing: bool

  focused: bool
  checked: bool
  selected: bool
  editable: bool

  actions: tuple[str, ...]

  def metadata(self):
    return asdict(self)


@dataclass(frozen=True)
class AccessibilityScan:
  elements: tuple[AccessibleElement, ...]

  visited_nodes: int
  elapsed_ms: float
  truncated: bool

  def metadata(self):
    return asdict(self)