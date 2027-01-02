# Trip stats: post-drive summary, Home Day / Week row, and Settings Statistics.
# One recorder in the UI process, one store (store.py).
from __future__ import annotations

import threading
import time
from datetime import UTC, date, datetime, timedelta, timezone

from openpilot.common.time_helpers import system_time_valid
from openpilot.selfdrive.ui.tripstats import store, tz
from openpilot.selfdrive.ui.tripstats.card import eligible
from openpilot.selfdrive.ui.tripstats.post_drive.model import Drive, Mode, Week, drive_from_summary, drive_mode
from openpilot.selfdrive.ui.tripstats.recorder import MOVING_V, DriveRecorder

PARAM_ENABLED = "DriveSummary"
SHOW_S = 20.0
SAVE_S = 30.0
ZONE_S = 10.0
LOOKUP_S = (10.0, 300.0)
MOVED_AGAIN_M = 2.0          # m driven after showing before re-triggering for the same drive

live = DriveRecorder()
_data: dict | None = None
_held: list[dict] = []
_saved_t = 0.0
_zone = (-1e9, None)
_lookup_t: float | None = None
_enabled_cache = (0.0, False)
_route_t = 0.0
_logged = False
_gps_t = 0
_shown_m = -MOVED_AGAIN_M
_shown_id = ""


def wall_now() -> float:
  return datetime.now().timestamp()


def _store(params) -> dict:
  global _data, _held
  if _data is None:
    data = store.load(params)
    opens = data.pop("open")
    _held = [d for d in opens if not d["ok"]]
    for d in opens:
      if d["ok"]:
        data = store.add_drive(data, d)
    _data = data
    if len(_held) < len(opens):
      _save(params)
  return _data


def zone(params):
  global _zone
  now = time.monotonic()
  if now - _zone[0] > ZONE_S:
    _zone = (now, tz.zone(params))
  return _zone[1]


def _open() -> list[dict]:
  return _held + ([live.summary(wall_now())] if live.active else [])


def view(params, drive: dict | None = None) -> dict:
  z = zone(params)
  first = tz.first_day(z)
  if drive is None:
    return store.view(_store(params), _open(), datetime.fromtimestamp(wall_now(), UTC), z, first)
  return store.view(_store(params), (), datetime.fromtimestamp(drive["end"], UTC), timezone(timedelta(seconds=drive["off"])), first)


def week_data(params, drive: dict | None = None) -> Week | None:
  v = view(params, drive)
  if v["week_m"] <= 0 and v["week_drives"] <= 0:
    return None
  days = [date.fromisoformat(d["id"]) for d in v["week_days"]]
  by_day = [{Mode(i): float(row[i]) for i in range(len(Mode))} for row in v["week_modes"]]
  return Week(days, int(v["today_i"]), by_day, max(int(v["week_drives"]), 1 if v["week_m"] > 0 else 0), float(v["week_dur"]))


def enabled(params) -> bool:
  global _enabled_cache
  now = time.monotonic()
  if now - _enabled_cache[0] > 2.0:
    _enabled_cache = (now, params.get_bool(PARAM_ENABLED))
  return _enabled_cache[1]


def set_enabled(params, on: bool) -> None:
  params.put_bool(PARAM_ENABLED, on)


def due_summary(params, rec: DriveRecorder | None = None) -> dict | None:
  rec = live if rec is None else rec
  if not enabled(params) or not rec.active or rec.last_v > MOVING_V:
    return None
  drive = rec.summary(wall_now())
  return drive if eligible(drive) else None


def due_post_drive(params) -> tuple[Drive, dict] | None:
  if not enabled(params) or not live.active or live.last_v > MOVING_V:
    return None
  if live.drive_id == _shown_id and live.m - _shown_m < MOVED_AGAIN_M:
    return None
  summary = live.summary(wall_now())
  if not eligible(summary):
    return None
  post = live.build_post_drive()
  return (post, summary) if post is not None else None


def missed_trip(params) -> dict | None:
  last = _store(params).get("last")
  return last if last and not last.get("shown") and enabled(params) and eligible(last) else None


def missed_post_drive(params) -> tuple[Drive, dict] | None:
  last = missed_trip(params)
  if last is None:
    return None
  post = drive_from_summary(last)
  return (post, last) if post is not None else None


def mark_shown(params, drive: dict | None = None) -> None:
  global _data, _shown_m, _shown_id
  try:
    if drive is None:
      live.shown = True
      _shown_m = live.m
      _shown_id = live.drive_id
    elif drive is _store(params).get("last"):
      _data = {**_data, "last": {**drive, "shown": True}}
    _save(params)
  except Exception:
    pass


def _save(params) -> None:
  global _saved_t
  _saved_t = time.monotonic()
  w, ok = wall_now(), system_time_valid()
  store.save(params, {**_store(params), "open": [store.stamp(d, w, zone(params), ok) for d in _open()]})


def _lookup(params) -> None:
  global _zone
  try:
    if tz.update(params):
      _zone = (-1e9, None)
  except Exception:
    pass


def _gps_fix(sm) -> tuple[int, float, float, float] | None:
  best = None
  for src in ("gpsLocationExternal", "gpsLocation"):
    if sm.recv_frame.get(src, 0) > 0 and getattr(sm[src], "hasFix", False):
      ts = int(sm.logMonoTime[src])
      if best is None or ts > best[0]:
        gps = sm[src]
        best = (ts, float(gps.latitude), float(gps.longitude), float(gps.horizontalAccuracy))
  return best


def tick(ui_state) -> None:
  global _data, _held, _route_t, _logged, _lookup_t, _gps_t
  params = ui_state.params
  try:
    data = _store(params)
    sm = ui_state.sm
    started = bool(ui_state.started)
    v = 0.0
    engaged = False
    state, alert, alert_type = "", "normal", ""
    mode = Mode.YOU
    if started:
      if sm.recv_frame["carState"] >= ui_state.started_frame:
        v = max(0.0, float(sm["carState"].vEgo))
      if sm.recv_frame["selfdriveState"] >= ui_state.started_frame:
        ss = sm["selfdriveState"]
        engaged = bool(ss.enabled)
        state, alert, alert_type = str(ss.state), str(ss.alertStatus), str(ss.alertType)
      mads_avail = mads_on = mads_paused = False
      if sm.recv_frame.get("selfdriveStateSP", -1) >= ui_state.started_frame:
        mads = sm["selfdriveStateSP"].mads
        mads_avail = bool(getattr(mads, "available", False))
        mads_on = bool(getattr(mads, "enabled", False))
        mads_paused = str(getattr(mads, "state", "")) == "paused"
      mode = drive_mode(engaged, mads_avail, mads_on, mads_paused)
    now = time.monotonic()
    route = ""
    if started and (not live.active or live.drive_id.startswith("t")) and now - _route_t > 1.0:
      _route_t = now
      route = params.get("CurrentRoute") or ""
    done = live.update(started, now, wall_now(), float(v), engaged, state, alert, alert_type, route, mode=int(mode))
    if started and live.active:
      try:
        fix = _gps_fix(sm)
        if fix is not None and fix[0] != _gps_t:
          _gps_t = fix[0]
          live.add_gps(fix[1], fix[2], fix[3])
      except Exception:
        pass
    if done is not None:
      _held.append(done)
    if _held and system_time_valid():
      for d in _held:
        data = store.add_drive(data, store.stamp(d, wall_now(), zone(params)))
      _data, _held = data, []
      _save(params)
    elif done is not None or (live.active and now - _saved_t > SAVE_S):
      _save(params)
    if _lookup_t is None:
      _lookup_t = now + LOOKUP_S[0]
    elif now >= _lookup_t:
      _lookup_t = now + LOOKUP_S[1]
      threading.Thread(target=_lookup, args=(params,), daemon=True, name="tripstats-tz").start()
  except Exception:
    if not _logged:
      _logged = True
      from openpilot.common.swaglog import cloudlog
      cloudlog.exception("tripstats tick")
