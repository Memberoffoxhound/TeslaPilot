# Post-drive visuals: 3D GPS speed ribbon, no-GPS Model 3 speed bars, and 7-day stacked bar chart.
# Adapted from evpilotgo/openpilot (MIT License).
from __future__ import annotations

import math

import numpy as np

from openpilot.common.constants import CV
from openpilot.selfdrive.ui.tripstats.post_drive.model import Drive, Mode, Week
from openpilot.selfdrive.ui.tripstats.post_drive.shapes import disc, line, pack, polygon, quads, rounded, segments, triangles

COLORS = {
  Mode.YOU: (160, 160, 160),
  Mode.ENGAGED: (0, 255, 64),
  Mode.STEERING: (61, 139, 255),
  Mode.SPEED: (176, 108, 255),
}
COLOR_LIST = np.array([COLORS[m] for m in Mode])
WHITE = (255, 255, 255)
FULL_HEIGHT_MIN = 35 * CV.MPH_TO_MS

Rect = tuple[float, float, float, float]


def ease(v: float) -> float:
  v = min(max(v, 0.0), 1.0)
  return 4 * v ** 3 if v < 0.5 else 1 - (2 - 2 * v) ** 3 / 2


def mix(a: Rect, b: Rect, f: float) -> Rect:
  return tuple(x + (y - x) * f for x, y in zip(a, b, strict=True))


class Ribbon:
  POINTS = 240
  HEIGHT = 0.15
  PITCH = 0.5
  DISTANCE = 2.0
  DRIFT = 0.045
  TURN_TIME = 8.0
  TURN_START = 1.2
  RISE = 0.06

  def __init__(self, drive: Drive):
    assert drive.route is not None
    s = drive.s[drive.route_start:]
    self._s0, self._length = s[0], max(s[-1] - s[0], 1e-6)

    edges = np.linspace(s[0], s[-1], self.POINTS + 1)
    middle = (edges[1:] + edges[:-1]) / 2
    steady = drive.s + np.arange(len(drive.s)) * 1e-6
    speed = np.diff(edges) / np.maximum(np.diff(np.interp(edges, steady, drive.t)), 1e-3)
    at = np.concatenate((edges[:1], middle, edges[-1:]))
    self._part = (at - s[0]) / self._length
    self._height = np.concatenate(([0.0], speed, [0.0])) / max(float(speed.max()), FULL_HEIGHT_MIN)
    self._rgb = COLOR_LIST[drive.mode[np.clip(np.searchsorted(drive.s, at[1:]), 0, len(drive.s) - 1)]]
    self._takeovers = (drive.s[drive.takeovers[drive.takeovers >= max(drive.route_start, 1)] - 1] - s[0]) / self._length

    # Orient along principal axis with drive start on the left
    xy = np.column_stack([np.interp(at, s + np.arange(len(s)) * 1e-6, drive.route[:, i]) for i in range(2)])
    xy -= xy.mean(axis=0)
    axis = np.linalg.eigh(np.cov(xy.T))[1][:, 1]
    if np.dot(xy[-1] - xy[0], axis) < 0:
      axis = -axis
    xy = xy @ np.array([[axis[0], -axis[1]], [axis[1], axis[0]]])
    xy -= (xy.max(axis=0) + xy.min(axis=0)) / 2
    self._xy = xy / max(float(np.ptp(xy, axis=0).max()), 1e-6)

    both, height = np.concatenate((self._xy, self._xy)), np.concatenate((np.zeros(len(at)), self._height * self.HEIGHT))
    seen = np.concatenate([self._view(both, height, yaw) for yaw in (0.0, self.DRIFT * 3, self.DRIFT * 6)])
    self._low, self._high = seen.min(axis=0), seen.max(axis=0)

    reach, step = 1.5, 0.13
    n = np.arange(-11, 12) * step
    far = np.sqrt(reach ** 2 - n ** 2)
    self._grid = np.concatenate((np.stack((np.column_stack((n, -far)), np.column_stack((n, far))), axis=1),
                                 np.stack((np.column_stack((-far, n)), np.column_stack((far, n))), axis=1)))

  @classmethod
  def yaw(cls, t: float, turn_from: float) -> float:
    turning = max(t - turn_from, 0.0)
    if turning < cls.TURN_START:
      turned = turning ** 2 / (2 * cls.TURN_START)
    else:
      turned = turning - cls.TURN_START / 2
    return cls.DRIFT * t + (2 * math.pi / cls.TURN_TIME - cls.DRIFT) * turned

  def _view(self, xy: np.ndarray, height: np.ndarray, yaw: float) -> np.ndarray:
    across = xy[:, 0] * math.cos(yaw) - xy[:, 1] * math.sin(yaw)
    away = xy[:, 0] * math.sin(yaw) + xy[:, 1] * math.cos(yaw)
    cp, sp = math.cos(self.PITCH), math.sin(self.PITCH)
    scale = self.DISTANCE / (self.DISTANCE + away * cp - height * sp)
    return np.column_stack((across * scale, -(away * sp + height * cp) * scale))

  def draw(self, t: float, turn_from: float, progress: float, rect: Rect, width: float) -> None:
    x, y, w, h = rect
    yaw = self.yaw(t, turn_from)
    size = self._high - self._low
    k = min(w / max(float(size[0]), 1e-6), h / max(float(size[1]), 1e-6))
    center = np.array([x + w / 2, y + h / 2]) - (self._high + self._low) / 2 * k

    def screen(xy, height):
      return center + self._view(xy, height, yaw) * k

    grid = screen(self._grid.reshape(-1, 2), np.zeros(len(self._grid) * 2)).reshape(-1, 2, 2)
    segments(grid[:, 0], grid[:, 1], max(width * 0.35, 1.0), (30, 30, 30))

    floor = screen(self._xy, np.zeros(len(self._xy)))
    line(floor, width * 0.7, np.tile((56, 56, 56), (len(floor) - 1, 1)))

    done = (progress * (self._s0 + self._length) - self._s0) / self._length
    if done <= 0:
      return
    n = max(int(np.searchsorted(self._part, done, side="right")), 1)
    head = np.array([np.interp(done, self._part, self._xy[:, i]) for i in range(2)])
    xy, part = self._xy[:n], self._part[:n]
    rise = np.clip((done - part) / self.RISE, 0.0, 1.0) if progress < 1 else np.ones(n)
    height = self._height[:n] * self.HEIGHT * (1 - (1 - rise) ** 3)
    if done < 1:
      xy, height = np.concatenate((xy, head[None])), np.concatenate((height, [0.0]))
    low, top = screen(xy, np.zeros(len(xy))), screen(xy, height)
    rgb = self._rgb[:len(xy) - 1]
    quads(low[:-1], low[1:], top[1:], top[:-1], pack(rgb, 0.10), pack(rgb, 0.55))
    line(top, width, rgb)

    for at in self._takeovers[self._takeovers < done]:
      spot = np.array([[np.interp(at, self._part, self._xy[:, i]) for i in range(2)]])
      up = screen(spot, np.array([np.interp(at, part, height[:n])]))[0]
      disc(up[0], up[1] - width * 3.5, width * 1.7, WHITE)
    if done < 1:
      car_pt = screen(head[None], np.zeros(1))[0]
      disc(car_pt[0], car_pt[1], width * 5, WHITE, 0.25)
      disc(car_pt[0], car_pt[1], width * 2.2, WHITE)


# Model 3 Highland side silhouette in convex polygons, facing right
M3_BODY = np.array([
  (-52.0, -6.8), (-53.8, -11.5), (-53.5, -18.8), (-52.2, -22.3), (-45.0, -22.8),
  (22.5, -20.8), (36.0, -19.6), (46.5, -17.6), (52.2, -15.2), (54.0, -12.0),
  (52.8, -6.8), (46.0, -5.0), (-45.0, -5.0),
], dtype=float)
M3_CAB = np.array([
  (-44.5, -22.3), (-34.0, -26.5), (-23.0, -30.5), (-13.0, -33.0), (-4.0, -34.0),
  (3.5, -33.8), (9.5, -32.2), (16.5, -27.5), (24.5, -20.4), (-44.5, -20.4),
], dtype=float)
M3_WINDOWS = (
  np.array([(-33.0, -22.8), (-24.0, -27.2), (-15.0, -30.2), (-6.0, -31.5), (-2.8, -31.6), (-2.8, -22.0)], dtype=float),
  np.array([(-0.8, -31.6), (4.5, -31.3), (9.2, -29.8), (14.5, -26.2), (19.5, -21.7), (-0.8, -21.9)], dtype=float),
)
M3_BEAM = np.array([(52.5, -15.2), (170.0, -29.0), (170.0, -1.5), (52.5, -12.0)], dtype=float)
M3_WHEELS = ((-32.5, -8.2), (33.3, -8.2))


def draw_model3(x: float, y: float, scale: float, lights: bool) -> None:
  at = np.array([x, y])
  if lights:
    a, b, c, d = (at + M3_BEAM * scale)[:, None]
    quads(a, d, c, b, pack([WHITE], 0.5), pack([WHITE], 0.0))
  for shape, color in ((M3_BODY, WHITE), (M3_CAB, WHITE), (M3_WINDOWS[0], (0, 0, 0)), (M3_WINDOWS[1], (0, 0, 0))):
    polygon(at + shape * scale, color)
  for wx, wy in M3_WHEELS:
    for r, color in ((10.6, (0, 0, 0)), (7.6, (208, 208, 208)), (3.2, (0, 0, 0))):
      disc(x + wx * scale, y + wy * scale, r * scale, color)


CAP = np.linspace(math.pi, 2 * math.pi, 9)


def bars(x: np.ndarray, top: np.ndarray, w: float, h: np.ndarray, rgb: np.ndarray) -> None:
  r = np.minimum(w / 2, h)
  full, clear = pack(rgb, 1.0), pack(rgb, 0.0)
  left, right, low = x, x + w, top + h
  quads(np.column_stack((left, top + r)), np.column_stack((right, top + r)),
        np.column_stack((right, low)), np.column_stack((left, low)), full, full)
  arc = np.column_stack((np.cos(CAP), np.sin(CAP)))
  center = np.column_stack((x + w / 2, top + r))
  size = np.column_stack((np.full(len(x), w / 2), r))
  ring = center[:, None] + arc[None] * size[:, None]
  outer = ring + arc[None] * 0.7
  parts = len(CAP) - 1
  fan = np.stack((np.repeat(center[:, None], parts, axis=1), ring[:, :-1], ring[:, 1:]), axis=2)
  triangles(fan.reshape(-1, 2), np.repeat(full, parts * 3))
  quads(ring[:, :-1].reshape(-1, 2), ring[:, 1:].reshape(-1, 2),
        outer[:, 1:].reshape(-1, 2), outer[:, :-1].reshape(-1, 2),
        np.repeat(full, parts), np.repeat(clear, parts))


class Skyline:
  def __init__(self, drive: Drive, bar_count: int):
    n = max(min(bar_count, len(drive.t) - 1), 1)
    dur = max(float(drive.t[-1]), 1e-3)
    edges = np.linspace(0.0, dur, n + 1)
    self._at = (edges[1:] + edges[:-1]) / 2 / dur
    speed = np.diff(np.interp(edges, drive.t, drive.s)) / np.maximum(np.diff(edges), 1e-3)
    self._height = speed / max(float(speed.max()), FULL_HEIGHT_MIN)
    self._mode = drive.mode[np.clip(np.searchsorted(drive.t, self._at * dur), 0, len(drive.t) - 1)]
    if len(drive.takeovers):
      idx = (drive.t[np.maximum(drive.takeovers - 1, 0)] / dur * n).astype(int)
      self._takeovers = np.unique(np.minimum(idx, n - 1))
    else:
      self._takeovers = np.empty(0, int)
    self._mode[self._takeovers] = Mode.YOU
    self._rgb = COLOR_LIST[self._mode]

  def draw(self, progress: float, x0: float, x1: float, road_y: float, height: float, scale: float) -> list[tuple[float, float]]:
    n = len(self._at)
    step = (x1 - x0) / n
    base = road_y - 48 * scale
    x = x0 + step * np.arange(n) + step * 0.14
    w = min(step * 0.72, 40 * scale)
    x += (step * 0.72 - w) / 2

    a = np.clip((progress - self._at) * 14, 0.0, 1.0) if progress < 1 else np.ones(n)
    grow = 1 - (1 - a) ** 3 * np.cos(a * 5)
    passed = a > 0
    h = np.where(passed, np.maximum(self._height * height * grow, 4 * scale), 3 * scale)
    bars(x, base - h, w, h, np.where(passed[:, None], self._rgb, 32))

    line(np.array([[x0 - 16, road_y + 2 * scale], [x1 + 16, road_y + 2 * scale]]), max(2 * scale, 2.0), np.array([[74, 74, 74]]))
    shown = []
    for i in self._takeovers[passed[self._takeovers]]:
      cx = x[i] + w / 2
      disc(cx, base - h[i] - 10 * scale, 5 * scale, WHITE, float(a[i]))
      shown.append((float(cx), float(base - h[i] - 10 * scale)))
    half = 54 * scale
    draw_model3(x0 + half + (x1 - x0 - 2 * half) * progress, road_y, scale, progress < 1)
    return shown


class WeekBars:
  ORDER = (Mode.ENGAGED, Mode.STEERING, Mode.SPEED, Mode.YOU)
  SLOT, SLOT_TODAY, SLOT_AHEAD = (30, 30, 30), (52, 52, 52), (17, 17, 17)
  DARKEST = 0.38

  def __init__(self, week: Week):
    self._today = week.today
    self._parts = np.array([[day[m] for m in self.ORDER] for day in week.by_day], dtype=float)
    self._parts /= max(float(self._parts.sum(axis=1).max()), 1.0)

  def draw(self, t: float, x0: float, x1: float, base: float, height: float, width: float, room: float) -> list[tuple[float, float]]:
    step = (x1 - x0) / len(self._parts)
    radius, gap = width * 0.17, max(width * 0.03, 1.0)
    tops = []
    for i, parts in enumerate(self._parts):
      x = x0 + step * i + (step - width) / 2
      slot = self.SLOT_TODAY if i == self._today else self.SLOT if i < self._today else self.SLOT_AHEAD
      rounded(x, base - height, width, height, radius, radius, slot, slot)

      grow = 1 - (1 - min(max((t - 0.07 * i) / 0.7, 0.0), 1.0)) ** 3
      shown = [(m, part) for m, part in zip(self.ORDER, parts, strict=True) if part > 0]
      total = parts.sum() * (height - room) * grow
      y = float(base)
      for j, (m, part) in enumerate(shown):
        h = part * (height - room) * grow
        last = j == len(shown) - 1
        shade = [self.DARKEST + (1 - self.DARKEST) * min((base - at) / max(total, 1.0), 1.0) for at in (y - h, y)]
        color = np.array(COLORS[m])
        rounded(x, y - h, width, h - gap if j > 0 and h > 5 * gap else h,
                radius if last else 0, radius if j == 0 else 0, color * shade[0], color * shade[1])
        y -= h
      tops.append((x + width / 2, y))
    return tops
