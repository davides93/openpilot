import os
import struct
import unittest
from unittest import mock

from openpilot.cereal import log
from openpilot.system.sensord.sensors.i2c_sensor import Sensor
from openpilot.system.sensord.sensors.lsm6ds3 import LSM6DS3
from openpilot.system.sensord.sensors.lsm6ds3_accel import LSM6DS3_Accel
from openpilot.system.sensord.sensors.lsm6ds3_gyro import LSM6DS3_Gyro
from openpilot.system.sensord.sensors.lsm6ds3_temp import LSM6DS3_Temp


def pack_xyz(x: int, y: int, z: int) -> list[int]:
  return list(struct.pack("<hhh", x, y, z))


class FakeSMBus:
  def __init__(self, bus: int) -> None:
    self.bus = bus
    self.closed = False
    self.registers: dict[int, list[int]] = {}
    self.read_queues: dict[int, list[list[int]]] = {}
    self.writes: list[tuple[int, int, int]] = []
    self.reads: list[tuple[int, int, int]] = []

  def close(self) -> None:
    self.closed = True

  def read_i2c_block_data(self, addr: int, register: int, length: int) -> list[int]:
    self.reads.append((addr, register, length))
    queue = self.read_queues.get(register)
    if queue:
      data = queue.pop(0)
      return list(data[:length])
    data = self.registers.get(register, [0] * length)
    return list(data[:length])

  def write_byte_data(self, addr: int, register: int, value: int) -> None:
    self.writes.append((addr, register, value))
    self.registers[register] = [value]


class TestLSM6DS3(unittest.TestCase):
  def setUp(self) -> None:
    self._env_patch = mock.patch.dict(os.environ, {}, clear=False)
    self._env_patch.start()
    self.addCleanup(self._env_patch.stop)
    os.environ.pop("LSM_SELF_TEST", None)

  def _make_sensor[T: LSM6DS3](self, cls: type[T], chip_id: int = 0x6A) -> tuple[T, FakeSMBus]:
    fake_bus = FakeSMBus(1)
    fake_bus.registers[LSM6DS3.WHO_AM_I] = [chip_id]
    with mock.patch("openpilot.system.sensord.sensors.i2c_sensor.SMBus", return_value=fake_bus):
      sensor = cls(1)
    return sensor, fake_bus

  def test_inheritance_and_no_duplicated_helpers(self):
    for cls in (LSM6DS3_Accel, LSM6DS3_Gyro, LSM6DS3_Temp):
      assert issubclass(cls, LSM6DS3)
      assert issubclass(cls, Sensor)
      assert "device_address" not in cls.__dict__
      assert "_wait_for_data_ready" not in cls.__dict__
      assert "_read_and_avg_data" not in cls.__dict__
      sensor, _ = self._make_sensor(cls)
      assert sensor.device_address == 0x6A

  def test_chip_id_detection(self):
    cases = [
      (0x69, log.SensorEventData.SensorSource.lsm6ds3),
      (0x6A, log.SensorEventData.SensorSource.lsm6ds3trc),
    ]
    for cls in (LSM6DS3_Accel, LSM6DS3_Gyro, LSM6DS3_Temp):
      for chip_id, expected_source in cases:
        with self.subTest(cls=cls.__name__, chip_id=hex(chip_id)):
          os.environ.pop("LSM_SELF_TEST", None)
          sensor, _ = self._make_sensor(cls, chip_id=chip_id)
          sensor.init()
          assert sensor.source == expected_source

      with self.subTest(cls=cls.__name__, chip_id="invalid"):
        sensor, _ = self._make_sensor(cls, chip_id=0xFF)
        with self.assertRaises(AssertionError):
          sensor.init()

  def test_self_test_env_gating(self):
    for cls, pos, neg in (
      (LSM6DS3_Accel, LSM6DS3_Accel.LSM6DS3_ACCEL_POSITIVE_TEST, LSM6DS3_Accel.LSM6DS3_ACCEL_NEGATIVE_TEST),
      (LSM6DS3_Gyro, LSM6DS3_Gyro.LSM6DS3_GYRO_POSITIVE_TEST, LSM6DS3_Gyro.LSM6DS3_GYRO_NEGATIVE_TEST),
    ):
      for env_val, should_run in ((None, False), ("0", False), ("1", True)):
        with self.subTest(cls=cls.__name__, env_val=env_val):
          if env_val is None:
            os.environ.pop("LSM_SELF_TEST", None)
          else:
            os.environ["LSM_SELF_TEST"] = env_val

          sensor, _ = self._make_sensor(cls, chip_id=0x6A)
          with mock.patch.object(sensor, "self_test") as mock_st:
            sensor.init()
            if should_run:
              assert mock_st.call_args_list == [mock.call(pos), mock.call(neg)]
            else:
              mock_st.assert_not_called()

  def test_accel_self_test_sequence_and_limits(self):
    for chip_id, expected_ctrl1, off_raw, on_raw in (
      # lsm6ds3: ±2g (0.061 mg/LSB). delta=3000 -> 183 mg (within 90..1700)
      (0x69, LSM6DS3_Accel.LSM6DS3_ACCEL_ODR_52HZ, (100, -100, 50), (3100, -3100, 3050)),
      # lsm6ds3trc: ±4g (0.122 mg/LSB). delta=2000 -> 244 mg (within 90..1700)
      (0x6A, LSM6DS3_Accel.LSM6DS3_ACCEL_FS_4G | LSM6DS3_Accel.LSM6DS3_ACCEL_ODR_52HZ, (0, 0, 0), (2000, -2000, 2000)),
    ):
      with self.subTest(chip_id=hex(chip_id)):
        sensor, bus = self._make_sensor(LSM6DS3_Accel, chip_id=chip_id)
        os.environ.pop("LSM_SELF_TEST", None)
        sensor.init()
        bus.writes.clear()

        # First status poll returns not-ready (0), then ready (DRDY_XLDA) for remaining polls
        bus.read_queues[LSM6DS3.STAT_REG] = [[0x00]]
        bus.registers[LSM6DS3.STAT_REG] = [LSM6DS3_Accel.LSM6DS3_ACCEL_DRDY_XLDA]
        bus.read_queues[LSM6DS3_Accel.LSM6DS3_ACCEL_I2C_REG_OUTX_L_XL] = (
          [pack_xyz(*off_raw)] * 5 + [pack_xyz(*on_raw)] * 5
        )

        with mock.patch("openpilot.system.sensord.sensors.lsm6ds3.time.sleep") as mock_sleep:
          sensor.self_test(LSM6DS3_Accel.LSM6DS3_ACCEL_POSITIVE_TEST)

        assert mock_sleep.call_args_list == [mock.call(0.1), mock.call(0.1)]
        assert bus.writes == [
          (0x6A, LSM6DS3.CTRL3_C, LSM6DS3_Accel.LSM6DS3_ACCEL_IF_INC_BDU),
          (0x6A, LSM6DS3_Accel.LSM6DS3_ACCEL_I2C_REG_CTRL1_XL, expected_ctrl1),
          (0x6A, LSM6DS3.CTRL5_C, LSM6DS3_Accel.LSM6DS3_ACCEL_POSITIVE_TEST),
          (0x6A, LSM6DS3_Accel.LSM6DS3_ACCEL_I2C_REG_CTRL1_XL, 0),
          (0x6A, LSM6DS3.CTRL5_C, 0),
        ]

  def test_accel_self_test_raises_sensor_exception(self):
    # lsm6ds3trc (0.122 mg/LSB): delta=100 -> 12.2 mg (< 90), delta=20000 -> 2440 mg (> 1700)
    for label, delta in (("below_min", 100), ("above_max", 20000)):
      with self.subTest(case=label):
        sensor, bus = self._make_sensor(LSM6DS3_Accel, chip_id=0x6A)
        os.environ.pop("LSM_SELF_TEST", None)
        sensor.init()
        bus.registers[LSM6DS3.STAT_REG] = [LSM6DS3_Accel.LSM6DS3_ACCEL_DRDY_XLDA]
        bus.read_queues[LSM6DS3_Accel.LSM6DS3_ACCEL_I2C_REG_OUTX_L_XL] = (
          [pack_xyz(0, 0, 0)] * 5 + [pack_xyz(delta, 2000, 2000)] * 5
        )

        with mock.patch("openpilot.system.sensord.sensors.lsm6ds3.time.sleep"):
          with self.assertRaises(Sensor.SensorException):
            sensor.self_test(LSM6DS3_Accel.LSM6DS3_ACCEL_NEGATIVE_TEST)

  def test_gyro_self_test_sequence_and_limits(self):
    sensor, bus = self._make_sensor(LSM6DS3_Gyro, chip_id=0x6A)
    os.environ.pop("LSM_SELF_TEST", None)
    sensor.init()
    bus.writes.clear()

    # 70 mdps/LSB: delta=4000 -> 280000 mdps (within 150000..700000)
    bus.registers[LSM6DS3.STAT_REG] = [LSM6DS3_Gyro.LSM6DS3_GYRO_DRDY_GDA]
    bus.read_queues[LSM6DS3_Gyro.LSM6DS3_GYRO_I2C_REG_OUTX_L_G] = (
      [pack_xyz(0, 0, 0)] * 5 + [pack_xyz(4000, -4000, 4000)] * 5
    )

    with mock.patch("openpilot.system.sensord.sensors.lsm6ds3.time.sleep") as mock_sleep:
      sensor.self_test(LSM6DS3_Gyro.LSM6DS3_GYRO_POSITIVE_TEST)

    assert mock_sleep.call_args_list == [mock.call(0.15), mock.call(0.05)]
    expected_ctrl2 = LSM6DS3_Gyro.LSM6DS3_GYRO_ODR_208HZ | LSM6DS3_Gyro.LSM6DS3_GYRO_FS_2000dps
    assert bus.writes == [
      (0x6A, LSM6DS3_Gyro.LSM6DS3_GYRO_I2C_REG_CTRL2_G, expected_ctrl2),
      (0x6A, LSM6DS3.CTRL5_C, LSM6DS3_Gyro.LSM6DS3_GYRO_POSITIVE_TEST),
      (0x6A, LSM6DS3_Gyro.LSM6DS3_GYRO_I2C_REG_CTRL2_G, 0),
      (0x6A, LSM6DS3.CTRL5_C, 0),
    ]

  def test_gyro_self_test_raises_sensor_exception(self):
    # 70 mdps/LSB: delta=1000 -> 70000 (< 150000), delta=12000 -> 840000 (> 700000)
    for label, delta in (("below_min", 1000), ("above_max", 12000)):
      with self.subTest(case=label):
        sensor, bus = self._make_sensor(LSM6DS3_Gyro, chip_id=0x6A)
        os.environ.pop("LSM_SELF_TEST", None)
        sensor.init()
        bus.registers[LSM6DS3.STAT_REG] = [LSM6DS3_Gyro.LSM6DS3_GYRO_DRDY_GDA]
        bus.read_queues[LSM6DS3_Gyro.LSM6DS3_GYRO_I2C_REG_OUTX_L_G] = (
          [pack_xyz(0, 0, 0)] * 5 + [pack_xyz(delta, 4000, 4000)] * 5
        )

        with mock.patch("openpilot.system.sensord.sensors.lsm6ds3.time.sleep"):
          with self.assertRaises(Sensor.SensorException):
            sensor.self_test(LSM6DS3_Gyro.LSM6DS3_GYRO_NEGATIVE_TEST)

  def test_shutdown_bit_masking(self):
    accel, accel_bus = self._make_sensor(LSM6DS3_Accel)
    accel_bus.registers[LSM6DS3.INT1_CTRL] = [0b11111111]
    accel_bus.registers[LSM6DS3_Accel.LSM6DS3_ACCEL_I2C_REG_CTRL1_XL] = [0b10100101]
    accel.shutdown()
    assert accel_bus.writes == [
      (0x6A, LSM6DS3.INT1_CTRL, 0b11111110),
      (0x6A, LSM6DS3_Accel.LSM6DS3_ACCEL_I2C_REG_CTRL1_XL, 0b00000101),
    ]

    gyro, gyro_bus = self._make_sensor(LSM6DS3_Gyro)
    gyro_bus.registers[LSM6DS3.INT1_CTRL] = [0b11111111]
    gyro_bus.registers[LSM6DS3_Gyro.LSM6DS3_GYRO_I2C_REG_CTRL2_G] = [0b10101100]
    gyro.shutdown()
    assert gyro_bus.writes == [
      (0x6A, LSM6DS3.INT1_CTRL, 0b11111101),
      (0x6A, LSM6DS3_Gyro.LSM6DS3_GYRO_I2C_REG_CTRL2_G, 0b00001100),
    ]

  def test_reset_and_temp_noops(self):
    for cls in (LSM6DS3_Accel, LSM6DS3_Gyro):
      sensor, bus = self._make_sensor(cls)
      with mock.patch("openpilot.system.sensord.sensors.lsm6ds3.time.sleep") as mock_sleep:
        sensor.reset()
      assert bus.writes == [(0x6A, LSM6DS3.CTRL3_C, 0x1)]
      mock_sleep.assert_called_once_with(0.1)

    temp, temp_bus = self._make_sensor(LSM6DS3_Temp)
    with mock.patch("openpilot.system.sensord.sensors.lsm6ds3.time.sleep") as mock_sleep:
      temp.reset()
      temp.shutdown()
    assert temp_bus.writes == []
    assert temp_bus.reads == []
    mock_sleep.assert_not_called()

  def test_get_event_data_not_ready_and_temp_scaling(self):
    accel, accel_bus = self._make_sensor(LSM6DS3_Accel, chip_id=0x6A)
    os.environ.pop("LSM_SELF_TEST", None)
    accel.init()
    accel_bus.registers[LSM6DS3.STAT_REG] = [0x00]
    with self.assertRaises(Sensor.DataNotReady):
      accel.get_event(123)

    gyro, gyro_bus = self._make_sensor(LSM6DS3_Gyro, chip_id=0x6A)
    gyro.init()
    gyro_bus.registers[LSM6DS3.STAT_REG] = [0x00]
    with self.assertRaises(Sensor.DataNotReady):
      gyro.get_event(123)

    for chip_id, raw_temp, expected_temp in (
      (0x69, 160, 35.0),   # 25 + 160 / 16
      (0x6A, 2560, 35.0),  # 25 + 2560 / 256
    ):
      temp, temp_bus = self._make_sensor(LSM6DS3_Temp, chip_id=chip_id)
      temp.init()
      temp_bus.registers[0x20] = list(struct.pack("<h", raw_temp))
      evt = temp.get_event()
      self.assertAlmostEqual(evt.temperature, expected_temp)


if __name__ == "__main__":
  unittest.main()
