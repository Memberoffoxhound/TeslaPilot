# Tesla step aside: Tesla Autosteer, FSD and Summon drive untouched. Stdlib only, so it unit-tests without a build.
from __future__ import annotations

from dataclasses import dataclass

PARAM_ENABLED = "TeslaStepAside"       # Settings toggle, default on
PARAM_STEPPED = "TeslaSteppedAside"    # this onroad session is stepped aside

AP_STATE_AVAILABLE = 2
AP_ACTIVE_STATES = frozenset({3, 4, 5, 6, 8})   # ACTIVE_NOMINAL/RESTRICTED/NAV/FSD, ABORTING
STEER_TYPE_FSD = 4
AUTOPARK_ACTIVE_STATES = frozenset({2, 3, 4, 5, 7, 9})
ACC_STATE_CANCEL_SILENT = 13

SELECTED_SILENT_RUN_S = 1.5   # TACC scroll-wheel cancel blips are <= 0.41 s
AVAILABLE_HOLD_S = 2.0        # AVAILABLE flickers with UNAVAILABLE while parked
ENTER_DEBOUNCE_S = 0.2        # stock must own the car this long before a mid-run cycle
RETURN_CLEAR_S = 3.0          # stock idle and on TACC this long before coming back
MIN_STEPPED_S = 5.0           # never cycle back sooner than this after stepping aside
STARTUP_OBSERVE_S = 2.0       # card watches CAN this long before publishing CarParams
ALERT_S = 5.0                 # UI keeps the display on this long after stepping aside


@dataclass(frozen=True)
class StockSignals:
  ap_state: int = 0
  steer_type: int = 0
  autopark_state: int = 0
  acc_state: int = 0


def read_signals(can_parsers) -> StockSignals:
  # every message here is one carstate reads, so the parsers already track them
  party, ap = can_parsers["party"], can_parsers["ap_party"]
  return StockSignals(
    ap_state=int(ap.vl["DAS_status"]["DAS_autopilotState"]),
    steer_type=int(ap.vl["DAS_steeringControl"]["DAS_steeringControlType"]),
    autopark_state=int(party.vl["DI_state"]["DI_autoparkState"]),
    acc_state=int(ap.vl["DAS_control"]["DAS_accState"]),
  )


class StockDetector:
  def __init__(self) -> None:
    self.silent_since: float | None = None
    self.available_t: float | None = None
    self.active = False
    self.selected = False

  def update(self, s: StockSignals, now: float) -> bool:
    self.active = (s.ap_state in AP_ACTIVE_STATES or s.steer_type == STEER_TYPE_FSD or
                   s.autopark_state in AUTOPARK_ACTIVE_STATES)

    if s.acc_state == ACC_STATE_CANCEL_SILENT:
      if self.silent_since is None:
        self.silent_since = now
    else:
      self.silent_since = None
    if s.ap_state == AP_STATE_AVAILABLE:
      self.available_t = now

    selected_silent = self.silent_since is not None and now - self.silent_since >= SELECTED_SILENT_RUN_S
    selected_available = self.available_t is not None and now - self.available_t <= AVAILABLE_HOLD_S
    self.selected = selected_silent or selected_available
    return self.owns

  @property
  def owns(self) -> bool:
    return self.active or self.selected


ENTER = "enter"
RETURN = "return"


class StepAsideController:
  # enter once Tesla owns the car and openpilot is disengaged; return once Tesla is idle
  # and the car is in Park or cruise is off. Each request is made once; the onroad cycle restarts card.

  def __init__(self, stepped_aside: bool, start_t: float) -> None:
    self.stepped_aside = stepped_aside
    self.start_t = start_t
    self.owns_since: float | None = None
    self.clear_since: float | None = None
    self.requested: str | None = None

  def update(self, owns: bool, op_enabled: bool, park: bool, cruise_enabled: bool, now: float) -> str | None:
    if self.requested is not None:
      return None

    if owns:
      self.clear_since = None
      if self.owns_since is None:
        self.owns_since = now
    else:
      self.owns_since = None
      if self.clear_since is None:
        self.clear_since = now

    if self.stepped_aside:
      if (not owns and now - self.start_t >= MIN_STEPPED_S and now - self.clear_since >= RETURN_CLEAR_S and
          (park or not cruise_enabled)):
        self.requested = RETURN
    elif owns and not op_enabled and now - self.owns_since >= ENTER_DEBOUNCE_S:
      self.requested = ENTER
    return self.requested


def enabled(params) -> bool:
  return params.get_bool(PARAM_ENABLED)


def stepped_aside(params) -> bool:
  return params.get_bool(PARAM_STEPPED)


def is_park(gear) -> bool:
  # capnp CarState reads the enum by name; opendbc's GearShifter.park is 1
  return str(gear) == "park" or (isinstance(gear, int) and gear == 1)


class TeslaStepAside:
  def __init__(self, CI, params) -> None:
    self.CI = CI
    self.params = params
    self.detector = StockDetector()
    self.stepped_aside = stepped_aside(params)   # sticky across an onroad cycle we asked for
    self.startup_owned = False
    self.controller: StepAsideController | None = None

  def observe(self, now: float) -> bool:
    return self.detector.update(read_signals(self.CI.can_parsers), now)

  def observe_startup(self, recv, clock, duration: float = STARTUP_OBSERVE_S) -> bool:
    # watch CAN before CarParams goes out
    t0 = clock()
    while True:
      now = clock()
      packets = recv()
      if packets:
        self.CI.update(packets)
        if self.observe(now):
          self.startup_owned = True
          if self.detector.active:
            break
      if now - t0 >= duration:
        break
    if self.startup_owned:
      self.stepped_aside = True
    return self.stepped_aside

  def start(self, now: float) -> None:
    self.params.put_bool(PARAM_STEPPED, self.stepped_aside, block=True)
    self.controller = StepAsideController(self.stepped_aside, now)

  def update(self, CS, op_enabled: bool, now: float) -> str | None:
    owns = self.observe(now)
    park = is_park(CS.gearShifter)
    action = self.controller.update(owns, op_enabled, park, CS.cruiseState.enabled, now)
    if action is not None:
      self.params.put_bool(PARAM_STEPPED, action == ENTER, block=True)
      self.params.put_bool("OnroadCycleRequested", True, block=True)
    return action
