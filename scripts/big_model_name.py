#!/usr/bin/env python3
# Writes the bundled big model's name and pointer oid for the default label. Run after an upstream sync.
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIG_MODEL = 'openpilot/selfdrive/modeld/models/big_driving_tinygrad.safetensors'
NAME_FILE = ROOT / 'openpilot/selfdrive/modeld/models/big_model_name'
SKIP = re.compile(r'bump|recompile|revert|^[0-9a-f-]{36}', re.I)


def model_name(subjects: list[str]) -> str | None:
  for subject in subjects:
    if SKIP.search(subject):
      continue
    name = re.sub(r'\s*\(#\d+\)$', '', subject).strip()
    name = re.sub(r'\s+model$', '', name, flags=re.I)
    return name or None
  return None


def main() -> None:
  paths = [BIG_MODEL, BIG_MODEL.replace('.safetensors', '.pkl')]
  subjects = subprocess.run(['git', 'log', '--format=%s', '--', *paths], cwd=ROOT, check=True, capture_output=True, text=True).stdout.splitlines()
  pointer = subprocess.run(['git', 'show', f'HEAD:{BIG_MODEL}'], cwd=ROOT, check=True, capture_output=True).stdout
  oid = re.search(rb'oid sha256:([0-9a-f]{64})', pointer)
  name = model_name(subjects)
  if name is None or oid is None:
    NAME_FILE.unlink(missing_ok=True)
    print('no model name found, the label falls back')
    return
  NAME_FILE.write_text(f'{name}\n{oid[1].decode()}\n')
  print(f'{name} {oid[1].decode()}')


if __name__ == '__main__':
  main()
