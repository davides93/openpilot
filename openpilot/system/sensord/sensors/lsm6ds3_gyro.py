import math
import time

from openpilot.cereal import log
from openpilot.system.sensord.sensors.lsm6ds3 import LSM6DS3

class LSM6DS3_Gyro(LSM6DS3):
  LSM6DS3_GYRO_I2C_REG_CTRL2_G   = 0x11
  LSM6DS3_GYRO_I2C_REG_OUTX_L_G  = 0x22

  LSM6DS3_GYRO_ODR_104HZ       = (0b0100 << 4)
  LSM6DS3_GYRO_INT1_DRDY_G     = 0b10
  LSM6DS3_GYRO_DRDY_GDA        = 0b10

  LSM6DS3_GYRO_ODR_208HZ       = (0b0101 << 4)
  LSM6DS3_GYRO_FS_2000dps      = (0b11 << 2)
  LSM6DS3_GYRO_POSITIVE_TEST   = (0b01 << 2)
  LSM6DS3_GYRO_NEGATIVE_TEST   = (0b11 << 2)
  LSM6DS3_GYRO_MIN_ST_LIMIT_mdps = 150000.0
  LSM6DS3_GYRO_MAX_ST_LIMIT_mdps = 700000.0

  def init(self) -> None:
    super().init()

    # self-test
    if self._self_test_enabled():
      self.self_test(self.LSM6DS3_GYRO_POSITIVE_TEST)
      self.self_test(self.LSM6DS3_GYRO_NEGATIVE_TEST)

    # actual init
    self.writes((
      # TODO: set scale. Default is +- 250 deg/s
      (self.LSM6DS3_GYRO_I2C_REG_CTRL2_G, self.LSM6DS3_GYRO_ODR_104HZ),
      # Configure data ready signal to pulse mode
      (self.DRDY_CFG, self.DRDY_PULSE_MODE),
    ))
    value = self.read(self.INT1_CTRL, 1)[0]
    value |= self.LSM6DS3_GYRO_INT1_DRDY_G
    self.write(self.INT1_CTRL, value)

  def get_event(self, ts: int | None = None) -> log.SensorEventData:
    assert ts is not None  # must come from the IRQ event

    # Check if gyroscope data is ready, since it's shared with accelerometer
    status_reg = self.read(self.STAT_REG, 1)[0]
    if not (status_reg & self.LSM6DS3_GYRO_DRDY_GDA):
      raise self.DataNotReady

    b = self.read(self.LSM6DS3_GYRO_I2C_REG_OUTX_L_G, 6)
    x = self.parse_16bit(b[0], b[1])
    y = self.parse_16bit(b[2], b[3])
    z = self.parse_16bit(b[4], b[5])
    scale = (8.75 / 1000.0) * (math.pi / 180.0)
    xyz = [y * scale, -x * scale, z * scale]

    event = log.SensorEventData.new_message()
    event.timestamp = ts
    event.source = self.source
    g = event.init('gyroUncalibrated')
    g.v = xyz
    return event

  def shutdown(self) -> None:
    self._shutdown_channel(self.LSM6DS3_GYRO_INT1_DRDY_G, self.LSM6DS3_GYRO_I2C_REG_CTRL2_G)

  def self_test(self, test_type: int) -> None:
    # Set ODR to 208Hz, FS to 2000dps (70.0 mdps/LSB)
    self._run_self_test(
      test_type=test_type,
      ctrl_reg=self.LSM6DS3_GYRO_I2C_REG_CTRL2_G,
      ctrl_val=self.LSM6DS3_GYRO_ODR_208HZ | self.LSM6DS3_GYRO_FS_2000dps,
      drdy_mask=self.LSM6DS3_GYRO_DRDY_GDA,
      out_reg=self.LSM6DS3_GYRO_I2C_REG_OUTX_L_G,
      scaling=70.0,
      off_delay=0.15,
      on_delay=0.05,
      min_limit=self.LSM6DS3_GYRO_MIN_ST_LIMIT_mdps,
      max_limit=self.LSM6DS3_GYRO_MAX_ST_LIMIT_mdps,
      sensor_name="Gyroscope",
    )

if __name__ == "__main__":
  s = LSM6DS3_Gyro(1)
  s.init()
  time.sleep(0.1)
  print(s.get_event(0))
  s.shutdown()
