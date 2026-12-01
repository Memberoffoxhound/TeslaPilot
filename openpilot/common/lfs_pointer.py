# Git LFS pointer test, stdlib only: scripts/teslapilot_lfs.py imports it too
POINTER = b'version https://git-lfs.github.com/spec/v1'
# the chestnut big model stays an LFS pointer on installable branches
BIG_MODEL = 'openpilot/selfdrive/modeld/models/big_driving_tinygrad.pkl'


def is_lfs_pointer(path) -> bool:
  try:
    with open(path, 'rb') as f:
      return f.read(len(POINTER)) == POINTER
  except OSError:
    return False
