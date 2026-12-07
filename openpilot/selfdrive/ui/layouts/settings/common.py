import math

import raylib_nb as rl
from openpilot.common.params import Params
from openpilot.selfdrive.ui.ui_state import ui_state


def restart_needed_callback(_=None):
  ui_state.params.put_bool("OnroadCycleRequested", True)


def alc_cards(brand: str | None = None) -> list[str]:
  bsm = "Tesla's stock" if brand == "tesla" else "the car's"
  return [
    f"Auto Lane Change uses {bsm} blind spot monitoring",
    "to check for a vehicle in the adjacent lane prior to merging.",
    "You are still responsible for ensuring the lane of travel is clear",
    "and agree to intervene as necessary.",
  ]


# 0/1 cycle params: LaneColor (1 tesla), CustomOnroadUi (1 custom), CompassSize (1 large)
LANE_COLOR_LABELS = ("openpilot", "tesla")
ONROAD_UI_LABELS = ("stock UI", "custom UI")
COMPASS_LARGE = 1
COMPASS_SIZE_LABELS = ("small", "large")

# Tesla Autopilot blue, openpilot green
THEME_TESLA_RGB = (62, 140, 235)
THEME_OPENPILOT_RGB = (0, 255, 64)


def _mode(key: str, params: Params | None) -> int:
  value = params.get(key) if params is not None else None
  if value is None:
    return ui_state.ui_modes[key]  # cached by update_params, with the brand default when unset
  return int(value == 1)


def lane_color_mode(params: Params | None = None) -> int:
  return _mode("LaneColor", params)


def lane_color_label(params: Params | None = None) -> str:
  return LANE_COLOR_LABELS[lane_color_mode(params)]


def next_lane_color(params: Params | None = None) -> int:
  return 1 - lane_color_mode(params)


def tesla_theme(params: Params | None = None) -> bool:
  return lane_color_mode(params) == 1


def theme_rgb(params: Params | None = None) -> tuple[int, int, int]:
  return THEME_TESLA_RGB if tesla_theme(params) else THEME_OPENPILOT_RGB


def theme_color(alpha: float = 1.0, params: Params | None = None) -> rl.Color:
  r, g, b = theme_rgb(params)
  a = int(max(0.0, min(1.0, float(alpha))) * 255)
  return rl.Color(r, g, b, a)


def onroad_ui_mode(params: Params | None = None) -> int:
  return _mode("CustomOnroadUi", params)


def onroad_ui_label(params: Params | None = None) -> str:
  return ONROAD_UI_LABELS[onroad_ui_mode(params)]


def next_onroad_ui(params: Params | None = None) -> int:
  return 1 - onroad_ui_mode(params)


def custom_onroad_ui(params: Params | None = None) -> bool:
  return onroad_ui_mode(params) == 1


def compass_size(params: Params | None = None) -> int:
  return _mode("CompassSize", params)


def compass_size_label(params: Params | None = None) -> str:
  return COMPASS_SIZE_LABELS[compass_size(params)]


def next_compass_size(params: Params | None = None) -> int:
  return 1 - compass_size(params)


CARDINALS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def heading_deg() -> float | None:
  sm = ui_state.sm
  if sm.recv_frame["gpsLocationExternal"] > 0 and sm["gpsLocationExternal"].hasFix:
    return sm["gpsLocationExternal"].bearingDeg % 360.0
  if sm.recv_frame["deviceMotion"] > 0 and sm["deviceMotion"].orientationNED.valid:
    return math.degrees(sm["deviceMotion"].orientationNED.z) % 360.0
  return None


def heading_letter() -> str | None:
  deg = heading_deg()
  if deg is None:
    return None
  return CARDINALS[int((deg + 22.5) % 360.0) // 45]
