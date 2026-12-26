package it.openpilot.observer

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Stessi casi di mobile_observer/tests/test_lead_follow.py. */
class LeadFollowTest {
  private fun accel(vEgo: Double, d: Double, vLead: Double) = LeadFollow.leadAccel(LeadFollow.Lead(d, vLead, 0.99), vEgo)

  @Test fun safeDistanceMatchesOpenpilotFormula() {
    assertEquals(6.0, LeadFollow.safeObstacleDistance(0.0), 1e-9)
    assertEquals(100.0 / 5 + 14.5 + 6, LeadFollow.safeObstacleDistance(10.0), 1e-9)
  }

  @Test fun knownCases() {
    assertEquals(-3.5, accel(15.0, 30.0, 0.0), 0.1)   // auto ferma a 30 m a 54 km/h
    assertTrue(accel(15.0, 60.0, 15.0) > 0.0)         // stessa velocita' a 60 m
    assertEquals(-1.7, accel(7.5, 3.5, 7.5), 0.1)     // traffico lento a 3,5 m
    assertTrue(accel(7.5, 20.0, 7.5) > 0.0)           // 20 m > 16,9 m di sicurezza
    assertEquals(-0.28, accel(25.0, 40.0, 25.0), 0.1) // 90 km/h a 40 m
  }

  @Test fun noPhantomBrakingWithoutLead() {
    val (a, fromLead) = LeadFollow.combine(0.1, null, 15.0)
    assertEquals(0.1, a, 1e-12)
    assertTrue(!fromLead)
  }

  @Test fun trackerNeedsConsecutiveFrames() {
    val t = LeadFollow.Tracker()
    val lead = LeadFollow.Lead(10.0, 0.0, 0.9)
    assertNull(t.update(lead)); assertNull(t.update(lead))
    assertNotNull(t.update(lead))
    assertNull(t.update(null))
    assertNull(t.update(lead))
  }

  @Test fun combineTakesMinimum() {
    val (a, fromLead) = LeadFollow.combine(0.2, LeadFollow.Lead(30.0, 0.0, 0.9), 15.0)
    assertTrue(fromLead && a < -3.0)
    val (b, fromLead2) = LeadFollow.combine(-5.0, LeadFollow.Lead(60.0, 15.0, 0.9), 15.0)
    assertTrue(!fromLead2); assertEquals(-5.0, b, 1e-12)
  }

  @Test fun leadFromRawThresholdAndGeometry() {
    assertNull(LeadFollow.leadFromRaw(LeadFollow.RawLead(20f, 5f, -1f, 5f), 7.0))
    assertNull(LeadFollow.leadFromRaw(LeadFollow.RawLead(-1f, 5f, 2f, 5f), 7.0))
    val l = LeadFollow.leadFromRaw(LeadFollow.RawLead(21.52f, 4f, 2f, 6f), 7.0)!!
    assertEquals(20.0, l.dRel, 1e-4); assertEquals(5.0, l.vLead, 1e-4)
  }

  @Test fun smoothingUsesRealTimeStep() {
    // alpha = 1 - exp(-dt/0,3): a 20 Hz 0,153, a 10 Hz 0,283
    assertEquals(0.153, LeadFollow.smooth(1.0, 0.0, 0.05), 1e-3)
    assertEquals(0.283, LeadFollow.smooth(1.0, 0.0, 0.1), 1e-3)
  }

  @Test fun stopRule() {
    assertTrue(LeadFollow.shouldStop(0.1, 0.0))
    assertTrue(!LeadFollow.shouldStop(5.0, 0.0))
    assertTrue(!LeadFollow.shouldStop(0.1, 0.5))
  }
}
