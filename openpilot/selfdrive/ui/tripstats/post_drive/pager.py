# Post-drive page controller: auto-advances every HOLD s until touched, then swipe or tap.
# Adapted from evpilotgo/openpilot (MIT License).
from __future__ import annotations

import math

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.selfdrive.ui.tripstats.post_drive.shapes import rounded

HOLD = 6.0


class Pager:
  def __init__(self, fps: int, width: float):
    self._width = width
    self._filter = FirstOrderFilter(0.0, 0.1, 1 / fps)
    self._press: tuple[float, float] | None = None
    self.reset(1, 0.0)

  def reset(self, pages: int, first_hold: float) -> None:
    self.pages = pages
    self._hold = first_hold
    self._to = 0
    self._filter.x = 0.0
    self._since: float | None = None
    self._touched = False
    self._press = None

  @property
  def page(self) -> int:
    return self._to % self.pages

  def _go(self, step: int) -> None:
    if self.pages > 1:
      self._to += step
      self._since = None
      self._hold = HOLD

  def press(self, x: float, y: float) -> None:
    self._press = (x, y)
    self._touched = True

  def release(self, x: float, y: float) -> tuple[float, float]:
    if self._press is None:
      return 0.0, 0.0
    start, self._press = self._press, None
    dx, dy = x - start[0], y - start[1]
    if abs(dx) > self._width * 0.075 and abs(dx) > abs(dy):
      self._go(1 if dx < 0 else -1)
    elif max(abs(dx), abs(dy)) < self._width * 0.028:
      self._go(-1 if self.page > 0 and x < self._width / 3 else 1)
    return dx, dy

  def update(self, now: float) -> list[tuple[int, float]]:
    if self._since is None:
      self._since = now
    elif not self._touched and now - self._since >= self._hold:
      self._go(1)
    at = self._filter.update(self._to)
    if abs(at - self._to) < 0.002:
      at = self._filter.x = float(self._to)
    left = math.floor(at)
    shown = [(left % self.pages, left - at)]
    if at > left:
      shown.append(((left + 1) % self.pages, left + 1 - at))
    return shown

  def draw_dots(self, x: float, y: float, r: float) -> None:
    if self.pages < 2:
      return
    at = self._filter.x % self.pages
    x -= r * (2 * (self.pages - 1) + 1.75)
    for i in range(self.pages):
      away = abs(at - i)
      on = max(0.0, 1 - min(away, self.pages - away))
      w = 3.5 * r * on
      shade = (102 + 153 * on,) * 3
      rounded(x - r, y - r, w + 2 * r, 2 * r, r, r, shade, shade)
      x += w + 4 * r
