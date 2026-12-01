#!/usr/bin/env python3
"""TeslaPilot: installable branches carry no Git LFS objects.

  --check  (default) exit 1 if any tracked file is a Git LFS pointer, other than
           the chestnut big model and the AGNOS updater, which must stay
           filter=lfs and fetched. Checked-out submodules are scanned too.
  --fix    replace every disallowed pointer with its real file (git lfs pull from
           the .lfsconfig store) and stage it as a normal blob. Run after each
           comma merge, then commit.
"""
import argparse
import configparser
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POINTER = b'version https://git-lfs.github.com/spec/v1'
# pointers kept like comma: updated's `tools/lfs.sh pull` and launch replace them
FETCHED = {
  'openpilot/common/hardware/comma/updater',
  'openpilot/selfdrive/modeld/models/big_driving_tinygrad.pkl',
}
# jetlink's own test fixture for its pointer detection; jetlink has no .gitattributes, so nothing smudges it
SUBMODULE_ALLOWED = {
  'jetlink_repo/tests/fixtures/pointer_f877d7a0.txt',
}
SUBMODULES = ('opendbc_repo', 'panda', 'msgq_repo', 'rednose_repo', 'teleoprtc_repo', 'tinygrad_repo', 'jetlink_repo')


def is_pointer(path: Path) -> bool:
  try:
    with open(path, 'rb') as f:
      return f.read(len(POINTER)) == POINTER
  except OSError:
    return False


def pointers(repo: Path) -> list[str]:
  """Tracked files whose committed (index) blob is a pointer. Reads the blobs, not the
  working tree, so a checkout that smudged them still counts."""
  out = subprocess.run(['git', 'ls-files', '-s', '-z'], cwd=repo, capture_output=True, check=True).stdout.decode()
  recs = [(meta.split(), path) for meta, path in (rec.split('\t', 1) for rec in filter(None, out.split('\0')))]
  entries = [(sha, path) for (mode, sha, _), path in recs if mode in ('100644', '100755')]
  if not entries:
    return []
  checks = subprocess.run(['git', 'cat-file', '--batch-check=%(objectname) %(objectsize)'], cwd=repo, check=True,
                          input='\n'.join(sha for sha, _ in entries).encode(), capture_output=True).stdout.decode().splitlines()
  small = [(sha, path) for (sha, path), line in zip(entries, checks, strict=True) if int(line.split()[1]) < 1024]
  return [path for (_, path), blob in zip(small, read_blobs(repo, [sha for sha, _ in small]), strict=True) if blob.startswith(POINTER)]


def read_blobs(repo: Path, shas: list[str]) -> list[bytes]:
  if not shas:
    return []
  out = subprocess.run(['git', 'cat-file', '--batch'], cwd=repo, check=True,
                       input=('\n'.join(shas) + '\n').encode(), capture_output=True).stdout
  blobs, pos = [], 0
  for _ in shas:
    nl = out.index(b'\n', pos)
    head = out[pos:nl].split()
    if len(head) != 3:
      raise RuntimeError(f'git cat-file: {out[pos:nl].decode(errors="replace")}')
    size = int(head[2])
    blobs.append(out[nl + 1:nl + 1 + size])
    pos = nl + 2 + size
  return blobs


def fetchexcluded(repo: Path = ROOT) -> set[str]:
  cp = configparser.ConfigParser()
  try:
    cp.read(repo / '.lfsconfig')
    raw = cp.get('lfs', 'fetchexclude', fallback='')
  except configparser.Error:
    raw = ''
  return {x.strip() for x in raw.split(',') if x.strip()}


def lfs_tracked(repo: Path, path: str) -> bool:
  out = subprocess.run(['git', 'check-attr', 'filter', '--', path], cwd=repo, capture_output=True, check=True).stdout.decode()
  return out.strip().endswith(': lfs')


def problems(repo: Path = ROOT, found: list[str] | None = None) -> list[str]:
  found, excluded = pointers(repo) if found is None else found, fetchexcluded(repo)
  errs = [f'{p}: Git LFS pointer in an installable branch' for p in found if p not in FETCHED]
  errs += [f'{p}: pointer must be filter=lfs and not fetchexcluded (updated would leave it a pointer)'
           for p in sorted(FETCHED & set(found)) if p in excluded or not lfs_tracked(repo, p)]
  for sm in SUBMODULES:
    d = repo / sm
    if (d / '.git').exists():
      errs += [f'{sm}/{p}: Git LFS pointer in submodule' for p in pointers(d) if f'{sm}/{p}' not in SUBMODULE_ALLOWED]
  return errs


def fix(repo: Path = ROOT) -> int:
  bad = [p for p in pointers(repo) if p not in FETCHED]
  if not bad:
    return 0
  subprocess.run(['git', 'lfs', 'pull', '--include', ','.join(bad), '--exclude', ''], cwd=repo, check=True)
  still = [p for p in bad if is_pointer(repo / p)]
  if still:
    print('still pointers after pull (add an exemption line in .gitattributes?):', *still, sep='\n  ')
    return 1
  subprocess.run(['git', 'add', '--renormalize', '--', *bad], cwd=repo, check=True)
  print(f'replaced {len(bad)} pointer(s) with normal blobs; check .gitattributes exemptions, then commit')
  return 0


def main() -> int:
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument('--fix', action='store_true')
  ap.add_argument('--check', action='store_true')
  args = ap.parse_args()
  if args.fix:
    return fix()
  found = pointers(ROOT)
  errs = problems(ROOT, found)
  for e in errs:
    print(e)
  print('LFS check:', 'FAIL' if errs else 'OK', f'({len(found)} pointer(s) tracked, allowed: {sorted(FETCHED)})')
  return 1 if errs else 0


if __name__ == '__main__':
  sys.exit(main())
