# every attribute jetlink reads off the small model is one stock ModelState sets
# or the adapter fills, and a real JoiningModelState swaps onto the large model.
import ast
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

from openpilot.selfdrive import jetlink_adapter as ja

ROOT = Path(__file__).resolve().parents[4]
MODELD = ROOT / 'openpilot/selfdrive/modeld/modeld.py'


def _loads(tree: ast.AST, base) -> set[str]:
  # Attribute names read (not assigned) off the expression `base` matches.
  return {n.attr for n in ast.walk(tree)
          if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load) and base(n.value)}


def _function(tree: ast.AST, name: str) -> ast.AST:
  return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)


def _jetlink_source(module: str) -> ast.AST:
  mod = pytest.importorskip(module)
  return ast.parse(Path(mod.__file__).read_text())


def _model_state_attrs() -> set[str]:
  # assigned on self anywhere in the class, and its methods
  cls = next(n for n in ast.walk(ast.parse(MODELD.read_text())) if isinstance(n, ast.ClassDef) and n.name == 'ModelState')
  attrs = {n.attr for n in ast.walk(cls) if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store)
           and isinstance(n.value, ast.Name) and n.value.id == 'self'}
  attrs |= {n.name for n in cls.body if isinstance(n, ast.FunctionDef)}
  attrs |= {n.target.id for n in cls.body if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)}
  return attrs


def _small_reads() -> set[str]:
  # self._small.X and self._active.X in the joining model, and model.X / keeper.X in warp.prepare_reset
  joining = _jetlink_source('jetlink.openpilot.joining')
  # self._active is the small model until a swap lands
  reads = _loads(joining, lambda v: isinstance(v, ast.Attribute) and v.attr in ('_small', '_active')
                 and isinstance(v.value, ast.Name) and v.value.id == 'self')
  reset = _function(_jetlink_source('jetlink.openpilot.warp'), 'prepare_reset')
  reads |= _loads(reset, lambda v: isinstance(v, ast.Name) and v.id in ('model', 'keeper'))
  return reads


def test_model_state_covers_every_small_model_read():
  reads = _small_reads()
  assert {'lat_delay', 'PLANPLUS_CONTROL', 'run'} <= reads, reads
  joining = pytest.importorskip('jetlink.openpilot.joining')
  # read with a default (joining.SMALL_READS)
  covered = _model_state_attrs() | set(getattr(joining, 'SMALL_READS', ()))
  # PLANPLUS_CONTROL is the joining model's property, read only when modeld reads it
  # off the model; stock modeld never does
  assert 'PLANPLUS_CONTROL' not in MODELD.read_text()
  missing = reads - covered - {'PLANPLUS_CONTROL'}
  assert not missing, f"jetlink reads {sorted(missing)} off the small model, which ModelState lacks"


def test_model_state_sets_lat_delay_and_modeld_writes_it():
  assert 'lat_delay' in _model_state_attrs()
  assert 'model.lat_delay = lat_delay' in MODELD.read_text()


class StockModel:
  # stock ModelState as jetlink sees it, none of modeld_v2's attributes

  def __init__(self, name, chestnut=False):
    self.name = name
    self.chestnut = chestnut
    self.prev_desire = np.zeros(8, dtype=np.float32)
    self.vision_input_names = ('img', 'big_img')
    self.npy = {'desire': np.zeros(8, dtype=np.float32)}
    self.calls = 0

  def run(self, bufs, transforms, inputs, after_enqueue=None):
    self.calls += 1
    if after_enqueue is not None:
      after_enqueue()
    return {'from': self.name}


class BigModel(StockModel):
  # JetlinkModelState's face: it sets lat_delay and PLANPLUS_CONTROL itself.

  def __init__(self):
    super().__init__('big', chestnut=True)
    self.lat_delay = 0.0
    self.PLANPLUS_CONTROL = 1.0
    self.client = mock.Mock(dead=False)
    self.behind = None

  def close(self):
    pass


class Log:
  def __init__(self):
    self.lines = []

  def _add(self, level, msg, *args, **kwargs):
    self.lines.append((level, str(msg) % args if args else str(msg)))

  def debug(self, *a, **k): self._add('debug', *a)
  def info(self, *a, **k): self._add('info', *a)
  def warning(self, *a, **k): self._add('warning', *a)
  def error(self, *a, **k): self._add('error', *a)
  def exception(self, *a, **k): self._add('exception', *a)
  def event(self, *a, **k): pass


@pytest.fixture
def joining(monkeypatch):
  joining = pytest.importorskip('jetlink.openpilot.joining')
  monkeypatch.setattr(joining, 'SMALL_WARMUP_FRAMES', 0)
  # the join loop reads the USB-C port; never the machine's own
  monkeypatch.setattr(joining.gadget, 'host_attached', lambda: True)
  monkeypatch.setattr(joining.gadget, 'cc_orientation', lambda: 2)
  return joining


def _joining_state(joining, small, big, log):
  def connect(should_stop=None):
    return (mock.MagicMock(name='client'), 'spec')
  return joining.JoiningModelState(small, connect, lambda client, spec: big, progress=mock.Mock(), log=log)


def _swap(state, lat_delay=0.33, timeout=5.0):
  # modeld's frames until the joined link lands: lat_delay written first, as modeld does.
  deadline = time.monotonic() + timeout
  while state._joined is None and state._big is None and time.monotonic() < deadline:
    time.sleep(0.002)
  assert state._joined is not None or state._big is not None, 'never joined'
  state.in_control = False
  state.lat_delay = lat_delay
  return state.run({}, {}, {})


def _close(state):
  state.close()
  state._thread.join(5)


def _tolerates_missing_lat_delay(joining) -> bool:
  return "getattr(self._small, 'lat_delay'" in Path(joining.__file__).read_text()


def test_bare_model_swap_matches_jetlink(joining):
  # without lat_delay an older jetlink never swaps; a newer one tolerates it
  small = StockModel('small')
  log = Log()
  state = _joining_state(joining, small, BigModel(), log)
  try:
    deadline = time.monotonic() + 5
    while state._joined is None and time.monotonic() < deadline:
      time.sleep(0.002)
    state.in_control = False
    if _tolerates_missing_lat_delay(joining):
      assert state.run({}, {}, {}) == {'from': 'big'}
      assert state.chestnut
    else:
      assert state.run({}, {}, {}) == {'from': 'small'}
      assert not state.chestnut
      assert any('could not bring up the large model' in text for _, text in log.lines), log.lines
  finally:
    _close(state)


def test_attach_swaps_onto_the_large_model(joining, monkeypatch, params_root):
  small = StockModel('small')
  big = BigModel()
  log = Log()
  def _hand(model):
    return bool(getattr(model, 'chestnut', False) and getattr(model, 'handovers', 0))
  fake = SimpleNamespace(attach=lambda m, s, w, h: _joining_state(joining, s, big, log),
                         handed_over=_hand, state=lambda m: getattr(m, 'big_model_state', 'none'))
  monkeypatch.setattr(ja, '_hooks', fake)
  monkeypatch.setattr(ja, 'hooks', lambda: fake)
  params = __import__('pathlib').Path(__import__('os').environ['PARAMS_ROOT']) / 'd'
  params.mkdir(parents=True, exist_ok=True)
  (params / 'JetlinkLink').write_bytes(b'2')

  state = ja.attach(small, small, 1344, 760)
  assert isinstance(state, joining.JoiningModelState)
  try:
    # nothing is filled in on ModelState: jetlink reads with defaults
    assert not hasattr(small, 'numpy_inputs') and not hasattr(small, 'PLANPLUS_CONTROL')
    assert state.run({}, {}, {}) == {'from': 'small'}  # engaged: the small model drives

    assert _swap(state, lat_delay=0.33) == {'from': 'big'}
    assert state.chestnut and ja.handed_over(state)
    assert big.lat_delay == pytest.approx(0.33)
    assert not [line for line in log.lines if line[0] in ('error', 'exception')], log.lines

    # what modeld and its UI read after the swap
    assert state.vision_input_names == ('img', 'big_img')
    assert state.lat_delay == pytest.approx(0.33)
    # (PLANPLUS_CONTROL and desire_key: modeld_v2's, never read by stock modeld)
    assert ja.state(state) == 'running'
    state.lat_delay = 0.4
    assert small.lat_delay == big.lat_delay == pytest.approx(0.4)
  finally:
    _close(state)
