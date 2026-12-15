# the small model reset zeroes both buffers of each swapped recurrent state
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.selfdrive import jetlink_adapter as ja


def _ones():
  from tinygrad import Tensor
  return Tensor(np.ones((1, 4), dtype=np.float32)).realize()


def _small():
  return SimpleNamespace(state_pairs={'features': 'next_features'}, input_queues={'features': _ones()},
                         outputs={'next_features': _ones(), 'outputs': _ones()},
                         packed_input=np.ones(8, dtype=np.uint8), prev_desire=np.ones(8, dtype=np.float32))


def _swap(small):
  small.input_queues['features'], small.outputs['next_features'] = small.outputs['next_features'], small.input_queues['features']


def _fill(small):
  for t in (small.input_queues['features'], small.outputs['next_features']):
    t.assign(np.ones((1, 4), dtype=np.float32)).realize()


def test_reset_zeroes_both_buffers():
  pytest.importorskip('jetlink.openpilot.warp')
  small = _small()
  reset = ja.adapter().small_reset(small)
  for _ in range(2):
    reset()
    assert not small.input_queues['features'].numpy().any()
    assert not small.outputs['next_features'].numpy().any()
    assert not small.packed_input.any() and not small.prev_desire.any()
    _swap(small)
    _fill(small)
  assert small.outputs['outputs'].numpy().all(), "model outputs are left alone"


def test_model_state_keeps_the_swapped_fields():
  # a comma rename of any field the reset uses should fail here
  src = (Path(__file__).resolve().parents[2] / 'modeld' / 'modeld.py').read_text()
  src = src[src.index('class ModelState'):]
  for field in ('state_pairs', 'input_queues', 'outputs', 'packed_input', 'prev_desire'):
    assert f'self.{field}' in src, field
  assert 'self.input_queues[name], self.outputs[next_name] = self.outputs[next_name], self.input_queues[name]' in src
