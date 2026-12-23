# Drive summary card and Home row: layout rules and hooks in the UI files. No raylib needed.
# The recorder, store and card formatting are tested in selfdrive/ui/tripstats/tests.
from pathlib import Path

UI = Path(__file__).resolve().parents[1]


def test_ui_hooks_present():
  main = (UI / "mici/layouts/main.py").read_text()
  assert "tripstats.tick(ui_state)" in main
  assert "draw_trip_row(" in (UI / "mici/layouts/home.py").read_text()


def test_home_row_day_label_fit(monkeypatch):
  # Home: "Day" label as big as the value with values at full size when it fits; both shrink together, never past avail.
  import importlib
  import sys
  import types

  def measure(font, text, size):
    return types.SimpleNamespace(x=0.5 * size * len(text))

  monkeypatch.setitem(sys.modules, "openpilot.system.ui.lib.text_measure", types.SimpleNamespace(measure_text_cached=measure))
  monkeypatch.delitem(sys.modules, "openpilot.selfdrive.ui.mici.widgets.trip_row", raising=False)   # fresh import, dropped after
  tr = importlib.import_module("openpilot.selfdrive.ui.mici.widgets.trip_row")
  assert tr.HOME_LABEL == tr.BLOCK_VALUE == 34 and tr.ROW_GAP == 14 and tr.BLOCK_LABEL == 30
  for src in ("mici/layouts/home.py", "mici/widgets/drive_summary_card.py"):
    assert '("day", ' in (UI / src).read_text() and '"Today ' not in (UI / src).read_text()
  monkeypatch.setattr(tr, "_draw_pair", lambda r, b, x, y, lbl, val, ls, vs: x + tr.measure_text_cached(0, lbl, ls).x + 10 +
                      tr.measure_text_cached(0, val, vs).x)
  row = (("day", "52mi 24%"), ("week", "330mi 64%"))
  need = sum(0.5 * 34 * (len(lbl) + len(val)) + 10 for lbl, val in row) + tr.ROW_GAP
  assert tr.draw_trip_row(None, None, 0, 0, need, *row) == (need, 34)
  w, vs = tr.draw_trip_row(None, None, 0, 0, need - 1, *row)
  assert vs == 33 and w <= need - 1


def test_value_size_shrinks_only_on_overflow():
  # Real Inter widths on the 536 px comma 4 screen: full size while the columns fit, smaller only when they don't.
  import json
  import subprocess
  import sys
  import textwrap
  src = textwrap.dedent('''
    import json, raylib_nb as rl
    from openpilot.system.ui.lib.application import gui_app
    rl.set_trace_log_level(rl.TraceLogLevel.LOG_NONE)
    rl.set_config_flags(rl.FLAG_WINDOW_HIDDEN)
    rl.init_window(536, 240, "summary")
    gui_app._load_fonts()
    from openpilot.selfdrive.ui.mici.widgets import drive_summary_card as dsc
    from openpilot.selfdrive.ui.tripstats import card as tc
    out = []
    for metric, driven, streak in ((False, 17.7, 8.0), (False, 99.9, 50.0), (False, 999.9, 100.0),
                                   (True, 999.9, 100.0), (True, 1000.0, 500.0)):
      unit = 1000.0 if metric else 1609.344
      c = dsc.DriveSummaryCard()
      c._cols = tc.card_columns({"m": driven * unit, "e": driven * unit * 0.8, "best_m": streak * unit}, 4, metric)
      rl.begin_drawing()
      c.draw(0, 0, 536, 240)
      rl.end_drawing()
      out.append([c._cols[0][0], c._cols[2][0], len(c._slots), c._val_size, c._unit_size, tc.columns_fit(c._slots, 500)])
    print(json.dumps(out))
  ''')
  res = json.loads(subprocess.check_output([sys.executable, "-c", src], cwd=UI.parents[2], text=True).strip().splitlines()[-1])
  assert res[0] == ["17.7", "8.0", 4, 46, 24, True]
  assert res[1] == ["99.9", "50.0", 3, 46, 24, True]
  assert res[2] == ["999.9", "100.0", 3, 46, 24, True]    # 999.9 mi fits the 3-column slot at full size
  assert res[3] == ["999.9", "100.0", 3, 46, 24, True]
  driven, streak, n, vs, us, fit = res[4]                  # 500.0 km streak is wider than its slot
  assert (driven, streak, n, fit) == ("1000", "500.0", 3, True) and 34 <= vs < 46 and us == round(vs * 24 / 46)
