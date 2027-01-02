# Post-drive summary hooks and Home Day/Week trip row layout rules.
from pathlib import Path

UI = Path(__file__).resolve().parents[1]


def test_ui_hooks_present():
  main = (UI / "mici/layouts/main.py").read_text()
  assert "tripstats.tick(ui_state)" in main
  assert "PostDriveMici(" in main
  assert "DriveSummaryCard" not in main
  assert "_summary" not in (UI / "mici/onroad/augmented_road_view.py").read_text()
  assert "draw_trip_row(" in (UI / "mici/layouts/home.py").read_text()


def test_home_row_day_label_fit(monkeypatch):
  import importlib
  import sys
  import types

  def measure(font, text, size):
    return types.SimpleNamespace(x=0.5 * size * len(text))

  monkeypatch.setitem(sys.modules, "openpilot.system.ui.lib.text_measure", types.SimpleNamespace(measure_text_cached=measure))
  monkeypatch.delitem(sys.modules, "openpilot.selfdrive.ui.mici.widgets.trip_row", raising=False)
  tr = importlib.import_module("openpilot.selfdrive.ui.mici.widgets.trip_row")
  assert tr.HOME_LABEL == tr.BLOCK_VALUE == 34 and tr.ROW_GAP == 14 and tr.BLOCK_LABEL == 30
  home_src = (UI / "mici/layouts/home.py").read_text()
  assert '("day", ' in home_src and '("week", ' in home_src and '"Today ' not in home_src
  monkeypatch.setattr(tr, "_draw_pair", lambda r, b, x, y, lbl, val, ls, vs: x + tr.measure_text_cached(0, lbl, ls).x + 10 +
                      tr.measure_text_cached(0, val, vs).x)
  row = (("day", "52mi 24%"), ("week", "330mi 64%"))
  need = sum(0.5 * 34 * (len(lbl) + len(val)) + 10 for lbl, val in row) + tr.ROW_GAP
  assert tr.draw_trip_row(None, None, 0, 0, need, *row) == (need, 34)
  w, vs = tr.draw_trip_row(None, None, 0, 0, need - 1, *row)
  assert vs == 33 and w <= need - 1
