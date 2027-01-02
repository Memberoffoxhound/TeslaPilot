# The one store: per-day totals in the DriveSummaryLast param, and every number the UI shows from it.
#   {"v": 2, "days": {"2026-10-29": [m, e], ...}, "modes": {"2026-10-29": [you, eng, steer, speed, drives, dur], ...},
#    "life": [m, e], "record_m": m, "streak_max": n, "last": drive, "open": [drive, ...]}
# m is meters driven, e meters engaged. days and modes keep DAYS_KEEP days; life, record_m and streak_max outlive that.
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, tzinfo

PARAM = "DriveSummaryLast"
VER = 2
DAYS_KEEP = 400
STREAK_E = 1.0                       # meters engaged for a day to count toward the streak


def offset(wall: float, tz: tzinfo | None = None) -> int:
  return int(datetime.fromtimestamp(wall, UTC).astimezone(tz).utcoffset().total_seconds())


def day_key(end: float, off: int) -> str:
  return datetime.fromtimestamp(end + off, UTC).date().isoformat()


def stamp(drive: dict, wall: float, tz: tzinfo | None = None, ok: bool = True) -> dict:
  return {**drive, "end": wall, "off": offset(wall, tz), "ok": ok}


def engaged_pct(eng: float, meters: float) -> int:
  return int(round(100.0 * eng / meters)) if meters > 1 else 0


def _try(fn, *args):
  try:
    return fn(*args)
  except Exception:
    return None


def _pair(v) -> list[float]:
  return [float(v[0]), float(v[1])]


def _day(k: str, v) -> list[float]:
  date.fromisoformat(k)
  return _pair(v)


def _mode_day(k: str, v) -> list[float]:
  date.fromisoformat(k)
  return [float(v[0]), float(v[1]), float(v[2]), float(v[3]), float(v[4]), float(v[5])]


def _drive_modes(drive: dict) -> list[float]:
  raw = drive.get("modes")
  if isinstance(raw, list | tuple) and len(raw) == 4:
    return [max(0.0, float(x)) for x in raw]
  m, e = float(drive["m"]), float(drive["e"])
  return [max(0.0, m - e), max(0.0, e), 0.0, 0.0]


def _drive(d) -> dict:
  return {**d, "m": float(d["m"]), "e": float(d["e"]), "best_m": float(d.get("best_m") or 0),
          "end": float(d["end"]), "off": int(d["off"]), "ok": bool(d.get("ok"))}


def load(params) -> dict:
  raw = _try(lambda: params.get(PARAM))
  raw = raw if isinstance(raw, dict) else {}
  data = {"v": VER, "days": {}, "modes": {}, "life": [0.0, 0.0], "record_m": 0.0, "streak_max": 0, "open": []}
  if raw.get("v") != VER:
    return data
  for k, v in _try(lambda: list(raw["days"].items())) or []:
    if (pair := _try(_day, k, v)) is not None:
      data["days"][k] = pair
  for k, v in _try(lambda: list(raw["modes"].items())) or []:
    if (entry := _try(_mode_day, k, v)) is not None:
      data["modes"][k] = entry
  data["life"] = _try(_pair, raw.get("life")) or data["life"]
  data["record_m"] = _try(float, raw.get("record_m")) or 0.0
  data["streak_max"] = _try(int, raw.get("streak_max")) or 0
  data["open"] = [d for o in _try(list, raw.get("open")) or [] if (d := _try(_drive, o))]
  if (last := _try(_drive, raw.get("last"))) is not None:
    data["last"] = last
  return data


def save(params, data: dict) -> None:
  params.put(PARAM, data)


def add_drive(data: dict, drive: dict) -> dict:
  m, e = drive["m"], drive["e"]
  k = day_key(drive["end"], drive["off"])
  cut = (date.fromisoformat(k) - timedelta(days=DAYS_KEEP)).isoformat()
  days = {d: v for d, v in data["days"].items() if d > cut}
  m0, e0 = days.get(k, (0.0, 0.0))
  days[k] = [round(m0 + m, 1), round(e0 + e, 1)]
  modes = {d: v for d, v in (data.get("modes") or {}).items() if d > cut}
  dm = _drive_modes(drive)
  dur = max(0.0, float(drive.get("dur") or 0.0))
  prev = modes.get(k) or ([max(0.0, m0 - e0), max(0.0, e0), 0.0, 0.0, 1 if m0 > 0 else 0, 0.0] if m0 > 0 else [0.0] * 6)
  modes[k] = [round(prev[0] + dm[0], 1), round(prev[1] + dm[1], 1), round(prev[2] + dm[2], 1),
              round(prev[3] + dm[3], 1), int(prev[4]) + (1 if m > 0 else 0), round(prev[5] + dur, 1)]
  return {**data, "days": days, "modes": modes,
          "life": [round(data["life"][0] + m, 1), round(data["life"][1] + e, 1)],
          "record_m": round(max(data["record_m"], drive["best_m"]), 1),
          "streak_max": max(data["streak_max"], longest_streak(days)), "last": drive}


def longest_streak(days: dict) -> int:
  on = {date.fromisoformat(k) for k, (_, e) in days.items() if e > STREAK_E}
  longest = 0
  for d in on:
    if d - timedelta(days=1) not in on:
      n = 1
      while d + timedelta(days=n) in on:
        n += 1
      longest = max(longest, n)
  return longest


def current_streak(days: dict, today: date) -> int:
  on = {date.fromisoformat(k) for k, (_, e) in days.items() if e > 0}
  if today not in on and days.get(today.isoformat(), (0.0, 0.0))[0] <= 0:
    today -= timedelta(days=1)
  n = 0
  while today in on:
    n, today = n + 1, today - timedelta(days=1)
  return n


def view(data: dict, open_drives=(), at: datetime | None = None, tz: tzinfo | None = None, first: int = 6) -> dict:
  now = (at or datetime.now(UTC)).timestamp()
  for d in open_drives:
    data = add_drive(data, stamp(d, now, tz))
  days, modes = data["days"], data.get("modes") or {}
  today = date.fromisoformat(day_key(now, offset(now, tz)))
  start = today - timedelta(days=(today.weekday() - first) % 7)
  week = []
  week_modes = []
  week_drives = 0
  week_dur = 0.0
  for k in ((start + timedelta(days=i)).isoformat() for i in range(7)):
    m, e = days.get(k, (0.0, 0.0))
    week.append({"id": k, "m": m, "e": e})
    if k in modes:
      md = modes[k]
      week_modes.append([md[0], md[1], md[2], md[3]])
      week_drives += int(md[4])
      week_dur += float(md[5])
    else:
      week_modes.append([max(0.0, m - e), max(0.0, e), 0.0, 0.0])
      if m > 0:
        week_drives += 1
  ym = today.year * 12 + today.month - 1
  months = []
  for i in range(5, -1, -1):
    mk = f"{(ym - i) // 12:04d}-{(ym - i) % 12 + 1:02d}"
    sel = [v for k, v in days.items() if k.startswith(mk)]
    months.append({"id": mk, "m": sum(v[0] for v in sel), "e": sum(v[1] for v in sel), "current": i == 0})
  tm, te = days.get(today.isoformat(), (0.0, 0.0))
  wm, we = sum(d["m"] for d in week), sum(d["e"] for d in week)
  lm, le = data["life"]
  return {"today_m": tm, "today_e": te, "today_pct": engaged_pct(te, tm),
          "week_m": wm, "week_e": we, "week_pct": engaged_pct(we, wm), "week_days": week,
          "week_modes": week_modes, "week_drives": week_drives, "week_dur": week_dur,
          "today_i": (today - start).days,
          "months": months,
          "life_m": lm, "life_e": le, "pct": engaged_pct(le, lm), "longest_m": data["record_m"],
          "streak_days": current_streak(days, today)}
