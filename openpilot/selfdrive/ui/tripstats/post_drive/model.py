# Post-drive data model: 4-mode tracking, takeovers, GPS route projection, and weekly totals.
# Adapted from evpilotgo/openpilot (MIT License).
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from enum import IntEnum

import numpy as np

PARKING_DISTANCE = 500.0  # m: taking over this close to the end is parking, not a takeover
ROUTE_MIN_FIXES = 5
ROUTE_MIN_COVERAGE = 0.8
ROUTE_MAX_HOLE = 0.25
ROUTE_MIN_SIZE = 100.0


class Mode(IntEnum):
  YOU = 0
  ENGAGED = 1
  STEERING = 2  # MADS steering only
  SPEED = 3     # longitudinal only


def drive_mode(enabled: bool, mads_available: bool = False, mads_enabled: bool = False, mads_paused: bool = False) -> Mode:
  steering = (mads_enabled and not mads_paused) if mads_available else enabled
  if enabled:
    return Mode.ENGAGED if steering else Mode.SPEED
  return Mode.STEERING if steering else Mode.YOU


def find_takeovers(s: np.ndarray, mode: np.ndarray) -> np.ndarray:
  if len(mode) < 2:
    return np.empty(0, int)
  taken = np.flatnonzero((mode[1:] == Mode.YOU) & (mode[:-1] != Mode.YOU)) + 1
  if len(taken) and not (mode[taken[-1]:] != Mode.YOU).any() and s[-1] - s[taken[-1] - 1] < PARKING_DISTANCE:
    taken = taken[:-1]
  return taken


def build_route(s: np.ndarray, fix_s: np.ndarray, lat: np.ndarray, lon: np.ndarray) -> tuple[np.ndarray, int] | None:
  if len(fix_s) < ROUTE_MIN_FIXES or len(s) == 0 or s[-1] <= 0:
    return None
  if not (np.isfinite(lat).all() and np.isfinite(lon).all()):
    return None
  fix_s, first = np.unique(fix_s, return_index=True)
  if len(fix_s) < ROUTE_MIN_FIXES:
    return None
  holes = np.diff(fix_s, prepend=0.0, append=s[-1])
  if (fix_s[-1] - fix_s[0]) / s[-1] < ROUTE_MIN_COVERAGE or holes.max() / s[-1] > ROUTE_MAX_HOLE:
    return None
  lat, lon = lat[first], np.unwrap(lon[first], period=360.0)
  north = np.radians(lat - lat[0]) * 6371000.0
  east = np.radians(lon - lon[0]) * 6371000.0 * math.cos(math.radians(lat[0]))
  if max(float(np.ptp(north)), float(np.ptp(east))) < ROUTE_MIN_SIZE:
    return None
  start = int(np.searchsorted(s, fix_s[0]))
  if start >= len(s):
    return None
  return np.column_stack((np.interp(s[start:], fix_s, east), np.interp(s[start:], fix_s, north))), start


@dataclass
class Drive:
  t: np.ndarray
  s: np.ndarray
  mode: np.ndarray
  route: np.ndarray | None = None
  route_start: int = 0
  takeovers: np.ndarray = field(default_factory=lambda: np.empty(0, int))

  def __post_init__(self) -> None:
    self.ds = np.diff(self.s, prepend=self.s[0])
    self.takeovers = find_takeovers(self.s, self.mode)
    stretch, self._longest = 0.0, np.zeros(len(self.s))
    for i, ds in enumerate(self.ds):
      stretch = stretch + ds if self.mode[i] != Mode.YOU else 0.0
      self._longest[i] = max(self._longest[i - 1] if i else 0.0, stretch)
    self._by_mode = {m: np.cumsum(np.where(self.mode == m, self.ds, 0.0)) for m in Mode}

  @property
  def distance(self) -> float:
    return float(self.s[-1])

  @property
  def duration(self) -> float:
    return float(self.t[-1])

  def at(self, i: int) -> dict[str, float]:
    return {
      "distance": float(self.s[i]),
      "duration": float(self.t[i]),
      "longest": float(self._longest[i]),
      "takeovers": int(np.count_nonzero(self.takeovers <= i)),
      **{m.name.lower(): float(self._by_mode[m][i]) for m in Mode},
    }

  @property
  def at_end(self) -> dict[str, float]:
    return self.at(len(self.s) - 1)

  def modes(self) -> list[Mode]:
    return [m for m in (Mode.ENGAGED, Mode.STEERING, Mode.SPEED, Mode.YOU) if self._by_mode[m][-1] > 0]


@dataclass
class Week:
  days: list[date]
  today: int
  by_day: list[dict[Mode, float]]
  drives: int
  duration: float

  @property
  def by_mode(self) -> dict[Mode, float]:
    return {m: sum(day[m] for day in self.by_day) for m in Mode}

  @property
  def distance(self) -> float:
    return sum(self.by_mode.values())


def drive_from_summary(summary: dict) -> Drive | None:
  # Reconstruct a no-GPS Drive from a persisted summary dict for missed-trip recovery.
  m = float(summary.get("m") or 0.0)
  dur = max(float(summary.get("dur") or 0.0), 1.0)
  if m <= 0:
    return None
  raw = summary.get("modes")
  if isinstance(raw, list | tuple) and len(raw) == len(Mode):
    parts = [max(0.0, float(x)) for x in raw]
  else:
    e = min(m, max(0.0, float(summary.get("e") or 0.0)))
    parts = [max(0.0, m - e), e, 0.0, 0.0]
  total = sum(parts)
  if total <= 0:
    parts, total = [m, 0.0, 0.0, 0.0], m
  order = (Mode.ENGAGED, Mode.STEERING, Mode.SPEED, Mode.YOU)
  t_pts, s_pts, modes = [0.0], [0.0], [int(Mode.YOU)]
  t_cur = s_cur = 0.0
  for mode in order:
    dist = parts[int(mode)]
    if dist <= 0:
      continue
    dt = dur * (dist / total)
    steps = max(1, int(round(dt / max(dur / 32.0, 1.0))))
    for _ in range(steps):
      t_cur += dt / steps
      s_cur += dist / steps
      t_pts.append(t_cur)
      s_pts.append(s_cur)
      modes.append(int(mode))
  if len(modes) > 1:
    modes[0] = modes[1]
  return Drive(np.array(t_pts, dtype=float), np.array(s_pts, dtype=float), np.array(modes, dtype=int))
