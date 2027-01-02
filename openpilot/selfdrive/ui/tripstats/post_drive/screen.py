# Comma 4 (536x240) 3-page post-drive overlay: 3D route / Model 3 skyline, 2x2 stats, and 7-day chart.
# Adapted from evpilotgo/openpilot (MIT License).
from __future__ import annotations

import numpy as np
import raylib_nb as rl

from openpilot.common.constants import CV
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.tripstats.post_drive.model import Drive, Mode, Week
from openpilot.selfdrive.ui.tripstats.post_drive.pager import HOLD, Pager
from openpilot.selfdrive.ui.tripstats.post_drive.scenes import Ribbon, Skyline, WeekBars, ease, mix
from openpilot.selfdrive.ui.tripstats.post_drive.shapes import rounded
from openpilot.selfdrive.ui.ui_state import device, ui_state
from openpilot.system.ui.lib.application import FONT_SCALE, FontWeight, MouseEvent, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets.nav_widget import NavWidget

GREY = (180, 180, 180)
LIGHT = (205, 205, 205)
WHITE = (255, 255, 255)
BASELINE = 0.969 / 1.21 * FONT_SCALE


def text(weight: FontWeight, string: str, x: float, baseline: float, size: int, rgb=WHITE, alpha: float = 1.0, align: float = 0.0) -> float:
  font = gui_app.font(weight)
  width = measure_text_cached(font, string, size).x
  if alpha > 0:
    rl.draw_text_ex(font, string, rl.Vector2(x - width * align, baseline - size * BASELINE), size, 0, rl.Color(*rgb, round(255 * min(alpha, 1.0))))
  return width


def fit(weight: FontWeight, string: str, size: int, width: float) -> int:
  return max(1, min(size, int(size * width / max(measure_text_cached(gui_app.font(weight), string, size).x, 1))))


def distance_text(meters: float) -> tuple[str, str]:
  value, unit = (meters / 1000, tr("km")) if ui_state.is_metric else (meters * CV.METER_TO_MILE, tr("mi"))
  return f"{value:.0f}" if value >= 99.95 else f"{value:.1f}", unit


def duration_text(seconds: float) -> tuple[str, str]:
  minutes = round(seconds / 60)
  return (str(minutes), tr("min")) if minutes < 60 else (f"{minutes // 60}:{minutes % 60:02}", tr("h"))


def percent(part: float, whole: float) -> int:
  if whole <= 0 or part <= 0:
    return 0
  value = round(100 * part / whole)
  return min(value, 99) if whole - part > 1.0 else value


def mode_label(mode: Mode | None) -> str:
  return {Mode.ENGAGED: tr("engaged"), Mode.STEERING: tr("steering"), Mode.SPEED: tr("speed control"), None: tr("driven")}[mode]


class WeekView:
  def __init__(self, week: Week):
    self.week = week
    self.bars = WeekBars(week)
    by_mode = week.by_mode
    self.modes = [m for m in WeekBars.ORDER if by_mode[m] > 0]
    self.main = next((m for m in self.modes if m != Mode.YOU), None)
    self.share = percent(by_mode[self.main], week.distance) if self.main is not None else 0
    self.drives = tr("1 drive") if week.drives == 1 else tr("{} drives").format(week.drives)
    names = (tr("mon"), tr("tue"), tr("wed"), tr("thu"), tr("fri"), tr("sat"), tr("sun"))
    self.day_names = [names[d.weekday()] for d in week.days]

  def draw_bars(self, t: float, x0: float, x1: float, base: float, height: float, width: float, size: int) -> None:
    for i, (x, y) in enumerate(self.bars.draw(t, x0, x1, base, height, width, room=size * 1.25)):
      today = i == self.week.today
      baseline = base + size * 1.1
      if today:
        w = measure_text_cached(gui_app.font(FontWeight.BOLD), self.day_names[i], size).x + size * 0.7
        rounded(x - w / 2, baseline - size * 0.91, w, size * 1.14, size, size, WHITE, WHITE)
      text(FontWeight.BOLD if today else FontWeight.MEDIUM, self.day_names[i], x, baseline, size,
           (0, 0, 0) if today else LIGHT if i < self.week.today else (105, 105, 105), align=0.5)
      if (meters := sum(self.week.by_day[i].values())) > 0:
        value = distance_text(meters)[0]
        value = f"{float(value):.0f}" if float(value) >= 10 else value
        text(FontWeight.SEMI_BOLD, value, x, y - size * 0.3, fit(FontWeight.SEMI_BOLD, value, size, width - 4),
             WHITE, alpha=(t - 0.07 * i) * 2.5, align=0.5)


class DriveView:
  def __init__(self, drive: Drive, bars: int):
    self.drive = drive
    self.ribbon = Ribbon(drive) if drive.route is not None else None
    self.skyline = Skyline(drive, bars) if drive.route is None else None
    self.modes = drive.modes()
    self.main = next((m for m in self.modes if m != Mode.YOU), None)
    self.main_label = mode_label(self.main)

  def stats(self, progress: float) -> dict[str, float]:
    along = self.drive.s if self.ribbon else self.drive.t
    return self.drive.at(min(int(np.searchsorted(along, progress * along[-1])), len(along) - 1))

  def share(self, stats: dict[str, float]) -> int:
    return percent(stats[self.main.name.lower()], stats["distance"]) if self.main is not None else 0

  def last_stat(self, stats: dict[str, float]) -> tuple[str, str, str]:
    mode = self.main or Mode.ENGAGED
    return *distance_text(stats[mode.name.lower()]), self.main_label if self.main is not None else tr("engaged")


def open_view(drive: Drive, bars: int) -> DriveView | None:
  try:
    return DriveView(drive, bars)
  except Exception:
    cloudlog.exception("post_drive.view_failed")
    return None


class ParkedScreen:
  TIME_ONROAD = 120.0

  def __init__(self):
    self._used_at = 0.0
    self._held_awake = False

  @staticmethod
  def critical_alert() -> bool:
    return ui_state.started and str(ui_state.sm["selfdriveState"].alertStatus) == "critical"

  def opened(self) -> None:
    self._used_at = rl.get_time()
    self._held_awake = True
    device.set_override_interactive_timeout(int(self.TIME_ONROAD))

  def closed(self) -> None:
    if self._held_awake:
      self._held_awake = False
      device.set_override_interactive_timeout(None)

  def is_over(self, parked: bool) -> bool:
    if any(e.left_down for e in gui_app.mouse_events):
      self._used_at = rl.get_time()
    return ui_state.started and (not parked or self.critical_alert() or rl.get_time() - self._used_at > self.TIME_ONROAD)


class PostDriveMici(NavWidget):
  DRAW_TIME = 3.6
  SETTLE_TIME = 1.4
  TURN_FROM = DRAW_TIME + SETTLE_TIME - 0.5
  START_DELAY = 0.3

  def __init__(self, is_parked=None):
    super().__init__()
    self._is_parked = is_parked
    self._view: DriveView | None = None
    self._start: float | None = None
    self._pager = Pager(gui_app.target_fps, gui_app.width)
    self._week: WeekView | None = None
    self._week_since: float | None = None
    self._parked_screen = ParkedScreen()

  def show_event(self):
    super().show_event()
    self._parked_screen.opened()

  def hide_event(self):
    super().hide_event()
    self._parked_screen.closed()

  def show(self, drive: Drive, week: Week | None = None, open_screen: bool = True) -> bool:
    if not open_screen:
      return False
    self._view = open_view(drive, bars=42)
    if self._view is None:
      return False
    self._week = WeekView(week) if week is not None else None
    self._week_since = None
    self._start = None
    hold = HOLD if self._view.ribbon is None else Ribbon.TURN_TIME + Ribbon.TURN_START
    self._pager.reset(2 if self._week is None else 3, self.START_DELAY + self.TURN_FROM + hold)
    if gui_app.get_active_widget() is not self:
      gui_app.push_widget(self)
    return True

  def _handle_mouse_event(self, mouse_event: MouseEvent) -> None:
    super()._handle_mouse_event(mouse_event)
    if mouse_event.left_pressed:
      self._pager.press(mouse_event.pos.x, mouse_event.pos.y)
    elif mouse_event.left_released:
      self._pager.release(mouse_event.pos.x, mouse_event.pos.y)

  def _parked_now(self) -> bool:
    return bool(self._is_parked()) if self._is_parked is not None else False

  def _render(self, rect: rl.Rectangle) -> None:
    if self._view is None:
      return
    if self._parked_screen.is_over(self._parked_now()):
      self.dismiss()
      return
    rl.draw_rectangle_rec(rect, rl.BLACK)
    now = rl.get_time()
    if self._start is None:
      self._start = now + self.START_DELAY
    t = max(now - self._start, 0.0)
    pages = sorted(self._pager.update(now))
    for page, right in pages:
      x = rect.x + right * rect.width
      if page > 0:
        rl.draw_rectangle_rec(rl.Rectangle(x, rect.y, rect.width, rect.height), rl.BLACK)
      if page == 0:
        self._draw_drive(x, rect.y, t)
      elif page == 1:
        self._draw_stats(x, rect.y)
      elif self._week is not None:
        if self._week_since is None:
          self._week_since = now
        self._draw_week(self._week, x, rect.y, now - self._week_since)
    if all(page != 2 for page, _ in pages):
      self._week_since = None
    self._pager.draw_dots(rect.x + rect.width / 2, rect.y + 224, 4)

  def _draw_drive(self, x: float, y: float, t: float) -> None:
    view = self._view
    assert view is not None
    progress = ease(t / self.DRAW_TIME)
    stats = view.stats(progress)
    miles, unit = distance_text(stats["distance"])
    settled = min(max((t - self.DRAW_TIME - 0.45) / 0.45, 0.0), 1.0)

    if view.skyline is not None:
      view.skyline.draw(progress, x + 16, x + 520, y + 208, 82, 0.58)
      if view.main is None:
        value, labels = miles, (f"{unit} {view.main_label}", " ".join(duration_text(stats["duration"])))
      else:
        value, labels = f"{view.share(stats)}%", (view.main_label, f"{miles} {unit}")
      left = x + 28 + text(FontWeight.BOLD, value, x + 16, y + 68, 74)
      right = text(FontWeight.BOLD, tr("Nice drive!"), x + 520, y + 39, 32, align=1)
      text(FontWeight.NORMAL, tr("this trip"), x + 520, y + 68, 26, GREY, align=1)
      room = x + 520 - right - 12 - left
      text(FontWeight.MEDIUM, labels[0], left, y + 39, fit(FontWeight.MEDIUM, labels[0], 34, room))
      text(FontWeight.MEDIUM, labels[1], left, y + 68, 28, GREY)
    else:
      assert view.ribbon is not None
      settle = ease((t - self.DRAW_TIME + 0.5) / self.SETTLE_TIME)
      view.ribbon.draw(t, self.TURN_FROM, progress, mix((x + 12, y + 80, 512, 124), (x + 254, y + 86, 274, 114), settle), 3)
      text(FontWeight.BOLD, tr("Nice drive!"), x + 520, y + 42, 38, align=1)
      text(FontWeight.NORMAL, tr("this trip"), x + 520, y + 72, 28, GREY, align=1)

      counting = 1 - min(max((t - self.DRAW_TIME) / 0.25, 0.0), 1.0)
      w = text(FontWeight.BOLD, miles, x + 16, y + 68, 74, alpha=counting)
      text(FontWeight.MEDIUM, unit, x + 26 + w, y + 68, 36, alpha=counting)
      if settled > 0:
        up = (1 - ease(settled)) * 12
        total = " ".join(duration_text(stats["duration"]))
        if view.main is None:
          text(FontWeight.BOLD, miles, x + 12, y + 92 + up, 96, alpha=settled)
          text(FontWeight.MEDIUM, f"{unit} {view.main_label}", x + 16, y + 136 + up, 38, alpha=settled)
        else:
          text(FontWeight.BOLD, f"{view.share(stats)}%", x + 12, y + 92 + up, 104 if view.share(stats) < 100 else 88, alpha=settled)
          text(FontWeight.MEDIUM, view.main_label, x + 16, y + 136 + up, 38, alpha=settled)
          total = f"{miles} {unit}, {total}"
        text(FontWeight.NORMAL, total, x + 16, y + 190, 32, GREY, alpha=settled)

  def _draw_stats(self, x: float, y: float) -> None:
    assert self._view is not None
    stats = self._view.drive.at_end
    cells = ((*duration_text(stats["duration"]), tr("drive time")), (str(stats["takeovers"]), "", tr("takeovers")),
             (*distance_text(stats["longest"]), tr("longest stretch")), self._view.last_stat(stats))
    for i, (value, unit, label) in enumerate(cells):
      cx, cy = x + 16 + 260 * (i % 2), y + 4 + 104 * (i // 2)
      w = text(FontWeight.BOLD, value, cx, cy + 53, 54)
      text(FontWeight.MEDIUM, unit, cx + w + 8, cy + 53, 32)
      text(FontWeight.NORMAL, label, cx, cy + 85, 30, GREY)

  def _draw_week(self, view: WeekView, x: float, y: float, since: float) -> None:
    miles, unit = distance_text(view.week.distance)
    if view.main is None:
      value, labels = miles, (f"{unit} {mode_label(None)}", " ".join(duration_text(view.week.duration)))
    else:
      value, labels = f"{view.share}%", (mode_label(view.main), f"{miles} {unit}")
    left = x + 28 + text(FontWeight.BOLD, value, x + 16, y + 68, 74)
    right = text(FontWeight.BOLD, tr("this week"), x + 520, y + 39, 32, align=1)
    text(FontWeight.NORMAL, view.drives, x + 520, y + 68, 26, GREY, align=1)
    text(FontWeight.MEDIUM, labels[0], left, y + 39, fit(FontWeight.MEDIUM, labels[0], 34, x + 520 - right - 12 - left))
    text(FontWeight.MEDIUM, labels[1], left, y + 68, 28, GREY)
    view.draw_bars(since, x + 9, x + 527, y + 178, 98, 62, 24)
