# onroad events for a big model that joins mid-drive, ported from zoompilot. Nothing here disengages.
from openpilot.cereal import log
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive import jetlink_adapter

EventName = log.OnroadEvent.EventName


class JetlinkEvents:
  OPTIONAL_PROCESSES = frozenset({jetlink_adapter.OWNER})

  def __init__(self):
    # None with the link off
    self.swap = jetlink_adapter.swap_events(DT_CTRL)

  @property
  def settling(self) -> bool:
    return self.swap is not None and self.swap.settling

  def update(self, sm, in_control: bool, events) -> None:
    if self.swap is None:
      return
    fresh = sm.seen['modelV2'] and sm.alive['modelV2'] and sm.valid['modelV2']
    big = sm.alive['modelV2'] and sm.valid['modelV2'] and sm['modelV2'].big
    flags = self.swap.update(fresh, big, in_control)
    if flags.offer:
      events.add(EventName.jetlinkBigModelAvailable)
    if flags.link_lost:
      events.add(EventName.jetlinkBigModelLost)
    if flags.no_entry:
      events.add(EventName.bigModelLoading)
    if flags.chime:
      events.add(EventName.jetlinkBigModelActive)
