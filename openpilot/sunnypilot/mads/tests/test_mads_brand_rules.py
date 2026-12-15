from pathlib import Path
import re

import pytest

from opendbc.car import structs
from opendbc.safety import ALTERNATIVE_EXPERIENCE
from opendbc.car.hyundai.values import HyundaiFlags
from opendbc.car.volkswagen.values import VolkswagenFlags
from opendbc.sunnypilot.structs import CarParamsSP
from opendbc.sunnypilot.car.tesla.values import TeslaFlagsSP
from openpilot.conftest import FakeParams
from openpilot.sunnypilot.mads.helpers import MadsSteeringModeOnBrake, mads_has_button, mads_main_reported, read_steering_mode_param, \
                                             set_car_specific_params

BUS = int(TeslaFlagsSP.HAS_VEHICLE_BUS)

_MADS = {"MadsSteeringMode": 0, "MadsUnifiedEngagementMode": False, "MadsMainCruiseAllowed": True, "TeslaMadsScreenButton": 0}


def FakeMadsParams(**values):
  return FakeParams(**{**_MADS, **values})


def car(brand, flags=0, sp_flags=0):
  CP = structs.CarParams(brand=brand, flags=flags)
  CP_SP = CarParamsSP()
  CP_SP.flags = sp_flags
  return CP, CP_SP


@pytest.mark.parametrize("sp_flags, screen", [(0, 0), (BUS, 0), (BUS, 1), (BUS, 3)])
def test_tesla_brake_always_disengages(sp_flags, screen):
  CP, CP_SP = car("tesla", sp_flags=sp_flags)
  params = FakeMadsParams(TeslaMadsScreenButton=screen)
  assert read_steering_mode_param(CP, CP_SP, params) == MadsSteeringModeOnBrake.DISENGAGE
  set_car_specific_params(CP, CP_SP, params)
  assert params.store["MadsSteeringMode"] == 2
  assert "MadsMainCruiseAllowed" not in params.store


def test_brake_mode_kept_elsewhere():
  CP, CP_SP = car("toyota")
  assert read_steering_mode_param(CP, CP_SP, FakeMadsParams(MadsSteeringMode=0)) == MadsSteeringModeOnBrake.REMAIN_ACTIVE


def test_brake_mode_defaults_to_remain_active():
  # same default as sunnypilot, so HKG keeps steering on brake like the stock car
  keys = (Path(__file__).parents[3] / "common/params_keys.h").read_text()
  assert '{"MadsSteeringMode", {PERSISTENT, INT, "0"}}' in keys
  assert MadsSteeringModeOnBrake.REMAIN_ACTIVE == 0


@pytest.mark.parametrize("brand, flags, main", [
  ("toyota", 0, True), ("volkswagen", 0, True), ("volkswagen", VolkswagenFlags.MLB, True),
  ("psa", 0, False), ("byd", 0, False), ("mg", 0, False), ("rivian", 0, False), ("tesla", 0, False), ("body", 0, False),
])
def test_main_reported(brand, flags, main):
  assert mads_main_reported(brand, flags) == main


def test_has_button():
  assert mads_has_button("ford") and mads_has_button("honda") and mads_has_button("chrysler") and mads_has_button("subaru")
  assert not mads_has_button("toyota") and not mads_has_button("hyundai")
  assert mads_has_button("hyundai", HyundaiFlags.HAS_LDA_BUTTON) and mads_has_button("hyundai", HyundaiFlags.CANFD)
  assert not mads_has_button("tesla", 0, BUS, 0) and mads_has_button("tesla", 0, BUS, 1) and not mads_has_button("tesla", 0, 0, 1)


@pytest.mark.parametrize("brand", ["psa", "byd", "mg"])
def test_cruise_only_brands_force_unified(brand):
  CP, CP_SP = car(brand)
  params = FakeMadsParams()
  set_car_specific_params(CP, CP_SP, params)
  assert params.store["MadsUnifiedEngagementMode"] is True
  assert "MadsMainCruiseAllowed" not in params.store
  assert params.store["MadsSteeringMode"] == 0


def test_main_brand_untouched():
  CP, CP_SP = car("toyota")
  params = FakeMadsParams()
  set_car_specific_params(CP, CP_SP, params)
  assert params.store == FakeMadsParams().store


def test_alt_exp_enable_mads_matches_opendbc():
  text = (Path(__file__).parents[3] / "selfdrive/pandad/panda_safety.cc").read_text()
  val = int(re.search(r"const uint16_t ALT_EXP_ENABLE_MADS = (\d+)U;", text).group(1))
  assert val == ALTERNATIVE_EXPERIENCE.ENABLE_MADS
