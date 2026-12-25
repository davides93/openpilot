import os
import time
from collections.abc import Iterable

from openpilot.cereal import log
from openpilot.system.sensord.sensors.i2c_sensor import Sensor


class LSM6DS3(Sensor):
  DEVICE_ADDRESS = 0x6A
  WHO_AM_I = 0x0F
  CHIP_IDS = [0x69, 0x6A]

  DRDY_CFG  = 0x0B
  INT1_CTRL = 0x0D
  CTRL3_C   = 0x12
  CTRL5_C   = 0x14
  STAT_REG  = 0x1E

  DRDY_PULSE_MODE = (1 << 7)

  @property
  def device_address(self) -> int:
    return self.DEVICE_ADDRESS

  def reset(self) -> None:
    self.write(self.CTRL3_C, 0x1)
    time.sleep(0.1)

  def init(self) -> None:
    chip_id = self.verify_chip_id(self.WHO_AM_I, self.CHIP_IDS)
    if chip_id == 0x6A:
      self.source = log.SensorEventData.SensorSource.lsm6ds3trc
    else:
      self.source = log.SensorEventData.SensorSource.lsm6ds3

  @staticmethod
  def _self_test_enabled() -> bool:
    return os.getenv("LSM_SELF_TEST") == "1"

  def _shutdown_channel(self, int1_mask: int, ctrl_reg: int) -> None:
    # Disable data ready interrupt on INT1
    value = self.read(self.INT1_CTRL, 1)[0]
    value &= ~int1_mask
    self.write(self.INT1_CTRL, value)

    # Power down by clearing ODR bits
    value = self.read(ctrl_reg, 1)[0]
    value &= 0x0F
    self.write(ctrl_reg, value)

  def _wait_for_data_ready(self, drdy_mask: int) -> None:
    while True:
      drdy = self.read(self.STAT_REG, 1)[0]
      if drdy & drdy_mask:
        break

  def _read_and_avg_data(self, drdy_mask: int, out_reg: int, scaling: float) -> list[float]:
    out_buf = [0.0, 0.0, 0.0]
    for _ in range(5):
      self._wait_for_data_ready(drdy_mask)
      b = self.read(out_reg, 6)
      for j in range(3):
        val = self.parse_16bit(b[j*2], b[j*2+1]) * scaling
        out_buf[j] += val
    return [x / 5.0 for x in out_buf]

  def _run_self_test(
    self,
    test_type: int,
    ctrl_reg: int,
    ctrl_val: int,
    drdy_mask: int,
    out_reg: int,
    scaling: float,
    off_delay: float,
    on_delay: float,
    min_limit: float,
    max_limit: float,
    sensor_name: str,
    setup_writes: Iterable[tuple[int, int]] = (),
  ) -> None:
    self.writes(setup_writes)
    self.write(ctrl_reg, ctrl_val)

    # Wait for stable output
    time.sleep(off_delay)
    self._wait_for_data_ready(drdy_mask)
    val_st_off = self._read_and_avg_data(drdy_mask, out_reg, scaling)

    # Enable self-test
    self.write(self.CTRL5_C, test_type)

    # Wait for stable output
    time.sleep(on_delay)
    self._wait_for_data_ready(drdy_mask)
    val_st_on = self._read_and_avg_data(drdy_mask, out_reg, scaling)

    # Disable sensor and self-test
    self.write(ctrl_reg, 0)
    self.write(self.CTRL5_C, 0)

    # Calculate differences and check limits
    test_val = [abs(on - off) for on, off in zip(val_st_on, val_st_off, strict=True)]
    for val in test_val:
      if val < min_limit or val > max_limit:
        raise self.SensorException(f"{sensor_name} self-test failed for test type {test_type}")
