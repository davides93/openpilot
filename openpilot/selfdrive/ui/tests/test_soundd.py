import threading
import numpy as np

from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.cereal import log, messaging
from openpilot.cereal.messaging import SubMaster, PubMaster
from openpilot.selfdrive.ui.soundd import (
  ALERT_MAX_TIME,
  ALERT_RAMP_TIME,
  CRITICAL_MAX,
  DM_CRITICAL_MAX,
  MAX_VOLUME,
  MIN_VOLUME,
  QUIET_MODE_VOLUME_MULTIPLIER,
  SELFDRIVE_STATE_TIMEOUT,
  Soundd,
  check_selfdrive_timeout_alert,
  critical_max_sounds,
  quiet_mode_sounds,
  sound_list,
)

AudibleAlert = log.SelfdriveState.AudibleAlert


def _make_test_soundd(mocker) -> Soundd:
  def fake_load_sounds(self):
    self.loaded_sounds = {sound: np.ones(1024, dtype=np.float32) for sound in sound_list}

  mocker.patch.object(Soundd, "load_sounds", fake_load_sounds)
  return Soundd()


class TestSoundd(OpenpilotTestCase):
  def test_check_selfdrive_timeout_alert(self, mocker):
    sm = SubMaster(['selfdriveState'])
    pm = PubMaster(['selfdriveState'])

    cs = messaging.new_message('selfdriveState')
    cs.selfdriveState.enabled = True
    threading.Timer(0.01, pm.send, args=("selfdriveState", cs)).start()
    sm.update(100)
    assert sm.updated['selfdriveState']

    sm.recv_time['selfdriveState'] = 0
    clock = mocker.patch("openpilot.selfdrive.ui.soundd.time.monotonic", return_value=SELFDRIVE_STATE_TIMEOUT)
    assert not check_selfdrive_timeout_alert(sm)

    clock.return_value = SELFDRIVE_STATE_TIMEOUT + 0.1
    assert check_selfdrive_timeout_alert(sm)

    clock.return_value = SELFDRIVE_STATE_TIMEOUT + 10
    assert not check_selfdrive_timeout_alert(sm)

  def test_quiet_mode_attenuates_routine_chimes_with_min_floor(self, mocker):
    params = Params()
    params.put_bool("QuietMode", True, block=True)

    soundd = _make_test_soundd(mocker)
    expected_routine = {
      AudibleAlert.engage,
      AudibleAlert.disengage,
      AudibleAlert.refuse,
      AudibleAlert.preAlert,
      AudibleAlert.leadDeparture,
      AudibleAlert.prompt,
      AudibleAlert.promptRepeat,
    }
    assert quiet_mode_sounds == expected_routine

    for alert in expected_routine:
      soundd.current_alert = AudibleAlert.none
      soundd.current_volume = 0.8
      soundd.update_alert(alert)
      samples = soundd.get_sound_data(256)
      expected_vol = 0.8 * QUIET_MODE_VOLUME_MULTIPLIER
      assert np.allclose(samples, expected_vol), f"alert {alert} expected {expected_vol}, got {samples[0]}"

      # Floor at MIN_VOLUME when attenuated gain would drop below MIN_VOLUME
      soundd.current_alert = AudibleAlert.none
      soundd.current_volume = 0.15
      soundd.update_alert(alert)
      low_samples = soundd.get_sound_data(256)
      assert np.allclose(low_samples, MIN_VOLUME), f"alert {alert} dropped below MIN_VOLUME: {low_samples[0]}"

  def test_quiet_mode_preserves_critical_distracted_and_unlisted_alerts(self, mocker):
    params = Params()
    params.put_bool("QuietMode", True, block=True)

    soundd = _make_test_soundd(mocker)
    unattenuated = [
      AudibleAlert.promptDistracted,
      AudibleAlert.warningSoft,
      AudibleAlert.warningImmediateSystem,
      AudibleAlert.warningImmediateUser,
    ]
    for alert in unattenuated:
      assert alert not in quiet_mode_sounds
      soundd.current_alert = AudibleAlert.none
      soundd.current_volume = 0.8
      soundd.update_alert(alert)
      samples = soundd.get_sound_data(256)
      assert np.allclose(samples, 0.8), f"critical/distracted alert {alert} was attenuated: {samples[0]}"

    # Unlisted future alert types must also bypass quiet-mode attenuation
    soundd.current_volume = 0.75
    assert soundd.get_alert_volume(999) == 0.75

  def test_quiet_mode_preserves_critical_escalation_after_routine_chime(self, mocker):
    params = Params()
    params.put_bool("QuietMode", True, block=True)
    clock = mocker.patch("openpilot.selfdrive.ui.soundd.time.monotonic", return_value=100.0)

    soundd = _make_test_soundd(mocker)
    soundd.current_volume = 0.6

    # Play attenuated routine chime first
    soundd.update_alert(AudibleAlert.engage)
    assert np.allclose(soundd.get_sound_data(256), 0.6 * QUIET_MODE_VOLUME_MULTIPLIER)

    # Critical alert interrupts routine chime and ramps from full unattenuated ambient volume
    soundd.update_alert(AudibleAlert.warningImmediateSystem)
    assert soundd.ramp_start_volume == 0.6
    assert soundd.ramp_start_time == 100.0
    assert np.allclose(soundd.get_sound_data(256), 0.6)

    # Mid-ramp at ALERT_RAMP_TIME / 2
    clock.return_value = 100.0 + ALERT_RAMP_TIME / 2
    elapsed = clock.return_value - soundd.ramp_start_time
    ramp_vol = float(np.interp(elapsed, [0, ALERT_RAMP_TIME], [soundd.ramp_start_volume, MAX_VOLUME]))
    soundd.current_volume = max(soundd.current_volume, ramp_vol)
    assert np.allclose(soundd.get_sound_data(256), 0.8)

    # Max sound switch after ALERT_MAX_TIME
    assert critical_max_sounds[AudibleAlert.warningImmediateSystem] == CRITICAL_MAX
    assert critical_max_sounds[AudibleAlert.warningImmediateUser] == DM_CRITICAL_MAX
    assert ALERT_MAX_TIME == 8

  def test_quiet_mode_applies_at_runtime_without_restart(self, mocker):
    params = Params()
    params.put_bool("QuietMode", False, block=True)

    soundd = _make_test_soundd(mocker)
    soundd.current_volume = 0.8

    soundd.update_alert(AudibleAlert.engage)
    assert np.allclose(soundd.get_sound_data(256), 0.8)

    params.put_bool("QuietMode", True, block=True)
    soundd.update_alert(AudibleAlert.disengage)
    assert np.allclose(soundd.get_sound_data(256), 0.8 * QUIET_MODE_VOLUME_MULTIPLIER)

    params.put_bool("QuietMode", False, block=True)
    soundd.update_alert(AudibleAlert.engage)
    assert np.allclose(soundd.get_sound_data(256), 0.8)

  def test_lead_departure_plays_once_and_respects_quiet_mode(self, mocker):
    assert AudibleAlert.leadDeparture in sound_list
    assert sound_list[AudibleAlert.leadDeparture][1] == 1
    assert AudibleAlert.leadDeparture in quiet_mode_sounds

    params = Params()
    params.put_bool("QuietMode", False, block=True)

    soundd = _make_test_soundd(mocker)
    soundd.current_volume = 0.8
    soundd.update_alert(AudibleAlert.leadDeparture)

    # Plays full 1024-sample clip once, then outputs silence
    first_chunk = soundd.get_sound_data(1024)
    assert np.allclose(first_chunk, 0.8)
    trailing_chunk = soundd.get_sound_data(256)
    assert np.allclose(trailing_chunk, 0.0)

    # With QuietMode enabled, chime is attenuated by QUIET_MODE_VOLUME_MULTIPLIER
    params.put_bool("QuietMode", True, block=True)
    soundd.current_alert = AudibleAlert.none
    soundd.update_alert(AudibleAlert.leadDeparture)
    quiet_chunk = soundd.get_sound_data(1024)
    assert np.allclose(quiet_chunk, 0.8 * QUIET_MODE_VOLUME_MULTIPLIER)
    assert np.allclose(soundd.get_sound_data(256), 0.0)

  # TODO: add test with micd for checking that soundd actually outputs sounds
