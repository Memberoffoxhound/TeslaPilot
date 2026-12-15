import textwrap

import pytest


class FakeParams:
  def __init__(self, *_, keys=None, defaults=None, **values):
    self.store = dict(values)
    self._keys = set(keys) if keys is not None else None
    self.defaults = dict(defaults or {})

  def check_key(self, key):
    if self._keys is not None and key not in self._keys:
      raise KeyError(key)
    return key

  def get(self, key, block=False, return_default=False):
    self.check_key(key)
    if key in self.store:
      return self.store[key]
    return self.defaults.get(key) if return_default else None

  def get_bool(self, key, block=False):
    return bool(self.get(key, return_default=True))

  def put(self, key, value, block=False):
    self.check_key(key)
    self.store[key] = value

  put_bool = put

  def remove(self, key):
    self.store.pop(key, None)


def setup_params_root(tmp_path, monkeypatch):
  monkeypatch.setenv("PARAMS_ROOT", str(tmp_path))
  monkeypatch.delenv("OPENPILOT_PREFIX", raising=False)
  return tmp_path / "d"


@pytest.fixture
def params_root(tmp_path, monkeypatch):
  return setup_params_root(tmp_path, monkeypatch)


# stand-in Params for UI probe subprocesses that draw without libparams_c.so
PARAMS_PROBE_STUB = textwrap.dedent("""\
  m = types.ModuleType("openpilot.common.params")
  class Params:
    def __init__(self, *a, **k): pass
    def get_bool(self, *a, **k): return False
    def get(self, *a, **k): return None
    def __getattr__(self, n): return lambda *a, **k: None
  m.Params = Params
  sys.modules["openpilot.common.params"] = m
""")
