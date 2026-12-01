from openpilot.selfdrive.ui.layouts.settings import common


def test_invalidate_rereads_at_once(monkeypatch):
  reads = iter(["calibrated", "uncalibrated"])
  monkeypatch.setattr(common, "calib_button_value", lambda params, compact: next(reads))
  calib = common.CalibValue(None)
  assert calib() == "calibrated"
  assert calib() == "calibrated"  # cached inside CALIB_REFRESH_S
  calib.invalidate()
  assert calib() == "uncalibrated"
