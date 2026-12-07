from pathlib import Path

import pytest

from openpilot.conftest import FakeParams
from openpilot.selfdrive.ui.layouts.settings.common import alc_cards
from openpilot.selfdrive.ui.ui_state import read_ui_mode

DEFAULTS = {"LaneColor": 1, "CustomOnroadUi": 0}


@pytest.mark.parametrize("brand, mode", [("tesla", 1), (None, 1), ("hyundai", 0)])
def test_unset_theme_is_tesla_only_on_tesla(brand, mode):
  assert read_ui_mode(FakeParams(defaults=DEFAULTS), "LaneColor", brand) == mode


@pytest.mark.parametrize("value", [0, 1])
def test_set_theme_wins(value):
  for brand in ("tesla", "hyundai"):
    assert read_ui_mode(FakeParams(LaneColor=value, defaults=DEFAULTS), "LaneColor", brand) == value


def test_other_modes_keep_their_default():
  assert read_ui_mode(FakeParams(defaults={"CustomOnroadUi": 1}), "CustomOnroadUi", "hyundai") == 1


def test_alc_text_names_tesla_only_on_tesla():
  assert "Tesla" in alc_cards("tesla")[0]
  assert all("Tesla" not in c for c in alc_cards("hyundai") + alc_cards())


def test_custom_onroad_ui_default_is_on():
  keys = (Path(__file__).parents[3] / "common/params_keys.h").read_text()
  assert '{"CustomOnroadUi", {PERSISTENT, INT, "1"}}' in keys
