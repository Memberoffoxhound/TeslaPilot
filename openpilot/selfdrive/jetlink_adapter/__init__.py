# jetlink runs the large driving model on an attached Jetson, Mac or iPhone.
# Ported from zoompilot, see LICENSE.zoompilot. manager imports this module and
# runs it as jetlinkd, so the top level imports the standard library only.
from __future__ import annotations

import functools
import os
import threading
from collections import namedtuple
from pathlib import Path

# jetlink.openpilot API version; any other is treated as jetlink being absent
API = 4

OWNER = 'jetlinkd'

# jetlink.openpilot.MODES, so the panels build the setting without a jetlink checkout
MODES = ('off', 'usb', 'ios')
OFF = MODES.index('off')
USB, IOS = MODES.index('usb'), MODES.index('ios')
# jetlink's wifi, set over SSH only, so not in the panels
WIFI = len(MODES)

_Keys = namedtuple('_Keys', 'link offroad progress spec big_model catalog charge_phone select')
KEYS = _Keys(link='JetlinkLink', offroad='IsOffroad', progress='AcceleratorProgress', spec='JetlinkSpec',
             big_model='ModelManager_ActiveBundleChestnut',
             catalog='ModelManager_ModelsCache_Chestnut', charge_phone='JetlinkChargePhone',
             select='ModelManager_DownloadRef')

_AGNOS = os.path.isfile('/AGNOS')


def _params_dir() -> Path:
  # params.cc's rule, from the environment only so it never raises
  prefix = os.environ.get('OPENPILOT_PREFIX', '')
  root = os.environ.get('PARAMS_ROOT')
  if root is None:
    root = '/data/params' if _AGNOS else os.environ.get('HOME', '') + '/.comma' + prefix + '/params'
  return Path(root) / os.environ.get('OPENPILOT_PREFIX', 'd')


def _link() -> int:
  # the stored JetlinkLink index, 0 when missing or unreadable
  try:
    return int((_params_dir() / KEYS.link).read_bytes())
  except (OSError, ValueError):
    return 0


def link_on() -> bool:
  return 0 < _link() <= WIFI


def chestnut_cable(connected: bool | None = None) -> bool:
  # a cable counts unless Jetlink holds the port (usb or ios); wifi leaves it free
  from openpilot.common.hardware.usb import cable_connected, usb_host_connected
  if connected is None:
    connected = cable_connected()
  return connected and _link() not in (USB, IOS) and not usb_host_connected()


@functools.cache
def _adapter_class():
  from jetlink.openpilot.interface import Keys
  from jetlink.openpilot.stock import Stock

  class Adapter(Stock):
    KEYS = Keys(**KEYS._asdict())

    def chestnut_present(self) -> bool:
      from openpilot.selfdrive.modeld.helpers import chestnut_present
      return chestnut_present()

    def small_reset(self, small):
      # modeld swaps each state with its next output, so zero both
      from jetlink.openpilot.warp import reset_queues
      queues = [t for name, nxt in small.state_pairs.items() for t in (small.input_queues[name], small.outputs[nxt])]
      return reset_queues(queues, (small.packed_input,), small.prev_desire)

  return Adapter


def adapter():
  return _adapter_class()()


def owner_config():
  return _adapter_class().owner_config()


def main() -> None:
  _adapter_class().main()


# one per process, made on first use, so prepare() and attach() reach the same jetlink
_hooks = None
_making = threading.Lock()


def hooks():
  global _hooks
  with _making:
    if _hooks is None:
      _hooks = _guard()
    return _hooks


def _guard():
  try:
    import jetlink
    if getattr(jetlink, '__file__', None) is None:
      return _Off()  # empty jetlink_repo
    from jetlink.openpilot.hooks import Hooks
  except ModuleNotFoundError as e:
    if e.name == 'jetlink':
      return _Off()
    if (e.name or '').startswith('jetlink.'):
      return _unusable("jetlink package too old for this build", e)
    return _unusable(f"jetlink failed to load: {e}", e)
  except Exception as e:
    return _unusable(f"jetlink failed to load: {type(e).__name__}: {e}", e)
  try:
    return Hooks(API, adapter, link_on=link_on, log=_cloudlog)
  except Exception as e:
    return _unusable(str(e), e)


def _cloudlog():
  from openpilot.common.swaglog import cloudlog
  return cloudlog


def _unusable(why: str, error: Exception) -> _Off:
  try:
    _cloudlog().error("jetlink: %s", why, exc_info=error)
  except Exception:
    pass
  return _Off(why)


class _Off:
  # every hook with the link off; a wanted power-off goes ahead
  ANSWERS = {'should_run': False, 'status': None, 'prepare': False, 'attach': lambda model, *_: model,
             'handed_over': False, 'state': 'none', 'shutdown_step': lambda wanted, reason='': wanted,
             'model_state': None, 'lists_big_models': False, 'big_catalog': None, 'listed_ref': None,
             'swap_events': None, 'runtime': None}

  def __init__(self, why: str = ''):
    self.why = why

  def reason(self) -> str | None:
    return self.why if self.why and link_on() else None

  def __getattr__(self, name: str):
    if name not in self.ANSWERS:
      raise AttributeError(name)
    answer = self.ANSWERS[name]
    return answer if callable(answer) else lambda *args: answer


def _hook(name: str):
  def call(*args):
    return getattr(hooks(), name)(*args)
  call.__name__ = call.__qualname__ = name
  return call


HOOK_NAMES = (*_Off.ANSWERS, 'reason')
(should_run, status, prepare, attach, handed_over, state, shutdown_step, model_state, lists_big_models,
 big_catalog, listed_ref, swap_events, runtime, reason) = map(_hook, HOOK_NAMES)


def default_big_model(chestnut: bool, jetlink) -> str:
  # an empty big-model slot runs jetlink's default without a chestnut, else the model manager's default
  from openpilot.sunnypilot.models.model_name import DEFAULT_BIG_MODEL, bundled_big_model_name
  if not chestnut and jetlink is not None and getattr(jetlink, 'default_model', None):
    return jetlink.default_model
  return bundled_big_model_name() if chestnut else DEFAULT_BIG_MODEL
