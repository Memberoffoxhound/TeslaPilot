from openpilot.cereal import messaging
from openpilot.cereal.messaging import SubMaster
from openpilot.selfdrive.ui.soundd import SELFDRIVE_STATE_TIMEOUT, check_selfdrive_timeout_alert


def test_timeout_alert_while_mads_steers(mocker):
  # selfdrived dying while MADS steers alone sounds the alert like engaged
  sm = SubMaster(['selfdriveState', 'selfdriveStateSP'])
  sp = messaging.new_message('selfdriveStateSP')
  sp.selfdriveStateSP.mads.enabled = True
  sm.data['selfdriveStateSP'] = sp.selfdriveStateSP
  sm.recv_time['selfdriveState'] = 0
  clock = mocker.patch("openpilot.selfdrive.ui.soundd.time.monotonic", return_value=SELFDRIVE_STATE_TIMEOUT + 0.1)
  assert check_selfdrive_timeout_alert(sm)
  sp.selfdriveStateSP.mads.enabled = False
  sm.data['selfdriveStateSP'] = sp.selfdriveStateSP
  assert not check_selfdrive_timeout_alert(sm)
  clock.return_value = SELFDRIVE_STATE_TIMEOUT
  assert not check_selfdrive_timeout_alert(sm)
