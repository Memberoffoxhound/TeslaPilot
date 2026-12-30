POINTER = b'version https://git-lfs.github.com/spec/v1'
BIG_MODEL = 'openpilot/selfdrive/modeld/models/big_driving_tinygrad.safetensors'


def is_lfs_pointer(path) -> bool:
  try:
    with open(path, 'rb') as f:
      return f.read(len(POINTER)) == POINTER
  except OSError:
    return False
