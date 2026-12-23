# Trip summary card (DriveSummary): the onroad page's content in Park or offroad.
# begin() when a trip ends: it slides in over ENTER_S and stays the onroad page's content until
# clear() (the next drive), so swiping back from home shows it again. update() returns True once,
# SHOW_S after begin, if it's still in view: time for the stock scroll to home.
# Numbers from tripstats.view(): Day / Week include this trip.
from __future__ import annotations

import itertools
import time

import raylib_nb as rl

from openpilot.selfdrive.ui import tripstats as ts
from openpilot.selfdrive.ui.tripstats import card as tc
from openpilot.selfdrive.ui.tripstats.recorder import COLORS
from openpilot.selfdrive.ui.mici.widgets.trip_row import draw_trip_block, fmt_trip
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached

ENTER_S = 0.28            # slide in from above, cubic ease-out, never past the top
PAD = 18
BADGE_GAP = 14
UNIT_GAP = 2
HEADLINE = "trip summary"
LAST_HEADLINE = "last trip summary"        # at start, for a trip whose card never came up (power cut at ignition off)
HEAD_SIZE, HEAD_Y = 62, 2          # alert text1 is 70-82 Inter Bold; 62 leaves room for the stats
HEAD_MIN = 50                      # smallest a long headline shrinks to
VAL_SIZE, UNIT_SIZE, LBL_SIZE = 46, 24, 22
VAL_MIN = 34                       # smallest the values shrink to
VAL_Y, LBL_Y = 80, 130
TL_Y, TL_H = 161, 18
TRIP_Y = 189
WHITE = (255, 255, 255)
ASCENT = 0.80              # Inter baseline as a fraction of the raylib font size (x FONT_SCALE in draw)


def _col(rgb, a: float) -> rl.Color:
  return rl.Color(rgb[0], rgb[1], rgb[2], max(0, min(255, int(255 * a))))


VALUE_COL, DIM_COL = _col(WHITE, 1.0), _col(WHITE, 0.8)
TRACK_COL = _col(WHITE, 0.15)
# comma connect Timeline's statusGradient.
SHADE_STOPS = ((0.0, _col((0, 0, 0), 0.0)), (0.04, _col((0, 0, 0), 0.0)), (0.10, _col(WHITE, 0.025)),
               (0.25, _col((0, 0, 0), 0.1)), (1.0, _col((0, 0, 0), 0.4)))
RUN_COLS = {st: _col(rgb, 1.0) for st, rgb in COLORS.items()}


def draw_check_badge(cx: float, cy: float, r: float, rgb) -> None:
  rl.draw_circle_v(rl.Vector2(cx, cy), r, _col(rgb, 1.0))
  t = max(3.0, r * 0.22)
  p1 = rl.Vector2(cx - r * 0.45, cy + r * 0.02)
  p2 = rl.Vector2(cx - r * 0.12, cy + r * 0.36)
  p3 = rl.Vector2(cx + r * 0.48, cy - r * 0.32)
  white = _col(WHITE, 1.0)
  rl.draw_line_ex(p1, p2, t, white)
  rl.draw_line_ex(p2, p3, t, white)
  rl.draw_circle_v(p2, t / 2, white)


def slide_y(t: float, h: float) -> float:
  p = min(1.0, max(0.0, t / ENTER_S))
  return -h * (1.0 - p) ** 3


class DriveSummaryCard:
  def __init__(self):
    self.drive: dict | None = None
    self.last = False
    self._head = HEADLINE
    self._shown_at = 0.0
    self._holding = False
    self._cols: list[tuple[str, str, str]] = []
    self._slots: list[tuple[float, float, float]] = []
    self._slots_w = -1.0
    self._val_size, self._unit_size = VAL_SIZE, UNIT_SIZE
    self._runs: list[tuple[int, int, int]] = []
    self._n_buckets = 0
    self._today = ("day", "")
    self._week = ("week", "")

  def begin(self, last: bool = False) -> bool:
    # The trip just ended (last: the stored trip whose card never came up): True if the card is up.
    try:
      params = ui_state.params
      drive = ts.missed_trip(params) if last else ts.due_summary(params)
      if drive is None:
        return False
      self._load_texts(drive, ts.view(params, drive if last else None))
      ts.mark_shown(params, drive if last else None)
    except Exception:
      return False
    self.drive, self.last, self._head = drive, last, LAST_HEADLINE if last else HEADLINE
    self._shown_at, self._holding = time.monotonic(), True
    return True

  def clear(self) -> None:
    self.drive, self.last, self._holding = None, False, False

  def update(self, in_view: bool) -> bool:
    if not self._holding:
      return False
    t = time.monotonic() - self._shown_at
    if t >= ts.SHOW_S or (not in_view and t > ENTER_S):   # time's up, or tapped / swiped away
      self._holding = False
      return in_view
    return False

  def render(self, rect: rl.Rectangle) -> bool:
    if self.drive is None:
      return False
    self.draw(rect.x, rect.y + slide_y(time.monotonic() - self._shown_at, rect.height), rect.width, rect.height)
    return True

  def _load_texts(self, drive: dict, st: dict) -> None:
    metric = bool(ui_state.is_metric)
    self._cols = tc.card_columns(drive, st["streak_days"], metric)
    self._slots_w = -1.0
    tl = str(drive.get("tl") or "")
    self._runs, self._n_buckets = tc.timeline_runs(tl), len(tl)
    self._today = ("day", fmt_trip(st["today_m"], st["today_e"], metric))
    self._week = ("week", fmt_trip(st["week_m"], st["week_e"], metric))

  def draw(self, x: float, y: float, w: float, h: float) -> None:
    rl.draw_rectangle(int(x), int(y), int(w), int(h), rl.BLACK)   # opaque, over the camera in Park

    bold = gui_app.font(FontWeight.DISPLAY)
    roman = gui_app.font(FontWeight.ROMAN)
    cx = x + PAD

    br = HEAD_SIZE * 0.30
    hs, hw = HEAD_SIZE, measure_text_cached(bold, self._head, HEAD_SIZE).x
    room = w - 2 * PAD - BADGE_GAP - 2 * br
    while hw > room and hs > HEAD_MIN:   # a long headline ("last trip summary") shrinks to clear the badge
      hs -= 2
      hw = measure_text_cached(bold, self._head, hs).x
    rl.draw_text_ex(bold, self._head, rl.Vector2(cx, y + HEAD_Y + (HEAD_SIZE - hs) * ASCENT * 1.16), hs, 0, VALUE_COL)  # same baseline
    bcx = min(cx + hw + BADGE_GAP + br, x + w - PAD - br)
    draw_check_badge(bcx, y + HEAD_Y + HEAD_SIZE * 1.16 * 0.56, br, tc.accent_rgb())

    # Center each value and unit above its label.
    ls = LBL_SIZE
    ly = y + LBL_Y
    if self._slots_w != w:
      self._slots_w = w
      avail = w - 2 * PAD

      def slots_at(cols, vs, us):
        return tc.column_slots(cols, avail,
                               lambda v, u: measure_text_cached(bold, v, vs).x + (UNIT_GAP + measure_text_cached(bold, u, us).x if u else 0),
                               lambda lbl: measure_text_cached(roman, lbl, ls).x)

      vs, us = VAL_SIZE, UNIT_SIZE
      self._slots = slots_at(self._cols, vs, us)
      cols = self._cols[:len(self._slots)]   # keep the columns picked at full size; never shrink to win back day streak
      while vs > VAL_MIN and not tc.columns_fit(self._slots, avail):   # 3 wide columns can overflow; shrink until they fit
        vs -= 2
        us = round(vs * UNIT_SIZE / VAL_SIZE)
        self._slots = slots_at(cols, vs, us)
      self._val_size, self._unit_size = vs, us
    vs, us = self._val_size, self._unit_size
    vy = y + VAL_Y + (VAL_SIZE - vs) * ASCENT * 1.16   # same baseline when shrunk
    for (v, u, lbl), (center, vw, lw) in zip(self._cols, self._slots, strict=False):
      sx = x + PAD + center
      v0 = sx - vw / 2
      rl.draw_text_ex(bold, v, rl.Vector2(v0, vy), vs, 0, VALUE_COL)
      if u:
        ux = v0 + measure_text_cached(bold, v, vs).x + UNIT_GAP
        uy = vy + (vs - us) * ASCENT * 1.16
        rl.draw_text_ex(bold, u, rl.Vector2(ux, uy), us, 0, DIM_COL)
      rl.draw_text_ex(roman, lbl, rl.Vector2(sx - lw / 2, ly), ls, 0, DIM_COL)

    self.draw_timeline(x + PAD, y + TL_Y, w - 2 * PAD, TL_H, self._runs, self._n_buckets)
    draw_trip_block(roman, bold, x + PAD, y + TRIP_Y, w - 2 * PAD, self._today, self._week)

  @staticmethod
  def draw_timeline(x: float, y: float, w: float, h: float, runs: list[tuple[int, int, int]], n: int) -> None:
    # connect-style status bar: round caps in the first / last run's color, runs drawn square between
    # the caps' centers, so even a run thinner than the cap keeps the pill shape.
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, w, h), 1.0, 8, TRACK_COL)
    if n == 0:
      return
    r = h / 2
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, h, h), 1.0, 8, RUN_COLS[runs[0][0]])
    rl.draw_rectangle_rounded(rl.Rectangle(x + w - h, y, h, h), 1.0, 8, RUN_COLS[runs[-1][0]])
    lo, hi = x + r, x + w - r
    for st, start, length in runs:
      x0 = max(lo, round(x + w * start / n))
      x1 = min(hi, round(x + w * (start + length) / n))
      if x1 > x0:
        rl.draw_rectangle_rec(rl.Rectangle(x0, y, max(1, x1 - x0), h), RUN_COLS[st])
    # connect's status gradient over the runs, darker toward the bottom
    for (f0, c0), (f1, c1) in itertools.pairwise(SHADE_STOPS):
      y0, y1 = round(y + h * f0), round(y + h * f1)
      if y1 > y0:
        rl.draw_rectangle_gradient_v(int(x + r), y0, int(w - 2 * r), y1 - y0, c0, c1)
