from openpilot.selfdrive.ui.ui_state import ui_state


def restart_needed_callback(_=None):
  ui_state.params.put_bool("OnroadCycleRequested", True)


ALC_CARDS = [
  "Auto Lane Change uses Tesla's stock blind spot monitoring",
  "to check for a vehicle in the adjacent lane prior to merging.",
  "You are still responsible for ensuring the lane of travel is clear",
  "and agree to intervene as necessary.",
]
