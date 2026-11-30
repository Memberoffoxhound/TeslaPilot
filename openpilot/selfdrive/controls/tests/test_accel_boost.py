import numpy as np
import pytest

import openpilot.cereal.messaging as messaging
from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib.accel_boost import AccelBoost
from openpilot.selfdrive.modeld.constants import ModelConstants

T_IDXS = np.asarray(ModelConstants.T_IDXS)
V_EGO = 20.
SETTLE = round(10. / DT_MDL)
Personality = log.LongitudinalPersonality


def build_sm(plan_ahead=2., personality=Personality.standard):
  cs = messaging.new_message('carState')
  cs.carState.vEgo = V_EGO
  md = messaging.new_message('modelV2')
  md.modelV2.position.t = T_IDXS.tolist()
  md.modelV2.position.x = ((V_EGO + plan_ahead) * T_IDXS).tolist()
  sds = messaging.new_message('selfdriveState')
  sds.selfdriveState.personality = personality
  return {'carState': cs.carState, 'modelV2': md.modelV2, 'selfdriveState': sds.selfdriveState}


def run(ab, sm, a_model, frames=SETTLE, curve_offset=0.):
  out = a_model
  for _ in range(frames):
    out = ab.update(sm, a_model, curve_offset)
  return out


@pytest.mark.parametrize("personality, bias, gain", [
  (Personality.relaxed, 0., 0.),
  (Personality.standard, 0.15, 0.1),
  (Personality.aggressive, 0.3, 0.2),
])
def test_bias_and_gain_on_clear_road(personality, bias, gain):
  sm = build_sm(personality=personality)
  assert run(AccelBoost(), sm, 1.0) == pytest.approx(1.0 + gain * 1.0 + bias, abs=1e-3)
  # gain only boosts gas, never braking
  assert run(AccelBoost(), sm, -1.0) == pytest.approx(-1.0 + bias, abs=1e-3)


def test_slower_plan_closes_gate():
  ab = AccelBoost()
  run(ab, build_sm(), 1.0)
  assert run(ab, build_sm(plan_ahead=-5.), 1.0, frames=round(1. / DT_MDL)) == 1.0


def test_curve_closes_gate():
  ab = AccelBoost()
  run(ab, build_sm(), 1.0)
  assert run(ab, build_sm(), 1.0, frames=1, curve_offset=0.5) == 1.0


def test_bias_returns_slowly():
  ab = AccelBoost()
  run(ab, build_sm(), 0.)
  run(ab, build_sm(plan_ahead=-5.), 0., frames=round(1. / DT_MDL))
  sm = build_sm()
  biases = [run(ab, sm, 0., frames=1) for _ in range(SETTLE)]
  assert biases[0] == 0.
  assert np.all(np.diff(biases) >= 0.)
  assert biases[round(0.5 / DT_MDL) - 1] < 0.1
  assert biases[-1] == pytest.approx(0.15, abs=1e-3)
