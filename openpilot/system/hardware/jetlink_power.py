# A shutdown asks the accelerator to power off first and waits until jetlink allows it,
# or ACCELERATOR_OFF_WAIT_T. No drive may start meanwhile.
import time
from collections.abc import Callable

from openpilot.selfdrive import jetlink_adapter

# jetlink's SHUTDOWN_TIMEOUT plus 5 s
ACCELERATOR_OFF_WAIT_T = 25.0 + 5.0


class JetlinkPower:
  def __init__(self, now: Callable[[], float] = time.monotonic, log=None, params=None) -> None:
    self.now = now
    self.log = log
    self.params = params
    self.accelerator_off_ts: float | None = None
    self._alert_error: str | None = None
    # the chestnut may only have power onroad, the offroad model manager still needs to know it
    self.chestnut_seen = params.get_bool("ChestnutSeen") if params is not None else False
    self._chestnut_boot = False

  @property
  def powering_off(self) -> bool:
    return self.accelerator_off_ts is not None

  def alerts(self, set_offroad_alert: Callable[..., None], device_state=None) -> None:
    if device_state is not None and self.params is not None:
      if not self._chestnut_boot:
        self._chestnut_boot = True
        if not device_state.chestnutPresent and self.params.get("JetlinkLink", return_default=True) not in (jetlink_adapter.USB, jetlink_adapter.IOS):
          if self.chestnut_seen:
            self.chestnut_seen = False
            self.params.put_bool("ChestnutSeen", False)
      if device_state.chestnutPresent and not self.chestnut_seen:
        self.chestnut_seen = True
        self.params.put_bool("ChestnutSeen", True)
    # never takes hardwared down
    try:
      accelerator_error = jetlink_adapter.reason()
      set_offroad_alert("Offroad_AcceleratorUnavailable", accelerator_error is not None, extra_text=accelerator_error)
      self._alert_error = None
    except Exception as e:
      if self.log is not None and self._alert_error != (text := f"{type(e).__name__}: {e}"):
        self._alert_error = text
        self.log.exception(f"jetlink: offroad alert failed: {text}")

  def shutdown_ready(self, should_shutdown: bool, off_ts: float | None) -> bool:
    if should_shutdown and self.accelerator_off_ts is None:
      if self.log is not None:
        self.log.warning(f"shutting device down, offroad since {off_ts}")
      self.accelerator_off_ts = self.now()
    wanted = self.accelerator_off_ts is not None
    ready = jetlink_adapter.shutdown_step(wanted, f"comma shutting down, offroad since {off_ts}")
    return wanted and (ready or self.now() - self.accelerator_off_ts >= ACCELERATOR_OFF_WAIT_T)
