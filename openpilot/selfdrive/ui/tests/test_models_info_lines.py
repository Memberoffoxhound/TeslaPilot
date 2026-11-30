# The models panel's active and big model lines, from models._model_info() against a stub ui_state
from types import SimpleNamespace

import pytest

from openpilot.selfdrive.ui import accelerator_link, model_info
from openpilot.selfdrive.ui.mici.layouts.settings import models
from openpilot.selfdrive.ui.ui_state import ChestnutState


@pytest.fixture
def ui(monkeypatch):
  jetlink = SimpleNamespace(active_model='Tomb Raider', progress=None, standin=None)
  ui = SimpleNamespace(chestnut_present=False, chestnut_state=ChestnutState.WAITING, chestnut_compiled=False,
                       chestnut_active=None, chestnut_loading=False, is_offroad=lambda: True, jetlink=jetlink)
  for module in (accelerator_link, model_info, models):
    monkeypatch.setattr(module, 'ui_state', ui)
  monkeypatch.setattr(models, 'big_model_name', lambda: 'Cinque Terre')
  return ui


def test_active(ui):
  ui.chestnut_state = ChestnutState.ACTIVE
  assert models._model_info() == ('tomb raider', 'big model', 'cinque terre')


def test_waiting_drives_small_model(ui):
  assert models._model_info() == ('built-in', 'big model', 'cinque terre')


def test_loading(ui):
  ui.chestnut_state = ChestnutState.LOADING
  assert models._model_info() == ('built-in', 'big model', 'getting ready')


def test_failed(ui):
  ui.chestnut_state = ChestnutState.FAILED
  assert models._model_info() == ('built-in', 'big model', 'unavailable')


def test_progress(ui):
  ui.chestnut_state = ChestnutState.LOADING
  ui.jetlink.progress = {'stage': 'download', 'frac': 0.42, 'msg': 'downloading'}
  assert models._model_info() == ('built-in', 'big model', 'downloading 42%')


def test_standin(ui):
  ui.jetlink.standin = 'Old Model'
  assert models._model_info() == ('built-in', 'big model', 'old model for now')
  ui.chestnut_present = True
  assert accelerator_link.standin_model() is None
