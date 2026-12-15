# the chestnut default big model
import re
import subprocess
from functools import cache
from pathlib import Path

from openpilot.common.basedir import BASEDIR
from openpilot.common.lfs_pointer import BIG_MODEL

# jetlink's default label without a chestnut
DEFAULT_BIG_MODEL = "Light Speed 2"
DEFAULT_BIG_MODEL_REF = "b92fc4828664f8767bce5e92f1630ed319cbe509"
DEFAULT_BIG_MODEL_SHA256 = "680a8d629785f2b1d1a2b0e40d0dfbcd0f7291c21e20c51259f1d768a22ec217"

BUNDLED_NAME_FILE = Path(BASEDIR) / 'openpilot/selfdrive/modeld/models/big_model_name'
FALLBACK_BIG_MODEL = "comma big model"


def _bundled_oid() -> str | None:
  # the committed pointer, even when the file on disk is pulled
  try:
    blob = subprocess.run(['git', 'show', f'HEAD:{BIG_MODEL}'], cwd=BASEDIR, capture_output=True, timeout=5).stdout
  except (OSError, subprocess.TimeoutExpired):
    return None
  m = re.search(rb'oid sha256:([0-9a-f]{64})', blob)
  return m[1].decode() if m else None


@cache
def bundled_big_model_name() -> str:
  # written by scripts/big_model_name.py; honest fallback if missing or for another model
  try:
    name, oid = BUNDLED_NAME_FILE.read_text().split('\n')[:2]
  except (OSError, ValueError):
    return FALLBACK_BIG_MODEL
  return name if name and oid == _bundled_oid() else FALLBACK_BIG_MODEL
