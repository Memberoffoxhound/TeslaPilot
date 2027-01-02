# Post-drive summary unit tests: modes, takeovers, store migration, GPS fallback, pager, screen, and Home trip stats.
from __future__ import annotations

import ast
import importlib
import sys
import types
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from openpilot.selfdrive.ui import tripstats as ts
from openpilot.selfdrive.ui.tripstats import recorder as rc, store
from openpilot.selfdrive.ui.tripstats.post_drive.model import (
  Drive,
  Mode,
  Week,
  build_route,
  drive_from_summary,
  drive_mode,
  find_takeovers,
)
from openpilot.selfdrive.ui.tripstats.post_drive.pager import HOLD, Pager
from openpilot.selfdrive.ui.tripstats.post_drive.scenes import M3_BODY, M3_CAB, M3_WHEELS, M3_WINDOWS, Ribbon, Skyline


class MemParams:
  def __init__(self, enabled: bool = True):
    self.d: dict = {"DriveSummary": enabled}

  def get(self, k: str):
    return self.d.get(k)

  def get_bool(self, k: str) -> bool:
    return bool(self.d.get(k, False))

  def put(self, k: str, v) -> None:
    self.d[k] = v

  def put_bool(self, k: str, v: bool) -> None:
    self.d[k] = bool(v)


def _reset_ts(monkeypatch, now_fn, wall_fn):
  monkeypatch.setattr(ts, "live", rc.DriveRecorder())
  monkeypatch.setattr(ts, "_data", None)
  monkeypatch.setattr(ts, "_held", [])
  monkeypatch.setattr(ts, "_saved_t", 0.0)
  monkeypatch.setattr(ts, "_zone", (1e9, ZoneInfo("America/Chicago")))
  monkeypatch.setattr(ts, "_lookup_t", 1e9)
  monkeypatch.setattr(ts, "_enabled_cache", (-1e9, False))
  monkeypatch.setattr(ts, "_route_t", 0.0)
  monkeypatch.setattr(ts, "_gps_t", 0)
  monkeypatch.setattr(ts, "_shown_m", -ts.MOVED_AGAIN_M)
  monkeypatch.setattr(ts, "_shown_id", "")
  monkeypatch.setattr(ts.time, "monotonic", now_fn)
  monkeypatch.setattr(ts, "wall_now", wall_fn)
  monkeypatch.setattr(ts, "system_time_valid", lambda: True)


def _make_ui_state(params, started: bool, v_ego: float, enabled: bool, mads_avail: bool = True,
                   mads_on: bool = False, mads_state: str = "enabled"):
  cs = types.SimpleNamespace(vEgo=v_ego)
  ss = types.SimpleNamespace(enabled=enabled, state="enabled" if enabled else "disabled", alertStatus="normal", alertType="")
  sp = types.SimpleNamespace(mads=types.SimpleNamespace(available=mads_avail, enabled=mads_on, state=mads_state))
  class FakeSM(dict):
    recv_frame = {"carState": 1, "selfdriveState": 1, "selfdriveStateSP": 1}
    logMonoTime: dict = {}

  sm = FakeSM(carState=cs, selfdriveState=ss, selfdriveStateSP=sp)
  return types.SimpleNamespace(params=params, sm=sm, started=started, started_frame=1)


@pytest.mark.parametrize("enabled,avail,mads_on,paused,expected", [
  (True, True, True, False, Mode.ENGAGED),
  (True, True, False, False, Mode.SPEED),
  (True, True, True, True, Mode.SPEED),
  (False, True, True, False, Mode.STEERING),
  (False, True, True, True, Mode.YOU),
  (False, True, False, False, Mode.YOU),
  (True, False, False, False, Mode.ENGAGED),
  (False, False, True, False, Mode.YOU),
])
def test_drive_mode_classification(enabled, avail, mads_on, paused, expected):
  assert drive_mode(enabled, avail, mads_on, paused) == expected


def test_separate_mads_and_ram_only_gps():
  rec = rc.DriveRecorder()
  t, wall = 0.0, 1_760_000_000.0
  for _ in range(20):
    rec.update(True, t, wall + t, 10.0, True, mode=int(Mode.ENGAGED))
    rec.add_gps(38.6 + t * 0.0001, -90.2, 5.0)
    t += 1.0
  for _ in range(30):
    rec.update(True, t, wall + t, 10.0, False, mode=int(Mode.STEERING))
    rec.add_gps(38.6 + t * 0.0001, -90.2, 5.0)
    t += 1.0
  for _ in range(10):
    rec.update(True, t, wall + t, 10.0, False, mode=int(Mode.YOU))
    rec.add_gps(38.6 + t * 0.0001, -90.2, 5.0)
    t += 1.0

  s = rec.summary(wall + t)
  assert s["m"] == pytest.approx(590.0, abs=15.0)
  assert s["e"] == pytest.approx(190.0, abs=15.0)
  assert s["modes"][int(Mode.ENGAGED)] == pytest.approx(190.0, abs=15.0)
  assert s["modes"][int(Mode.STEERING)] == pytest.approx(300.0, abs=15.0)
  assert s["modes"][int(Mode.YOU)] == pytest.approx(100.0, abs=15.0)
  assert all(k not in s for k in ("gps", "fixes", "route", "lat", "lon", "samples"))

  post = rec.build_post_drive()
  assert post is not None
  assert post.route is not None
  assert post.at_end["steering"] > 200.0
  assert post.at_end["engaged"] < post.at_end["steering"]


def test_takeovers_ignore_parking_within_500m():
  s = np.linspace(0.0, 2000.0, 21)
  mode = np.full(21, int(Mode.ENGAGED), dtype=int)
  mode[5] = int(Mode.YOU)
  mode[17:] = int(Mode.YOU)
  assert list(find_takeovers(s, mode)) == [5]

  mode2 = np.full(21, int(Mode.ENGAGED), dtype=int)
  mode2[15:] = int(Mode.YOU)
  assert list(find_takeovers(s, mode2)) == [15]


def test_gps_route_vs_skyline_fallback():
  t = np.linspace(0.0, 60.0, 61)
  s = np.linspace(0.0, 600.0, 61)
  mode = np.full(61, int(Mode.ENGAGED), dtype=int)

  fix_s = np.linspace(0.0, 600.0, 20)
  lat = 38.6 + fix_s / 111000.0
  lon = np.full_like(fix_s, -90.2)
  res = build_route(s, fix_s, lat, lon)
  assert res is not None
  drive_gps = Drive(t, s, mode, *res)
  assert Ribbon(drive_gps) is not None

  assert build_route(s, fix_s[:5], lat[:5], lon[:5]) is None
  assert build_route(s, fix_s, 38.6 + fix_s / 1e7, lon) is None
  drive_no_gps = Drive(t, s, mode)
  assert Skyline(drive_no_gps, 42) is not None
  assert len(M3_BODY) == 13 and len(M3_CAB) == 10 and len(M3_WINDOWS) == 2 and len(M3_WHEELS) == 2


def test_gps_jump_rejection_and_reset():
  rec = rc.DriveRecorder()
  rec.update(True, 0.0, 1_760_000_000.0, 10.0, True)
  rec.add_gps(38.6, -90.2, 60.0)
  assert len(rec._fixes) == 0
  rec.add_gps(38.6, -90.2, 5.0)
  assert len(rec._fixes) == 1
  rec.add_gps(39.6, -90.2, 5.0)
  assert len(rec._fixes) == 1
  for _ in range(4):
    rec.add_gps(39.6, -90.2, 5.0)
  assert len(rec._fixes) == 1 and rec._fixes[0][1] == pytest.approx(39.6)


def test_store_backwards_compat_and_missed_trip_recovery():
  params = MemParams()
  params.put(store.PARAM, {
    "v": 2,
    "days": {"2026-12-30": [5000.0, 3000.0]},
    "life": [5000.0, 3000.0],
    "record_m": 2000.0,
    "streak_max": 1,
    "open": [],
  })
  data = store.load(params)
  assert data["days"]["2026-12-30"] == [5000.0, 3000.0]
  assert data["modes"] == {}

  at = datetime(2026, 12, 31, 18, 0, tzinfo=UTC)
  v = store.view(data, at=at, tz=ZoneInfo("America/Chicago"), first=6)
  idx = [d["id"] for d in v["week_days"]].index("2026-12-30")
  assert v["week_modes"][idx] == [2000.0, 3000.0, 0.0, 0.0]
  assert v["week_drives"] == 1

  d_new = store.stamp({"id": "d2", "start": at.timestamp() - 300, "dur": 300.0, "m": 4000.0, "e": 1000.0,
                       "best_m": 1000.0, "modes": [1000.0, 1000.0, 1500.0, 500.0], "tl": "em", "shown": False},
                      at.timestamp(), ZoneInfo("America/Chicago"))
  data2 = store.add_drive(data, d_new)
  assert data2["days"]["2026-12-31"] == [4000.0, 1000.0]
  assert data2["modes"]["2026-12-31"][:4] == [1000.0, 1000.0, 1500.0, 500.0]
  assert data2["modes"]["2026-12-31"][4] == 1

  recovered = drive_from_summary(d_new)
  assert recovered is not None
  assert recovered.distance == pytest.approx(4000.0, rel=1e-3)
  assert recovered.at_end["steering"] == pytest.approx(1500.0, rel=1e-3)


def test_home_page_trip_stats_live_on_park_and_offroad(monkeypatch):
  monkeypatch.setitem(sys.modules, "openpilot.system.ui.lib.text_measure",
                      types.SimpleNamespace(measure_text_cached=lambda f, t, s: types.SimpleNamespace(x=0.5 * s * len(t))))
  monkeypatch.delitem(sys.modules, "openpilot.selfdrive.ui.mici.widgets.trip_row", raising=False)
  tr = importlib.import_module("openpilot.selfdrive.ui.mici.widgets.trip_row")

  now = [100.0]
  wall = [datetime(2026, 12, 31, 18, 0, tzinfo=UTC).timestamp()]
  _reset_ts(monkeypatch, lambda: now[0], lambda: wall[0])
  params = MemParams(enabled=True)

  # Drive 40s: 20s engaged (200 m @ 10 m/s) + 20s MADS steering (200 m @ 10 m/s)
  for i in range(41):
    engaged = i < 20
    ui_s = _make_ui_state(params, True, 10.0 if i < 40 else 0.0, engaged, mads_avail=True, mads_on=True)
    ts.tick(ui_s)
    now[0] += 1.0
    wall[0] += 1.0

  # Stopped in Park (still onroad): Home Day/Week row updates live and keeps MADS separate from engaged %
  v_park = ts.view(params)
  assert v_park["today_m"] == pytest.approx(390.0, abs=15.0)
  assert v_park["today_e"] == pytest.approx(190.0, abs=15.0)
  assert v_park["week_m"] == pytest.approx(v_park["today_m"])
  assert tr.fmt_trip(v_park["today_m"], v_park["today_e"], False) == "0mi 49%"
  assert ts.due_post_drive(params) is not None
  ts.mark_shown(params)
  assert ts.due_post_drive(params) is None

  # Go offroad past MERGE_S (3 s): persists to DriveSummaryLast with zero double-counting
  for _ in range(5):
    ts.tick(_make_ui_state(params, False, 0.0, False))
    now[0] += 1.0
    wall[0] += 1.0

  v_off = ts.view(params)
  assert v_off["today_m"] == pytest.approx(v_park["today_m"], abs=1.0)
  assert v_off["today_e"] == pytest.approx(v_park["today_e"], abs=1.0)
  assert v_off["week_m"] == pytest.approx(v_park["week_m"], abs=1.0)

  # Fresh process reload from DriveSummaryLast gives identical Home Day/Week numbers
  monkeypatch.setattr(ts, "_data", None)
  monkeypatch.setattr(ts, "_held", [])
  v_reload = ts.view(params)
  assert v_reload["today_m"] == pytest.approx(v_off["today_m"], abs=1.0)
  assert v_reload["week_m"] == pytest.approx(v_off["week_m"], abs=1.0)
  assert v_reload["week_drives"] == 1

  # Disabling DriveSummary stops post-drive popup while Home Day/Week stats keep working
  params.put_bool("DriveSummary", False)
  monkeypatch.setattr(ts, "_enabled_cache", (-1e9, False))
  assert ts.due_post_drive(params) is None
  assert ts.view(params)["today_m"] == pytest.approx(v_off["today_m"], abs=1.0)


def test_pager_navigation_and_auto_advance():
  p = Pager(fps=20, width=536.0)
  p.reset(3, first_hold=10.0)
  assert p.page == 0
  p.update(0.0)
  p.update(9.5)
  assert p.page == 0
  p.update(10.1)
  assert p.page == 1
  p.update(10.2)
  p.update(10.2 + HOLD + 0.1)
  assert p.page == 2
  p.press(100.0, 120.0)
  p.release(200.0, 120.0)
  assert p.page == 1
  p.update(100.0)
  assert p.page == 1
  p.press(50.0, 120.0)
  p.release(52.0, 120.0)
  assert p.page == 0


def test_post_drive_screen_lifecycle_and_dismissal(monkeypatch):
  timeouts = []
  pushed = []
  now = [10.0]
  events = []

  class FakeNavWidget:
    def __init__(self):
      self.dismissed = False

    def show_event(self):
      pass

    def hide_event(self):
      pass

    def _handle_mouse_event(self, ev):
      pass

    def dismiss(self):
      self.dismissed = True

  fake_device = types.SimpleNamespace(set_override_interactive_timeout=lambda v: timeouts.append(v))
  fake_sm = {"selfdriveState": types.SimpleNamespace(alertStatus="normal")}
  fake_ui = types.SimpleNamespace(started=True, is_metric=False, sm=fake_sm)
  fake_app = types.SimpleNamespace(
    target_fps=20, width=536, height=240, mouse_events=events,
    push_widget=lambda w: pushed.append(w),
    get_active_widget=lambda: None,
  )

  monkeypatch.setitem(sys.modules, "openpilot.common.swaglog",
                      types.SimpleNamespace(cloudlog=types.SimpleNamespace(exception=lambda *a, **k: None)))
  monkeypatch.setitem(sys.modules, "openpilot.selfdrive.ui.ui_state",
                      types.SimpleNamespace(device=fake_device, ui_state=fake_ui))
  monkeypatch.setitem(sys.modules, "openpilot.system.ui.lib.application",
                      types.SimpleNamespace(FONT_SCALE=1.0, FontWeight=types.SimpleNamespace(BOLD=1, MEDIUM=2, NORMAL=3, SEMI_BOLD=4),
                                            MouseEvent=object, gui_app=fake_app))
  monkeypatch.setitem(sys.modules, "openpilot.system.ui.lib.multilang", types.SimpleNamespace(tr=lambda s: s))
  monkeypatch.setitem(sys.modules, "openpilot.system.ui.lib.text_measure",
                      types.SimpleNamespace(measure_text_cached=lambda f, t, s: types.SimpleNamespace(x=0.5 * s * len(t))))
  monkeypatch.setitem(sys.modules, "openpilot.system.ui.widgets.nav_widget",
                      types.SimpleNamespace(NavWidget=FakeNavWidget))
  monkeypatch.delitem(sys.modules, "openpilot.selfdrive.ui.tripstats.post_drive.screen", raising=False)
  sc = importlib.import_module("openpilot.selfdrive.ui.tripstats.post_drive.screen")
  monkeypatch.setattr(sc.rl, "get_time", lambda: now[0])

  ps = sc.ParkedScreen()
  ps.opened()
  assert timeouts == [120]
  assert not ps.is_over(parked=True)
  assert ps.is_over(parked=False)
  fake_sm["selfdriveState"].alertStatus = "critical"
  assert ps.is_over(parked=True)
  fake_sm["selfdriveState"].alertStatus = "normal"
  now[0] = 100.0
  events.append(types.SimpleNamespace(left_down=True))
  assert not ps.is_over(parked=True)
  events.clear()
  now[0] = 221.0
  assert ps.is_over(parked=True)
  ps.closed()
  assert timeouts == [120, None]

  t = np.linspace(0.0, 60.0, 61)
  s = np.linspace(0.0, 600.0, 61)
  m = np.full(61, int(Mode.ENGAGED), dtype=int)
  d = Drive(t, s, m)
  w = Week([date(2026, 12, 27) + timedelta(days=i) for i in range(7)], 3,
           [dict.fromkeys(Mode, 0.0) for _ in range(7)], 1, 60.0)
  widget = sc.PostDriveMici(is_parked=lambda: True)
  assert not widget.show(d, w, open_screen=False)
  assert pushed == []
  assert widget.show(d, w, open_screen=True)
  assert pushed == [widget] and widget._pager.pages == 3
  assert widget.show(d, None, open_screen=True)
  assert widget._pager.pages == 2

def test_store_same_day_upgrade_keeps_previous_miles():
  params = MemParams()
  params.put(store.PARAM, {
    "v": 2,
    "days": {"2026-12-31": [5000.0, 3000.0]},
    "life": [5000.0, 3000.0],
    "record_m": 2000.0,
    "streak_max": 1,
    "open": [],
  })
  tz = ZoneInfo("America/Chicago")
  at = datetime(2026, 12, 31, 18, 0, tzinfo=UTC)
  data = store.load(params)
  drive = store.stamp({"id": "d2", "start": at.timestamp() - 300, "dur": 300.0, "m": 4000.0, "e": 1000.0,
                       "best_m": 1000.0, "modes": [1000.0, 1000.0, 1500.0, 500.0], "tl": "em", "shown": False},
                      at.timestamp(), tz)

  live_view = store.view(data, [drive], at=at, tz=tz, first=6)
  idx = live_view["today_i"]
  assert sum(live_view["week_modes"][idx]) == pytest.approx(live_view["today_m"])
  assert live_view["today_m"] == pytest.approx(9000.0)

  data = store.add_drive(data, drive)
  data = store.add_drive(data, {**drive, "id": "d3"})
  store.save(params, data)
  v = store.view(store.load(params), at=at, tz=tz, first=6)
  idx = v["today_i"]
  assert sum(v["week_modes"][idx]) == pytest.approx(v["today_m"])
  assert v["today_m"] == pytest.approx(13000.0)
  assert v["week_modes"][idx] == pytest.approx([4000.0, 5000.0, 3000.0, 1000.0])
  assert v["week_drives"] == 3
  assert v["life_m"] == pytest.approx(13000.0)


def test_gps_parked_dedup_and_bounded_storage():
  rec = rc.DriveRecorder()
  wall = 1_760_000_000.0
  rec.update(True, 0.0, wall, 0.0, False)
  for _ in range(1000):
    rec.add_gps(38.6, -90.2, 5.0)
  assert len(rec._fixes) == 1

  rec.update(True, 0.5, wall + 0.5, 1.0, False)
  rec.add_gps(38.6 + rec.m / 111000.0, -90.2, 5.0)
  assert len(rec._fixes) == 1
  rec.update(True, 1.0, wall + 1.0, 1.0, False)
  rec.add_gps(38.6 + rec.m / 111000.0, -90.2, 5.0)
  assert len(rec._fixes) == 2

  rec.m = 0.0
  rec._fixes.clear()
  first = (0.0, 38.6, -90.2)
  thinned = 0
  for i in range(10000):
    rec.m = float(i * 2)
    before = len(rec._fixes)
    rec.add_gps(38.6 + rec.m / 111000.0, -90.2, 5.0)
    assert len(rec._fixes) <= 4000
    if len(rec._fixes) < before:
      thinned += 1
      assert len(rec._fixes) == 2001
      assert rec._fixes[-1][0] == rec.m
    if i == 0:
      assert rec._fixes[0] == first

  assert thinned == 2
  assert rec._fixes[0] == first
  assert rec._fixes[-1][0] >= 9990 * 2
  assert np.all(np.diff([f[0] for f in rec._fixes]) > 0)


def test_long_drive_adaptive_gps_spacing_keeps_route():
  rec = rc.DriveRecorder()
  wall = 1_700_000_000.0
  for i in range(36000):
    t = i * 0.1
    rec.update(True, t, wall + t, 25.0, True, mode=Mode.ENGAGED)
    rec.add_gps(38.6 + rec.m / 111000.0, -90.2, 5.0)
  assert len(rec._fixes) <= 4000
  post = rec.build_post_drive()
  assert post is not None and post.route is not None
  gaps = np.diff([f[0] for f in rec._fixes])
  assert float(gaps.max()) / rec.m < 0.01


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("field", ["lat", "lon"])
def test_build_route_rejects_nonfinite_coordinates(bad, field):
  s = np.linspace(0.0, 600.0, 61)
  lat = 38.6 + s / 111000.0
  lon = np.full_like(s, -90.2)
  assert build_route(s, s, lat, lon) is not None
  (lat if field == "lat" else lon)[30] = bad
  assert build_route(s, s, lat, lon) is None


def test_main_layout_ticks_tripstats_once_per_transition():
  src = (Path(__file__).resolve().parents[2] / "mici/layouts/main.py").read_text()
  tree = ast.parse(src)
  cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MiciMainLayout")
  calls = [n for n in ast.walk(cls) if isinstance(n, ast.Call) and ast.unparse(n) == "tripstats.tick(ui_state)"]
  assert len(calls) == 1
  transitions = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "_handle_transitions")
  assert ast.unparse(transitions.body[0]) == "tripstats.tick(ui_state)"
