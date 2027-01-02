# One drive, recorded frame by frame: distance, engaged distance, best stretch, 4-mode samples, RAM-only GPS.
# Pure: no openpilot imports. Constant memory for timeline; 1 Hz samples and GPS fixes stay in RAM only.
# Colors and priorities are comma connect's route timeline (src/components/Timeline/index.jsx, theme.js).
from __future__ import annotations

import math

import numpy as np

from openpilot.selfdrive.ui.tripstats.post_drive.model import Drive, Mode, build_route

N_BUCKETS = 160
BUCKET_S0 = 2.0              # first bucket length; doubles as the drive grows
MERGE_S = 3.0                # offroad shorter than this (onroad cycles) continues the same drive
MOVING_V = 0.15              # m/s: slower counts as stopped
SAMPLE_S = 1.0               # s between post-drive samples
GPS_MAX_ERROR = 50.0         # m
GPS_JUMP = 100.0             # m beyond distance driven before rejecting a fix
GPS_MAX_REJECTED = 5         # consecutive jumps reset earlier fixes

MANUAL, ENGAGED, OVERRIDE, PROMPT, CRITICAL, FLAG = range(6)
CODES = "meopcf"                 # stored per bucket; an unknown code (old "s", stopped) reads as MANUAL
COLORS = {                       # connect theme.js palette.states
  MANUAL: (0x17, 0x58, 0x86),    # drivingBlue: not engaged, the bar's background
  ENGAGED: (0x17, 0x86, 0x45),   # engagedGreen
  OVERRIDE: (0x91, 0x9b, 0x95),  # engagedGrey: state overriding / preEnabled
  PROMPT: (0xda, 0x6f, 0x25),    # alertOrange: alertStatus userPrompt
  CRITICAL: (0xc9, 0x22, 0x31),  # alertRed: alertStatus critical
  FLAG: (0xe3, 0xd7, 0x56),      # userBookmark (yellow500): a bookmark, drawn over everything
}

BOOKMARK_S = 1.0             # connect draws a bookmark 1 s wide

# cereal enum names, so this module needs no cereal import
_OVERRIDE_STATES = ("preEnabled", "overriding")


class Layers:
  def __init__(self) -> None:
    self._since: dict[int, tuple[float, str]] = {}
    self._bookmark: float | None = None
    self._in_bookmark = False

  def status(self, t: float, enabled: bool, state: str, alert_status: str, alert_type: str = "") -> int:
    alert = CRITICAL if alert_status == "critical" else PROMPT if alert_status == "userPrompt" else None
    now = {ENGAGED: "e" if enabled else None, OVERRIDE: state if state in _OVERRIDE_STATES else None,
           PROMPT: "a" if alert == PROMPT else None, CRITICAL: "a" if alert == CRITICAL else None}
    for layer, key in now.items():
      if key is None:
        self._since.pop(layer, None)
      elif layer not in self._since or self._since[layer][1] != key:
        self._since[layer] = (t, key)
    bookmark = alert_type.startswith("userBookmark")
    if bookmark and not self._in_bookmark:
      self._bookmark = t
    self._in_bookmark = bookmark
    if self._bookmark is not None and t - self._bookmark < BOOKMARK_S:
      return FLAG
    if not self._since:
      return MANUAL
    tie = (ENGAGED, PROMPT, CRITICAL, OVERRIDE)
    return max(self._since, key=lambda layer: (self._since[layer][0], tie.index(layer)))


class Timeline:
  def __init__(self, n: int = N_BUCKETS, bucket_s: float = BUCKET_S0) -> None:
    self.n = n
    self.bucket_s = bucket_s
    self.t = 0.0
    self.buckets = [[0.0] * 6 for _ in range(n)]

  def _compact(self) -> None:
    half = self.n // 2
    for i in range(half):
      a, b = self.buckets[2 * i], self.buckets[2 * i + 1]
      self.buckets[i] = [x + y for x, y in zip(a, b, strict=True)]
    for i in range(half, self.n):
      self.buckets[i] = [0.0] * 6
    self.bucket_s *= 2.0

  def add(self, status: int, dt: float) -> None:
    while dt > 0:
      idx = int(self.t // self.bucket_s)
      if idx >= self.n:
        self._compact()
        continue
      step = min(dt, (idx + 1) * self.bucket_s - self.t)
      step = max(step, 1e-9)
      self.buckets[idx][status] += step
      self.t += step
      dt -= step

  @staticmethod
  def dominant(b: list[float]) -> int:
    for st in (FLAG, CRITICAL, PROMPT):
      if b[st] > 0:
        return st
    return max((MANUAL, ENGAGED, OVERRIDE), key=lambda s: (b[s], s))

  def codes(self) -> str:
    used = min(self.n, int(-(-self.t // self.bucket_s))) if self.t > 0 else 0
    return "".join(CODES[self.dominant(self.buckets[i])] for i in range(used))


class DriveRecorder:
  def __init__(self) -> None:
    self.active = False
    self._reset()

  def _reset(self) -> None:
    self.m = self.e = 0.0
    self.dur = 0.0
    self.cur_m = self.best_m = 0.0
    self.mode_m = [0.0] * len(Mode)
    self.timeline = Timeline()
    self.layers = Layers()
    self.drive_id = ""
    self.start_wall = 0.0
    self._t: float | None = None
    self._off_since: float | None = None
    self._off_wall = 0.0
    self.last_v = 0.0
    self.shown = False
    self._sampled_at = 0.0
    self._mode_time = [0.0] * len(Mode)
    self._samples: list[tuple[float, float, int]] = [(0.0, 0.0, int(Mode.YOU))]
    self._fixes: list[tuple[float, float, float]] = []
    self._gps_spacing = 1.0
    self._rejected = 0

  def add_gps(self, lat: float, lon: float, accuracy: float) -> None:
    # RAM-only GPS fix for the 3D ribbon; never persisted to disk.
    if not self.active:
      return
    if not (0.0 <= accuracy <= GPS_MAX_ERROR and abs(lat) <= 90.0 and abs(lon) <= 180.0 and (lat, lon) != (0.0, 0.0)):
      return
    if self._fixes:
      last_s, last_lat, last_lon = self._fixes[-1]
      dlat = math.radians(lat - last_lat)
      dlon = math.radians((lon - last_lon + 180.0) % 360.0 - 180.0) * math.cos(math.radians(lat))
      away = math.hypot(dlat, dlon) * 6371000.0
      if away > (self.m - last_s) * 1.2 + GPS_JUMP:
        self._rejected += 1
        if self._rejected < GPS_MAX_REJECTED:
          return
        self._fixes.clear()
        self._gps_spacing = 1.0
    self._rejected = 0
    if self._fixes and self.m - self._fixes[-1][0] < self._gps_spacing:
      return
    if len(self._fixes) >= 4000:
      self._fixes = self._fixes[::2]
      self._gps_spacing = max(self._gps_spacing * 2.0, (self._fixes[-1][0] - self._fixes[0][0]) / 2000.0)
    self._fixes.append((self.m, lat, lon))

  def update(self, started: bool, now: float, wall: float, v_ego: float, enabled: bool,
             state: str = "", alert_status: str = "normal", alert_type: str = "",
             drive_id: str = "", mode: int | None = None) -> dict | None:
    if started:
      if not self.active:
        self._reset()
        self.active = True
        self.start_wall = wall
        self.drive_id = drive_id or f"t{int(wall)}"
      elif self._off_since is not None:
        self._off_since = None
        self._t = now
      elif drive_id and self.drive_id.startswith("t"):
        self.drive_id = drive_id
      dt = 0.0 if self._t is None else min(1.0, max(0.0, now - self._t))
      self._t = now
      self.last_v = v_ego
      m_idx = int(Mode.ENGAGED if enabled else Mode.YOU) if mode is None else int(mode)
      d = v_ego * dt if v_ego > MOVING_V else 0.0
      self.m += d
      self.dur += dt
      self.mode_m[m_idx] += d
      if enabled:
        self.e += d
        self.cur_m += d
        self.best_m = max(self.best_m, self.cur_m)
      else:
        self.cur_m = 0.0
      if dt > 0:
        self._mode_time[m_idx] += dt
        self.timeline.add(self.layers.status(self.dur, enabled, state, alert_status, alert_type), dt)
        if self.dur - self._sampled_at >= SAMPLE_S:
          self._sampled_at = self.dur
          self._samples.append((self.dur, self.m, self._mode_time.index(max(self._mode_time))))
          self._mode_time = [0.0] * len(Mode)
      return None
    if self.active:
      if self._off_since is None:
        self._off_since, self._off_wall = now, wall
      if now - self._off_since >= MERGE_S:
        self.active = False
        self._off_since = None
        return self.summary(self._off_wall)
    return None

  def build_post_drive(self) -> Drive | None:
    samples = list(self._samples)
    if self.dur > self._sampled_at:
      samples.append((self.dur, self.m, self._mode_time.index(max(self._mode_time))))
    if len(samples) < 2 or self.m <= 0:
      return None
    data = np.array(samples, dtype=float)
    moved = np.flatnonzero(np.diff(data[:, 1]) > 0)
    if len(moved) == 0:
      return None
    data = data[moved[0]:moved[-1] + 2]
    t = data[:, 0] - data[0, 0]
    s = data[:, 1]
    mode = data[:, 2].astype(int)
    if len(mode) > 1:
      mode[0] = mode[1]
    fixes = np.array(self._fixes, dtype=float).reshape(-1, 3)
    route = build_route(s, fixes[:, 0], fixes[:, 1], fixes[:, 2]) if len(fixes) else None
    return Drive(t, s, mode, *(route or (None, 0)))

  def summary(self, end_wall: float) -> dict:
    return {
      "id": self.drive_id, "start": self.start_wall, "end": end_wall, "dur": round(self.dur, 1),
      "m": round(self.m, 1), "e": round(self.e, 1), "best_m": round(self.best_m, 1),
      "modes": [round(x, 1) for x in self.mode_m],
      "tl": self.timeline.codes(), "shown": self.shown,
    }
