import importlib.util
import subprocess
from pathlib import Path

from openpilot.common.basedir import BASEDIR
from openpilot.common.lfs_pointer import POINTER


def _lfs():
  spec = importlib.util.spec_from_file_location('teslapilot_lfs', Path(BASEDIR) / 'scripts/teslapilot_lfs.py')
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


def test_no_lfs_pointer_in_the_tree():
  assert _lfs().problems(Path(BASEDIR)) == []


def test_the_check_catches_a_pointer(tmp_path):
  lfs = _lfs()
  subprocess.run(['git', 'init', '-q'], cwd=tmp_path, check=True)
  (tmp_path / 'wheel.png').write_bytes(POINTER)
  (tmp_path / 'real.png').write_bytes(b'\x89PNG real')
  subprocess.run(['git', 'add', '.'], cwd=tmp_path, check=True)
  errs = lfs.problems(tmp_path)
  assert any(e.startswith('wheel.png:') for e in errs)
  assert not any(e.startswith('real.png:') for e in errs)


def test_the_check_needs_the_updater_fetched(tmp_path):
  lfs = _lfs()
  subprocess.run(['git', 'init', '-q'], cwd=tmp_path, check=True)
  upd = tmp_path / 'openpilot/common/hardware/comma/updater'
  upd.parent.mkdir(parents=True)
  upd.write_bytes(POINTER)
  attrs = tmp_path / '.gitattributes'
  attrs.write_text('openpilot/common/hardware/comma/updater -filter\n')
  subprocess.run(['git', 'add', '.'], cwd=tmp_path, check=True)
  assert 'openpilot/common/hardware/comma/updater: pointer must be filter=lfs' in lfs.problems(tmp_path)
  attrs.write_text('openpilot/common/hardware/comma/updater filter=lfs\n')
  assert not any(e.startswith('openpilot/common/hardware/comma/updater') for e in lfs.problems(tmp_path))


def test_the_check_needs_fetched_files_as_pointers(tmp_path):
  lfs = _lfs()
  subprocess.run(['git', 'init', '-q'], cwd=tmp_path, check=True)
  big = tmp_path / lfs.BIG_MODEL
  big.parent.mkdir(parents=True)
  big.write_bytes(b'real model')
  subprocess.run(['git', 'add', '.'], cwd=tmp_path, check=True)
  assert f'{lfs.BIG_MODEL}: must be an LFS pointer' in lfs.problems(tmp_path)


def test_fix_pulls_through_the_bucket_client(tmp_path, monkeypatch):
  lfs = _lfs()
  calls = []
  monkeypatch.setattr(lfs, 'pointers', lambda repo: ['wheel.png'])
  monkeypatch.setattr(lfs, 'is_lfs_pointer', lambda p: False)
  monkeypatch.setattr(lfs.subprocess, 'run', lambda cmd, **kw: calls.append(cmd))
  assert lfs.fix(tmp_path) == 0
  assert calls[0] == [str(tmp_path / 'tools/lfs.sh'), 'pull', '--exclude', lfs.BIG_MODEL]
  assert calls[1] == ['git', 'add', '--renormalize', '--', 'wheel.png']
