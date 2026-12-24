import numpy as np
import pytest

from openpilot.common.parameterized import parameterized

import openpilot.cereal.messaging as messaging
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL as DT
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import T_IDXS as T_IDXS_MPC
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner, LongitudinalPlanSource
from openpilot.selfdrive.controls.lib import set_speed_assist as ssa
from openpilot.selfdrive.controls.lib.set_speed_assist import SetSpeedAssist, approach_accel

T_IDXS = ssa.T_IDXS
V_EGO = 20.
V_CRUISE_MS = V_EGO + 5.
A_FLOOR = 0.5
STANDARD = log.LongitudinalPersonality.standard
SETTLE = round(2. / (ssa.RISE_JERK * DT)) + 10
FAR = 80.


def car_params(op_long=True):
  from opendbc.car.honda.interface import CarInterface
  from opendbc.car.honda.values import CAR
  CP = CarInterface.get_non_essential_params(CAR.HONDA_CIVIC)
  CP.openpilotLongitudinalControl = op_long
  return CP


def plan_ramp(v_ego, drop):
  return v_ego - drop * np.minimum(T_IDXS, ssa.HORIZON) / ssa.HORIZON


def build_sm(v_ego=V_EGO, yaw_rate=0., lane_change=False, plan_v=None, lead=None, should_stop=False, blinker=False):
  cs = messaging.new_message('carState')
  cs.carState.vEgo = v_ego
  cs.carState.vCruise = V_CRUISE_MS * 3.6
  cs.carState.leftBlinker = blinker
  md = messaging.new_message('modelV2')
  vel = np.full(len(T_IDXS), v_ego) if plan_v is None else np.broadcast_to(np.asarray(plan_v, dtype=float), T_IDXS.shape)
  md.modelV2.velocity.x = vel.tolist()
  md.modelV2.orientationRate.z = np.broadcast_to(np.asarray(yaw_rate, dtype=float), T_IDXS.shape).tolist()
  md.modelV2.action.shouldStop = should_stop
  md.modelV2.meta.laneChangeState = log.LaneChangeState.laneChangeStarting if lane_change else log.LaneChangeState.off
  ctrl = messaging.new_message('controlsState')
  ctrl.controlsState.longControlState = LongCtrlState.pid
  radar = messaging.new_message('radarState')
  if lead is not None:
    if not isinstance(lead, dict):
      lead = {'dRel': float(lead[0]), 'vRel': float(lead[1])}
    radar.radarState.leadOne = {'present': True, **lead}
  return {
    'carState': cs.carState.as_reader(),
    'modelV2': md.modelV2.as_reader(),
    'controlsState': ctrl.controlsState.as_reader(),
    'radarState': radar.radarState.as_reader(),
  }


def run(ctl, frames, sm, a_model=0., a_floor=A_FLOOR, reset_state=False):
  out = a_model
  for _ in range(frames):
    out = ctl.update(sm, a_model, a_floor, reset_state)
  return out


def new_assist(enabled=True, op_long=True):
  Params().put_bool("SetSpeedAssist", enabled, block=True)
  return SetSpeedAssist(car_params(op_long))


def settled(a_floor=A_FLOOR):
  ctl = new_assist()
  run(ctl, SETTLE, build_sm(), a_floor=a_floor)
  assert ctl.lift == pytest.approx(a_floor)
  return ctl


def bend_ahead(lat):
  return np.asarray([lat / V_EGO if 5. <= t <= 8. else 0. for t in T_IDXS])


class TestSetSpeedAssist(OpenpilotTestCase):
  def test_off_passes_the_model_through(self):
    ctl = new_assist(enabled=False)
    assert run(ctl, 200, build_sm(), a_model=0.1) == 0.1
    assert ctl.lift == 0.

  def test_without_openpilot_long_passes_the_model_through(self):
    ctl = new_assist(op_long=False)
    assert run(ctl, SETTLE, build_sm(), a_model=0.1) == 0.1
    assert not ctl.enabled and ctl.lift == 0.

  def test_reset_drops_the_lift_at_once(self):
    ctl = settled()
    assert run(ctl, 1, build_sm(), a_model=0.05, reset_state=True) == 0.05
    assert ctl.lift == 0.

  @parameterized.expand([
    lambda t: 1.5, lambda t: min(1.0 * t, 0.8)])
  def test_lifted_candidate_rises_on_comfort_jerk(self, floor):
    ctl = new_assist()
    sm = build_sm()
    out = [run(ctl, 1, sm, a_floor=floor(i * DT)) for i in range(SETTLE)]
    assert out[0] == 0.
    assert max(np.diff(out)) <= ssa.RISE_JERK * DT + 1e-9
    second = round(1. / DT)
    assert out[second] == pytest.approx(ssa.RISE_JERK * second * DT, abs=2 * ssa.RISE_JERK * DT)
    assert out[-1] == pytest.approx(floor(SETTLE * DT))

  def test_lift_takes_up_the_models_wander(self):
    ctl = settled()
    assert run(ctl, 1, build_sm(), a_model=ssa.GAIN_BP[1]) == pytest.approx(A_FLOOR)
    assert ctl.lift == pytest.approx(A_FLOOR - ssa.GAIN_BP[1])

  def test_models_own_acceleration_is_never_held_back(self):
    ctl = new_assist()
    lifts = []
    for a_model in np.arange(0., 1.5, 1.0 * DT):
      assert run(ctl, 1, build_sm(), a_model=a_model, a_floor=1.5) >= a_model
      lifts.append(ctl.lift)
    assert max(lifts) <= ssa.RISE_JERK * DT + 1e-9

  def test_never_adds_throttle_over_the_set_speed(self):
    assert run(new_assist(), SETTLE, build_sm(), a_model=-0.05, a_floor=-0.3) == -0.05

  @parameterized.expand([
    ((ssa.MIN_SPEED + ssa.FULL_SPEED) / 2, 0.5), (ssa.MIN_SPEED - 1., 0.)])
  def test_lift_fades_in_above_walking_pace(self, v, gain):
    ctl = new_assist()
    run(ctl, 1, build_sm(v_ego=v), a_floor=1.5)
    assert ctl.gain == pytest.approx(gain)

  def test_leaves_stop_and_go_braking_alone(self):
    assert run(new_assist(), SETTLE, build_sm(v_ego=ssa.MIN_SPEED - 1.), a_model=-0.15) == -0.15

  def test_lets_go_of_the_models_braking_at_once(self):
    ctl = settled(a_floor=1.5)
    assert run(ctl, 1, build_sm(), a_model=-0.5, a_floor=1.5) == -0.5
    assert ctl.lift == 0.

  def test_never_lowers_the_model(self):
    for sm, a_model, a_floor in [(build_sm(), 0.2, -0.5), (build_sm(), -1.5, A_FLOOR),
                                 (build_sm(yaw_rate=bend_ahead(2.)), 0., A_FLOOR)]:
      ctl = settled()
      for _ in range(200):
        assert run(ctl, 1, sm, a_model=a_model, a_floor=a_floor) >= a_model
      assert ctl.lift == 0.

  def test_far_plan_flicker_does_not_move_the_lift(self):
    ctl = settled()
    lifts = []
    for i in range(100):
      dip = 0.99 * -ssa.GAIN_BP[1] * ssa.HORIZON if (i // 5) % 2 else 0.
      lifts.append(run(ctl, 1, build_sm(plan_v=plan_ramp(V_EGO, dip))))
    assert np.ptp(lifts) == 0.
    assert ctl.plan_fade == 1.

  @parameterized.expand([
    (0., 1.), (1., 1.), (2., 0.5), (3., 0.), (8., 0.)])
  def test_plan_drop_fades_the_lift(self, drop, plan_fade):
    ctl = new_assist()
    a_model = -0.05
    run(ctl, SETTLE, build_sm(plan_v=plan_ramp(V_EGO, drop)), a_model=a_model)
    assert ctl.plan_fade == pytest.approx(plan_fade)
    assert ctl.lift == pytest.approx(plan_fade * (A_FLOOR - a_model))

  @parameterized.expand([

    ((60., 0.), 1.), ((60., -0.9), 1.), ((30., -3.), 0.), ((60., -3.), 0.75), ((150., -3.), 1.), ((20., -2.), 0.5), ((60., 2.), 1.),
  ])
  def test_closing_lead_fades_the_lift(self, lead, plan_fade):
    ctl = new_assist()
    run(ctl, SETTLE, build_sm(lead=lead))
    assert ctl.plan_fade == pytest.approx(plan_fade)
    assert ctl.lift == pytest.approx(plan_fade * A_FLOOR)

  @parameterized.expand([
    (0.4, 1.), (0.8, 0.5), (1.2, 0.)])
  def test_a_bend_ahead_fades_the_lift(self, lat, fade):
    ctl = new_assist()
    run(ctl, SETTLE, build_sm(yaw_rate=bend_ahead(lat)))
    assert ctl.fade == pytest.approx(fade)
    assert ctl.lift == pytest.approx(fade * A_FLOOR)

  @parameterized.expand([
    0.5, 1.5])
  def test_bend_flicker_moves_the_lift_on_the_jerk_budget(self, a_floor):
    ctl = settled(a_floor=a_floor)
    lifts = [ctl.lift]
    for i in range(200):
      lat = 0.9 if i % 2 else 0.7
      lifts.append(run(ctl, 1, build_sm(yaw_rate=bend_ahead(lat)), a_floor=a_floor))
    assert max(np.abs(np.diff(lifts))) <= ssa.FADE_JERK * DT + 1e-9
    assert 0.25 * a_floor - 1e-9 <= ctl.lift <= 0.75 * a_floor + 1e-9

  def test_bend_ahead_eases_the_lift_off_on_the_jerk_budget(self):
    ctl = settled(a_floor=1.5)
    lifts = [run(ctl, 1, build_sm(yaw_rate=bend_ahead(1.2)), a_floor=1.5) for _ in range(SETTLE)]
    assert lifts[0] == pytest.approx(1.5 - ssa.FADE_JERK * DT)
    assert lifts[-1] == 0.

  def test_lane_change_drops_the_lift(self):
    ctl = settled()
    run(ctl, 1, build_sm(lane_change=True))
    assert ctl.lift == pytest.approx(A_FLOOR - ssa.LIFT_FALL * DT)

  def test_invalid_model_passes_through(self):
    ctl = settled()
    sm = build_sm(plan_v=[float('nan') if t > 5. else V_EGO for t in T_IDXS])
    assert run(ctl, 1, sm, a_model=0.05) == 0.05
    assert ctl.lift == 0.
    assert run(ctl, 1, build_sm(v_ego=float('nan')), a_model=0.05) == 0.05

  def test_switch_off_lets_the_lift_out_at_lift_fall(self):
    ctl = settled()
    lift = ctl.lift
    Params().put_bool("SetSpeedAssist", False, block=True)
    ctl.enabled = False
    out = run(ctl, 1, build_sm())
    assert out == pytest.approx(lift - ssa.LIFT_FALL * DT)
    run(ctl, round(lift / (ssa.LIFT_FALL * DT)) + 2, build_sm())
    assert ctl.lift == 0.
    assert run(ctl, 1, build_sm(), a_model=0.3) == 0.3

  def test_refresh_reads_the_toggle_once_per_frame(self):
    ctl = new_assist()
    ctl.refresh()
    ctl.update(build_sm(), 0., A_FLOOR, False)
    assert ctl.frame == 0


V_CREEP = 1.
DEPARTING = {'radar': True, 'modelProb': 0.9, 'dRel': 14., 'vLead': 3., 'vRel': 2., 'aLeadK': 0.8}
NO_LAUNCH = [
  {'lead': None},
  {'lead': {**DEPARTING, 'radar': False}},
  {'lead': {**DEPARTING, 'modelProb': 0.3}},
  {'lead': {**DEPARTING, 'vLead': 0.5}},
  {'lead': {**DEPARTING, 'vRel': 0.}},
  {'lead': {**DEPARTING, 'aLeadK': -0.5}},
  {'lead': {**DEPARTING, 'dRel': 4.}},
  {'should_stop': True},
  {'blinker': True},
]


class TestSetSpeedAssistLaunch(OpenpilotTestCase):
  def test_departing_radar_lead_lets_the_lift_in(self):
    ctl = new_assist()
    sm = build_sm(v_ego=V_CREEP, lead=DEPARTING)
    out = [0.] + [run(ctl, 1, sm) for _ in range(round(A_FLOOR / (ssa.LAUNCH_RISE_JERK * DT)) + 5)]
    assert max(np.diff(out)) <= ssa.LAUNCH_RISE_JERK * DT + 1e-9
    assert max(out) <= A_FLOOR + 1e-9
    assert out[-1] == pytest.approx(A_FLOOR)
    assert ctl.launch == 1.

  @parameterized.expand(NO_LAUNCH)
  def test_launch_needs_every_condition(self, change):
    ctl = new_assist()
    assert run(ctl, 100, build_sm(v_ego=V_CREEP, **{'lead': DEPARTING, **change})) == 0.
    assert ctl.launch == 0.

  @parameterized.expand([(change, 0.) for change in NO_LAUNCH] + [({}, -0.5)])
  def test_launch_lift_lets_go_at_once(self, change, a_model):
    ctl = new_assist()
    assert run(ctl, 100, build_sm(v_ego=V_CREEP, lead=DEPARTING)) == pytest.approx(A_FLOOR)
    assert run(ctl, 1, build_sm(v_ego=V_CREEP, **{'lead': DEPARTING, **change}), a_model=a_model) == a_model

  def test_departing_lead_does_not_change_the_rise_at_speed(self):
    ctl = new_assist()
    sm = build_sm(lead=DEPARTING)
    out = [0.] + [run(ctl, 1, sm) for _ in range(50)]
    assert max(np.diff(out)) <= ssa.RISE_JERK * DT + 1e-9
    assert ctl.launch == 0.


class TestApproach(OpenpilotTestCase):
  def test_approach_closes_small_gaps_gently(self):
    for v, ceiling in zip(ssa.APPROACH_BP, ssa.APPROACH_V, strict=True):
      assert approach_accel(v, v + FAR, STANDARD) == pytest.approx(ceiling)
    assert approach_accel(V_EGO, V_EGO + 1., STANDARD) < 0.42

  @parameterized.expand([
    5., 15., 25.])
  def test_approach_is_continuous_at_the_target(self, v):
    gaps = np.linspace(-1., 10., 11001)
    paces = np.array([approach_accel(v - g, v, STANDARD) for g in gaps])
    assert all(np.diff(paces) >= 0.)
    assert approach_accel(v, v, STANDARD) == 0.

  @parameterized.expand([
    0.01, 0.05])
  def test_approach_settles_on_the_gap_near_the_target(self, gap):
    for v in ssa.APPROACH_BP:
      assert approach_accel(v - gap, v, STANDARD) == pytest.approx(gap)

  @parameterized.expand([
    0., 0.5, 5.])
  def test_approach_pulls_back_over_the_target(self, over):
    for personality in (log.LongitudinalPersonality.relaxed, STANDARD, log.LongitudinalPersonality.aggressive):
      for v in ssa.APPROACH_BP:
        assert approach_accel(v + over, v, personality) == pytest.approx(-over)

  def test_approach_follows_the_personality(self):
    def personality(name):
      msg = messaging.new_message('selfdriveState')
      msg.selfdriveState.personality = name
      return msg.as_reader().selfdriveState.personality
    relaxed, standard, aggressive = (personality(n) for n in ('relaxed', 'standard', 'aggressive'))
    for v in ssa.APPROACH_BP:
      r, s, a = (approach_accel(v, v + FAR, p) for p in (relaxed, standard, aggressive))
      assert r == pytest.approx(s - 0.15) and a == pytest.approx(s + 0.15)


class FakeSubMaster(dict):
  logMonoTime = {'modelV2': 0}

  def all_checks(self):
    return True


class FixedBoost:
  def __init__(self, boost):
    self.boost = boost

  def reset(self):
    pass

  def update(self, sm, output_a_target_e2e, curve_offset):
    return output_a_target_e2e + self.boost


def planner_sm(engaged=True, personality=STANDARD):
  sm = build_sm()
  md = sm['modelV2'].as_builder()
  md.action.desiredAcceleration = 0.
  sds = messaging.new_message('selfdriveState')
  sds.selfdriveState.enabled = engaged
  sds.selfdriveState.personality = personality
  vp = messaging.new_message('vehicleParameters')
  return {**sm, 'modelV2': md.as_reader(), 'selfdriveState': sds.selfdriveState.as_reader(),
          'vehicleParameters': vp.vehicleParameters.as_reader()}


def planner(mocker, enabled, op_long=True, engaged=None, personality=STANDARD, boost=0.1, frames=200, mpc_accel=2.):
  Params().put_bool("SetSpeedAssist", enabled, block=True)
  p = LongitudinalPlanner(car_params(op_long), init_v=V_EGO)
  p.accel_boost = FixedBoost(boost)
  mpc = p.mpc

  def mpc_update(model, radarstate, personality=None):
    mpc.v_solution = mpc.x0[1] + mpc_accel * T_IDXS_MPC
    mpc.a_solution = np.full(len(T_IDXS_MPC), mpc_accel)
    mpc.j_solution = np.zeros(len(T_IDXS_MPC) - 1)
    mpc.source = LongitudinalPlanSource.lead0
  mocker.patch.object(mpc, 'update', side_effect=mpc_update)

  if engaged is None:
    engaged = not op_long
  sm = planner_sm(engaged=engaged, personality=personality)
  sm = FakeSubMaster(sm)
  for _ in range(frames):
    p.update(sm)
  return p


class TestSetSpeedAssistPlanner(OpenpilotTestCase):
  def test_off_is_the_boosted_model(self, mocker):
    p = planner(mocker, False)
    assert p.mpc.source == LongitudinalPlanSource.e2e
    assert p.output_a_target == pytest.approx(0.1)

  def test_on_without_openpilot_long_is_the_boosted_model(self, mocker):
    p = planner(mocker, True, op_long=False)
    assert p.output_a_target == pytest.approx(0.1)
    assert p.set_speed_assist.lift == 0.

  def test_on_drives_to_the_set_speed(self, mocker):
    p = planner(mocker, True)
    approach = approach_accel(V_EGO, V_CRUISE_MS, STANDARD)
    assert p.a_cruise > 1. > approach
    assert p.output_a_target == pytest.approx(approach)
    assert p.set_speed_assist.lift == pytest.approx(approach)

    pm = mocker.MagicMock()
    p.publish(FakeSubMaster(planner_sm()), pm)
    plan = pm.send.call_args.args[1].longitudinalPlan
    assert plan.setSpeedAssist == pytest.approx(p.set_speed_assist.lift)

  def test_behind_a_lead_follows_the_lead_mpc(self, mocker):
    p = planner(mocker, True, mpc_accel=0.3)
    assert p.set_speed_assist.lift == pytest.approx(0.3)
    assert p.output_a_target == pytest.approx(0.3)

  def test_engaged_aggressive_drives_at_its_approach_pace(self, mocker):
    aggressive = log.LongitudinalPersonality.aggressive
    p = planner(mocker, True, engaged=True, personality=aggressive)
    assert p.output_a_target == pytest.approx(approach_accel(V_EGO, V_CRUISE_MS, aggressive))

  def test_boost_only_with_assist_off(self, mocker):
    on = planner(mocker, True, boost=0.1)
    unboosted = planner(mocker, True, boost=0.)
    assert on.output_a_target == pytest.approx(unboosted.output_a_target)
    assert on.set_speed_assist.lift == pytest.approx(unboosted.set_speed_assist.lift)

  def test_no_boost_on_the_frame_the_assist_switches_on(self, mocker):
    on = planner(mocker, True, frames=1, boost=0.5)
    unboosted = planner(mocker, True, frames=1, boost=0.)
    assert on.set_speed_assist.enabled
    assert on.output_a_target == pytest.approx(unboosted.output_a_target)

  def test_one_planner_frame_is_one_assist_frame(self, mocker):
    p = planner(mocker, True, frames=3)
    assert p.set_speed_assist.frame == 2
