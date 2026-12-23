from unittest import mock

from opendbc.car.structs import car
from openpilot.cereal import log
import openpilot.cereal.messaging as messaging
from openpilot.cereal.visionipc import VisionStreamType
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.modeld import modeld

LaneChangeState = log.LaneChangeState


class _EndOfDrive(Exception):
  pass


def _run_modeld(frames: int, dm_valid_at, blinker_from: int = 0) -> list:
  """
  Run modeld's own main loop with fake cameras and model, returning the published lane change state per frame.
  dm_valid_at(frame) is None when driverMonitoringState doesn't arrive, else the validity of the message.
  """
  published = []
  frame = 0

  class Camera:
    width, height, buffer_len = 1928, 1208, 0
    frame_id = timestamp_sof = timestamp_eof = 0

    def __init__(self, *args):
      pass

    @staticmethod
    def available_streams(*args, **kwargs):
      return {VisionStreamType.VISION_STREAM_NARROW_ROAD}

    def connect(self, *args):
      return True

    def recv(self):
      nonlocal frame
      if self.frame_id == frames:
        raise _EndOfDrive
      self.frame_id += 1
      self.timestamp_sof = self.timestamp_eof = self.frame_id * 50_000_000
      frame = self.frame_id - 1
      return object()

  class Messages(messaging.SubMaster):
    def update(self, timeout=0):
      cs = messaging.new_message('carState', valid=True)
      cs.carState.vEgo = 40 * CV.MPH_TO_MS
      cs.carState.leftBlinker = frame >= blinker_from
      cc = messaging.new_message('carControl', valid=True)
      cc.carControl.latActive = True
      msgs = [cs, cc]
      if (valid := dm_valid_at(frame)) is not None:
        dm = messaging.new_message('driverMonitoringState', valid=valid)
        dm.driverMonitoringState.activePolicy = log.DriverMonitoringState.MonitoringPolicy.vision
        msgs.append(dm)
      self.update_msgs(1000. + frame * 0.05, [m.as_reader() for m in msgs])

  class Model:
    chestnut = False
    vision_input_names = ['img', 'big_img']

    def __init__(self, *args):
      pass

    def run(self, *args):
      return {}

  class Publisher:
    def __init__(self, *args):
      pass

    def send(self, service, msg):
      if service == 'modelV2':
        published.append(msg.modelV2.meta.laneChangeState.raw)

  def fill_model_msg(msg, *args):
    msg.modelV2.meta.desireState = [0.] * 8

  # mock.DEFAULT swaps in a mock for the parts these tests don't look at
  with mock.patch.multiple(modeld, VisionIpcClient=Camera, ModelState=Model, SubMaster=Messages, PubMaster=Publisher,
                           fill_model_msg=fill_model_msg, chestnut_compiled=lambda: False,
                           get_action_from_model=lambda *args: log.ModelDataV2.Action(), fill_driving_model_data=mock.DEFAULT,
                           fill_pose_msg=mock.DEFAULT, config_realtime_process=mock.DEFAULT, gc=mock.DEFAULT, threading=mock.DEFAULT):
    try:
      modeld.main()
    except _EndOfDrive:
      pass
  return published


class TestAutoLaneChangeNeedsDriverMonitoring(OpenpilotTestCase):
  def setup_method(self):
    CP = car.CarParams.new_message()
    CP.deprecated.enableBsm = True
    Params().put("CarParams", CP.to_bytes(), block=True)
    Params().put_bool("AutoLaneChangeEnabled", True, block=True)

  def test_live_and_valid_monitoring_authorizes(self):
    states = _run_modeld(60, lambda frame: True)
    assert LaneChangeState.laneChangeStarting in states

  def test_missing_stale_or_invalid_monitoring_does_not_authorize(self):
    cases = {
      "never received": (lambda frame: None, 0),
      "stopped arriving": (lambda frame: True if frame < 5 else None, 30),
      "invalid": (lambda frame: False, 0),
    }
    for name, (dm_valid_at, blinker_from) in cases.items():
      with self.subTest(name=name):
        states = _run_modeld(blinker_from + 60, dm_valid_at, blinker_from)
        assert states[-1] == LaneChangeState.preLaneChange, name
        assert LaneChangeState.laneChangeStarting not in states, name

  def test_full_delay_after_monitoring_returns(self):
    states = _run_modeld(90, lambda frame: True if frame >= 40 else None)
    assert states.index(LaneChangeState.laneChangeStarting) >= 40 + 19
