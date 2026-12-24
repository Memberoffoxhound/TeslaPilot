# Set Speed Assist, from zoompilot, see LICENSE.zoompilot.
import math

import numpy as np

from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.modeld.constants import ModelConstants

LaneChangeState = log.LaneChangeState

PARAM = "SetSpeedAssist"
PARAMS_UPDATE_PERIOD = 3.  # s

MIN_SPEED = 5.0  # m/s. The lift fades in above walking pace, so stop-and-go stays with the model.
FULL_SPEED = 8.0  # m/s
# Except behind a radar lead the model also sees that drives off: the lift comes in at any speed,
# up to the same floor. Not while the model asks for a stop or a blinker is on.
LAUNCH_PROB = 0.5  # modelProb of the radar lead
LAUNCH_V_LEAD_BP = [1.0, 2.0]  # m/s, under way
LAUNCH_V_REL_BP = [0.3, 1.0]  # m/s, pulling away
LAUNCH_A_LEAD_BP = [-0.3, 0.]  # m/s^2, not slowing
LAUNCH_GAP_BP = [4., 5.]  # m to the lead beyond 1 s of travel
LAUNCH_RISE_JERK = 0.6  # m/s^3, stock ACC's rise limit at launch

GAIN_BP = [-0.3, -0.1]  # m/s^2. Model accel over which the lift fades out as the model slows down.
FADE_LAT_BP = [0.6, 1.0]  # m/s^2. Lat acc of the bend now or ahead over which the lift fades out.
HORIZON = 10.0  # s
LEAD_TTC_BP = [15., 25.]  # s. A closing lead counts in full under 15 s, not at all past 25 s.

RISE_JERK = 0.2  # m/s^3. Comfort jerk cap on the lifted candidate's rise.
LIFT_FALL = 2.4  # m/s^3. Slowest the lift eases off, e.g. on a lane change or a bend.
# The bend fade falls at most FADE_JERK / gap a second, so path flicker does not drop the lift.
FADE_JERK = 0.3  # m/s^3
MIN_GAP = 0.05  # m/s^2, only to bound the step at a closed gap

# Stock ACC approach to the target speed, gentler than the cruise planner's.
APPROACH_BP = [0., 4., 9., 14., 18., 25.]  # m/s
APPROACH_V = [1.5, 1.75, 1.45, 1.05, 0.85, 0.65]  # m/s^2
APPROACH_JERK_BP = [8., 14.]  # m/s
APPROACH_JERK_V = [0.1, 0.035]  # m/s^3
APPROACH_PERSONALITY_OFFSET = {
  log.LongitudinalPersonality.relaxed: -0.15,
  log.LongitudinalPersonality.standard: 0.,
  log.LongitudinalPersonality.aggressive: 0.15,
}  # m/s^2

T_IDXS = np.asarray(ModelConstants.T_IDXS)
HORIZON_MASK = T_IDXS <= HORIZON


def _personality_offset(personality) -> float:
  # a capnp enum read from a message compares equal to its raw value but hashes differently
  raw = int(getattr(personality, 'raw', personality))
  for p, offset in APPROACH_PERSONALITY_OFFSET.items():
    if int(p) == raw:
      return offset
  return 0.


def approach_accel(v_ego: float, v_target: float, personality) -> float:
  # under the ceiling, the accel that eases off at a steady jerk and arrives with none left;
  # near or over the target the gap itself, a 1 s line through it
  gap = v_target - v_ego
  jerk = float(np.interp(v_ego, APPROACH_JERK_BP, APPROACH_JERK_V))
  ceiling = float(np.interp(v_ego, APPROACH_BP, APPROACH_V)) + _personality_offset(personality)
  return min(math.sqrt(2. * jerk * max(gap, 0.)), gap, ceiling)


def planned_slowdown(v_ego: float, plan_v: np.ndarray, lead) -> float:
  # m/s the car is set to shed over the horizon: the plan's lowest speed, or a closing lead
  drop = v_ego - float(np.min(plan_v[HORIZON_MASK]))
  if lead.present and math.isfinite(lead.vRel) and math.isfinite(lead.dRel) and lead.vRel < 0.:
    ttc = max(lead.dRel, 0.) / -lead.vRel
    drop = max(drop, -lead.vRel * float(np.interp(ttc, LEAD_TTC_BP, [1., 0.])))
  return drop


def lead_launch(lead, v_ego: float) -> float:
  # 0..1: a lead both the radar and the model see is driving off with room behind it
  if not (lead.present and lead.radar and lead.modelProb >= LAUNCH_PROB and
          all(math.isfinite(x) for x in (lead.dRel, lead.vLead, lead.vRel, lead.aLeadK))):
    return 0.
  return float(min(np.interp(lead.vLead, LAUNCH_V_LEAD_BP, [0., 1.]),
                   np.interp(lead.vRel, LAUNCH_V_REL_BP, [0., 1.]),
                   np.interp(lead.aLeadK, LAUNCH_A_LEAD_BP, [0., 1.]),
                   np.interp(lead.dRel - v_ego, LAUNCH_GAP_BP, [0., 1.])))


class SetSpeedAssist:
  # Lifts the model's accel toward the lead and cruise planners, never lowers it.
  # Only with openpilot longitudinal control.
  def __init__(self, CP, params=None, dt: float = DT_MDL):
    self.allowed = bool(CP.openpilotLongitudinalControl)
    self.params = params or Params()
    self.dt = dt
    self.params_frames = int(PARAMS_UPDATE_PERIOD / dt)
    self.frame = -1
    self.enabled = False
    self._refreshed = False
    self._reset()

  def _reset(self) -> None:
    self.gain = 0.
    self.fade = 0.
    self.plan_fade = 0.
    self.launch = 0.
    self.lift = 0.
    self.e2e = -math.inf  # nothing to rise from yet

  def refresh(self) -> None:
    # called before the planner's boost gate reads enabled, so a switch reaches both the same frame
    self.frame += 1
    self._refreshed = True
    if self.frame % self.params_frames == 0:
      self.enabled = self.allowed and self.params.get_bool(PARAM)

  def update(self, sm, a_model: float, a_floor: float, reset_state: bool) -> float:
    if not self._refreshed:
      self.refresh()
    self._refreshed = False

    # switched off with a lift on: it eases out below, then the assist idles
    if not self.enabled and self.lift == 0.:
      self._reset()
      return a_model
    if not self.allowed or reset_state:
      self._reset()
      return a_model

    md = sm['modelV2']
    cs = sm['carState']
    lead = sm['radarState'].leadOne
    v_ego = cs.vEgo
    vel = np.asarray(md.velocity.x, dtype=float)
    yaw_rate = np.asarray(md.orientationRate.z, dtype=float)
    steer_lat_accel = sm['controlsState'].curvature * v_ego ** 2
    if (len(vel) != ModelConstants.IDX_N or len(yaw_rate) != ModelConstants.IDX_N or
        not (np.isfinite(vel).all() and np.isfinite(yaw_rate).all()) or
        not all(math.isfinite(x) for x in (v_ego, a_model, a_floor, steer_lat_accel))):
      self._reset()
      return a_model

    kappa_ahead = float(np.max((np.abs(yaw_rate) / np.maximum(vel, 1.))[HORIZON_MASK]))
    lat_ahead = max(abs(steer_lat_accel), kappa_ahead * v_ego ** 2)

    self.plan_fade = float(np.interp(-planned_slowdown(v_ego, vel, lead) / HORIZON, GAIN_BP, [0., 1.]))
    at_speed = float(np.interp(v_ego, [MIN_SPEED, FULL_SPEED], [0., 1.]))
    held = at_speed >= 1. or md.action.shouldStop or cs.leftBlinker or cs.rightBlinker
    self.launch = 0. if held else (1. - at_speed) * lead_launch(lead, v_ego)
    self.gain = min(float(np.interp(a_model, GAIN_BP, [0., 1.])), self.plan_fade) * (at_speed + self.launch)
    gap = max(0., a_floor - a_model)
    fade = float(np.interp(lat_ahead, FADE_LAT_BP, [1., 0.]))
    self.fade = max(fade, self.fade - FADE_JERK * self.dt / max(gap, MIN_GAP))

    active = self.enabled and md.meta.laneChangeState == LaneChangeState.off
    target = self.gain * self.fade * gap if active else 0.
    rise_jerk = float(np.interp(self.launch, [0., 1.], [RISE_JERK, LAUNCH_RISE_JERK]))
    rise = max(self.e2e + rise_jerk * self.dt - a_model, 0.)
    # when the model starts to brake the gain drops, and the lift may drop with it in one frame
    fall = max(LIFT_FALL * self.dt, (1. - self.gain) * self.lift)
    self.lift = max(min(target, rise), self.lift - fall)
    self.e2e = a_model + self.lift
    return self.e2e
