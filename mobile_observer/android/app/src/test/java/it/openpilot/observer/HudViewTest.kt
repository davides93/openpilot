package it.openpilot.observer

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class HudViewTest {
  @Test fun accelBarIsSymmetricWithZeroTickAndNoBrakingOverflow() {
    val cy = 500f
    val dp = 3f
    val maxBrake = HudView.computeAccelBarGeometry(cy, dp, -3.0f)
    assertEquals(cy - 50f * dp, maxBrake.trackTop, 1e-4f)
    assertEquals(cy + 50f * dp, maxBrake.trackBottom, 1e-4f)
    assertEquals(cy, maxBrake.zeroY, 1e-4f)
    assertEquals(cy, maxBrake.fillTop, 1e-4f)
    assertEquals(maxBrake.trackBottom, maxBrake.fillBottom, 1e-4f)

    val extremeBrake = HudView.computeAccelBarGeometry(cy, dp, -8.0f)
    assertEquals(extremeBrake.trackBottom, extremeBrake.fillBottom, 1e-4f)

    val maxAccel = HudView.computeAccelBarGeometry(cy, dp, 3.0f)
    assertEquals(maxAccel.trackTop, maxAccel.fillTop, 1e-4f)
    assertEquals(cy, maxAccel.fillBottom, 1e-4f)

    val neutral = HudView.computeAccelBarGeometry(cy, dp, 0f)
    assertEquals(cy, neutral.fillTop, 1e-4f)
    assertEquals(cy, neutral.fillBottom, 1e-4f)
  }

  @Test fun topBannerRespectsSafeInsetsAndDoesNotCollideWithRecButton() {
    val dp = 2f
    val viewWidth = 1000f
    val safeLeft = 48
    val safeTop = 32
    val safeRight = 24
    val recReserved = 180f

    val bounds = HudView.computeTopBannerBounds(viewWidth, safeLeft, safeTop, safeRight, recReserved, dp)
    assertEquals(safeLeft + 12f * dp, bounds.left, 1e-4f)
    assertEquals(safeTop + 8f * dp, bounds.top, 1e-4f)
    assertTrue(bounds.maxRight <= viewWidth - safeRight - recReserved)
    assertTrue(bounds.maxWidth > 0f)
  }

  @Test fun gpsWarningAndSpeedFormattingReflectGpsAvailability() {
    val deniedWarn = HudView.gpsWarningText(HudView.GpsStatus.DENIED)
    assertNotNull(deniedWarn)
    assertTrue(deniedWarn!!.contains("2.5 m/s"))

    val noFixWarn = HudView.gpsWarningText(HudView.GpsStatus.NO_FIX)
    assertNotNull(noFixWarn)
    assertTrue(noFixWarn!!.contains("2.5 m/s"))

    assertNull(HudView.gpsWarningText(HudView.GpsStatus.ACTIVE))

    val deniedSpeed = HudView.formatAccelSpeedLine(0.0f, 0f, HudView.GpsStatus.DENIED)
    assertFalse(deniedSpeed.contains("0 km/h"))
    assertTrue(deniedSpeed.contains("-- km/h"))

    val noFixSpeed = HudView.formatAccelSpeedLine(0.0f, 0f, HudView.GpsStatus.NO_FIX)
    assertFalse(noFixSpeed.contains("0 km/h"))
    assertTrue(noFixSpeed.contains("-- km/h"))

    val activeSpeed = HudView.formatAccelSpeedLine(1.2f, 54f, HudView.GpsStatus.ACTIVE)
    assertTrue(activeSpeed.contains("54 km/h"))
  }

  @Test fun phaseLabelsMatchThresholds() {
    assertEquals("FRENA", HudView.phaseForAccel(-0.5f))
    assertEquals("ACCELERA", HudView.phaseForAccel(0.5f))
    assertEquals("MANTIENI", HudView.phaseForAccel(0.0f))
  }

  @Test fun stopOverridesPhase() {
    assertEquals("STOP", HudView.phaseFor(-0.1f, true))
    assertEquals("FRENA", HudView.phaseFor(-0.5f, false))
  }

  @Test fun recordingGatingAndFriendlyMessage() {
    assertFalse(MainActivity.canStartRecording(cameraActive = false, modelReady = false))
    assertFalse(MainActivity.canStartRecording(cameraActive = true, modelReady = false))
    assertFalse(MainActivity.canStartRecording(cameraActive = false, modelReady = true))
    assertTrue(MainActivity.canStartRecording(cameraActive = true, modelReady = true))

    assertTrue(MainActivity.canEnableRecordButton(cameraActive = false, modelReady = false, isRecording = true))
    assertFalse(MainActivity.canEnableRecordButton(cameraActive = true, modelReady = false, isRecording = false))

    val msg = MainActivity.formatRecordingStartedMessage("obs-1234.jsonl")
    assertTrue(msg.contains("obs-1234.jsonl"))
    assertFalse(msg.contains("/"))
  }
}
