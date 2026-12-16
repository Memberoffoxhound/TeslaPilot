import importlib.util
from pathlib import Path
from unittest import mock

from openpilot.common.basedir import BASEDIR
from openpilot.sunnypilot.models import model_name

OID = 'a' * 64


def _script():
  spec = importlib.util.spec_from_file_location('big_model_name', Path(BASEDIR) / 'scripts/big_model_name.py')
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


def _name(tmp_path, text, oid=OID):
  f = tmp_path / 'big_model_name'
  if text is not None:
    f.write_text(text)
  model_name.bundled_big_model_name.cache_clear()
  with mock.patch.object(model_name, 'BUNDLED_NAME_FILE', f), mock.patch.object(model_name, '_bundled_oid', return_value=oid):
    name = model_name.bundled_big_model_name()
  model_name.bundled_big_model_name.cache_clear()
  return name


def test_label_reads_the_name_file(tmp_path):
  assert _name(tmp_path, f'Springbock\n{OID}\n') == 'Springbock'


def test_label_falls_back(tmp_path):
  assert _name(tmp_path, None) == 'comma big model'
  assert _name(tmp_path, f'Springbock\n{OID}\n', oid='b' * 64) == 'comma big model'
  assert _name(tmp_path, 'Springbock\n') == 'comma big model'
  assert _name(tmp_path, f'\n{OID}\n') == 'comma big model'


def test_script_names_the_newest_model():
  m = _script()
  assert m.model_name(['bump tinygrad (#39484)', 'Springbock model (#39609)', 'Fairy Tale Model (#39415)']) == 'Springbock'
  assert m.model_name(['bump tinygrad and recompile Chestnut models (#39176)', 'Fairy Tale Model (#39415)']) == 'Fairy Tale'
  assert m.model_name(['Revert "Mountain Dew Model" (#39046)', 'Light-speed 2 (#39236)']) == 'Light-speed 2'
  assert m.model_name(['bump tinygrad (#1)']) is None


def test_committed_name_matches_the_bundled_model():
  assert model_name.bundled_big_model_name() == 'Springbock'


def test_default_label_by_hardware():
  from types import SimpleNamespace
  from openpilot.selfdrive import jetlink_adapter
  assert jetlink_adapter.default_big_model(True, None) == 'Springbock'
  assert jetlink_adapter.default_big_model(False, SimpleNamespace(default_model='Jetlink Pick')) == 'Jetlink Pick'
  assert jetlink_adapter.default_big_model(False, None) == 'Light Speed 2'


def test_label_counts_a_chestnut_seen_before():
  from types import SimpleNamespace
  from openpilot.selfdrive.ui import model_info
  params = SimpleNamespace(seen=True)
  params.get_bool = lambda key: key == 'ChestnutSeen' and params.seen
  ui = SimpleNamespace(chestnut_present=False, jetlink=None, params=params)
  with mock.patch.object(model_info, 'ui_state', ui):
    assert model_info.default_model_name() == 'Springbock (default)'
    params.seen = False
    assert model_info.default_model_name() == 'Light Speed 2 (default)'
