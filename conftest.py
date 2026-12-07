import sys
from pathlib import Path

# jetlink from this checkout's jetlink_repo, as launch_chffrplus.sh links it on device
JETLINK_REPO = str(Path(__file__).resolve().parent / 'jetlink_repo')
if JETLINK_REPO in sys.path:
  sys.path.remove(JETLINK_REPO)
sys.path.insert(0, JETLINK_REPO)
