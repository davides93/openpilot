package it.openpilot.observer

import kotlin.math.exp
import kotlin.math.max
import kotlin.math.min

/**
 * Auto davanti -> accelerazione di frenata (solo shadow mode). Copia di mobile_observer/core/lead_follow.py:
 * stesse costanti e stessi casi di test. Riferimento: radard.py (lead dal modello) e long_mpc.py (distanza di sicurezza).
 * Non e' l'MPC di openpilot: usa la sua distanza di sicurezza e chiude il divario in HORIZON_S.
 */
object LeadFollow {
  const val STOP_DISTANCE = 6.0
  const val COMFORT_BRAKE = 2.5
  const val T_FOLLOW = 1.45
  const val RADAR_TO_CAMERA = 1.52
  const val LEAD_PROB_MIN = 0.5
  const val ACCEL_MIN = -3.5
  const val ACCEL_MAX = 2.0
  const val HORIZON_S = 4.0
  const val MIN_CONSECUTIVE_FRAMES = 3
  const val MAX_LEAD_DISTANCE = 120.0

  // indici nel vettore 'outputs' [2580]
  const val LEAD_START = 1907
  const val LEAD_PROB_START = 2051
  const val PLAN_START = 917

  data class Lead(val dRel: Double, val vLead: Double, val prob: Double)

  /** Valori grezzi del modello che servono: x e v della selezione 0, logit di probabilita', velocita' del piano. */
  data class RawLead(val x0: Float, val v0: Float, val probLogit: Float, val modelVEgo: Float)

  fun sigmoid(x: Double): Double = 1.0 / (1.0 + exp(-x.coerceIn(-50.0, 50.0)))

  fun leadFromRaw(raw: RawLead, vEgo: Double): Lead? {
    val prob = sigmoid(raw.probLogit.toDouble())
    if (prob <= LEAD_PROB_MIN) return null
    val dRel = raw.x0 - RADAR_TO_CAMERA
    val vLead = max(0.0, vEgo + (raw.v0 - raw.modelVEgo))
    if (!dRel.isFinite() || dRel <= 0.0 || dRel > MAX_LEAD_DISTANCE) return null
    return Lead(dRel, vLead, prob)
  }

  fun safeObstacleDistance(vEgo: Double): Double =
    vEgo * vEgo / (2 * COMFORT_BRAKE) + T_FOLLOW * vEgo + STOP_DISTANCE

  fun leadAccel(lead: Lead, vEgo: Double): Double {
    val gap = (lead.dRel + lead.vLead * lead.vLead / (2 * COMFORT_BRAKE)) - safeObstacleDistance(vEgo)
    val a = 2.0 * (gap + (lead.vLead - vEgo) * HORIZON_S) / (HORIZON_S * HORIZON_S)
    return min(ACCEL_MAX, max(ACCEL_MIN, a))
  }

  /** min(accelerazione del modello, accelerazione per l'auto davanti), come longitudinal_planner. */
  fun combine(modelAccel: Double, lead: Lead?, vEgo: Double): Pair<Double, Boolean> {
    if (lead == null) return Pair(modelAccel, false)
    val a = leadAccel(lead, vEgo)
    return if (a < modelAccel) Pair(a, true) else Pair(modelAccel, false)
  }

  const val SMOOTH_TAU_S = 0.3 // LONG_SMOOTH_SECONDS di openpilot

  /** smooth_value di openpilot, ma con il passo di tempo reale del frame (a 10 Hz non e' piu' 0,05 s). */
  fun smooth(value: Double, prev: Double, dtS: Double, tau: Double = SMOOTH_TAU_S): Double {
    val alpha = 1.0 - exp(-dtS.coerceAtLeast(0.0) / tau)
    return alpha * value + (1 - alpha) * prev
  }

  /** should_stop di openpilot (drive_helpers). */
  fun shouldStop(vEgo: Double, aTarget: Double): Boolean = vEgo < 0.3 && aTarget < 0.1

  /** Anti frenata fantasma: il lead conta solo dopo MIN_CONSECUTIVE_FRAMES frame consecutivi. */
  class Tracker {
    private var count = 0
    fun update(lead: Lead?): Lead? {
      count = if (lead != null) count + 1 else 0
      return if (count >= MIN_CONSECUTIVE_FRAMES) lead else null
    }
  }
}
