package it.openpilot.observer

import kotlin.math.atan
import kotlin.math.cos
import kotlin.math.max
import kotlin.math.sin
import kotlin.math.tan

/** Matrici 3x3 row-major (9 double). Porta di openpilot/common/transformations (get_warp_matrix). */
object Geometry {
  private const val FL = 910.0
  private const val CY = 47.6
  // seconda immagine ("wide"/big): calib_from_sbigmodel di openpilot, focale 455 e centro 0,5*(256+CY)
  private const val FL_WIDE = 455.0
  private const val CY_WIDE = 0.5 * (256.0 + CY)

  // view_frame_from_device_frame
  private val V = doubleArrayOf(0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 1.0, 0.0, 0.0)
  // calib_from_medmodel = inv(K_med @ ...)
  private val B_MED = calibFromModel(FL, CY)
  private val B_WIDE = calibFromModel(FL_WIDE, CY_WIDE)

  private fun calibFromModel(fl: Double, cy: Double) =
    doubleArrayOf(0.0, 0.0, 1.0, 1 / fl, 0.0, -256.0 / fl, 0.0, 1 / fl, -cy / fl)

  fun mul(a: DoubleArray, b: DoubleArray): DoubleArray {
    val o = DoubleArray(9)
    for (i in 0..2) for (j in 0..2) for (k in 0..2) o[i * 3 + j] += a[i * 3 + k] * b[k * 3 + j]
    return o
  }

  /** Rz @ Ry @ Rx con euler = (roll, pitch, yaw). */
  fun rotFromEuler(roll: Double, pitch: Double, yaw: Double): DoubleArray {
    val cx = cos(roll); val sx = sin(roll)
    val cy = cos(pitch); val sy = sin(pitch)
    val cz = cos(yaw); val sz = sin(yaw)
    val rx = doubleArrayOf(1.0, 0.0, 0.0, 0.0, cx, -sx, 0.0, sx, cx)
    val ry = doubleArrayOf(cy, 0.0, sy, 0.0, 1.0, 0.0, -sy, 0.0, cy)
    val rz = doubleArrayOf(cz, -sz, 0.0, sz, cz, 0.0, 0.0, 0.0, 1.0)
    return mul(rz, mul(ry, rx))
  }

  /** FOV orizzontale (gradi) da focale e larghezza del sensore, stessa unita' (mm). */
  fun hfovDeg(focal: Double, sensorWidth: Double): Double = Math.toDegrees(2 * atan(sensorWidth / (2 * focal)))

  fun intrinsicsFromFov(width: Int, height: Int, hfovDeg: Double): DoubleArray {
    val f = (width / 2.0) / tan(Math.toRadians(hfovDeg) / 2)
    return doubleArrayOf(f, 0.0, width / 2.0, 0.0, f, height / 2.0, 0.0, 0.0, 1.0)
  }

  /** Mappa pixel del frame modello (512x256) -> pixel della camera. */
  fun warpMatrix(k: DoubleArray, roll: Double = 0.0, pitch: Double = 0.0, yaw: Double = 0.0): DoubleArray =
    mul(mul(mul(k, V), rotFromEuler(roll, pitch, yaw)), B_MED)

  /** Come warpMatrix, ma per la seconda immagine del modello (geometria "wide" di openpilot, get_warp_matrix con bigmodel_frame=True). */
  fun warpMatrixWide(k: DoubleArray, roll: Double = 0.0, pitch: Double = 0.0, yaw: Double = 0.0): DoubleArray =
    mul(mul(mul(k, V), rotFromEuler(roll, pitch, yaw)), B_WIDE)

  /** Curvatura (1/m, + = sinistra) e accelerazione dall'uscita 'action' del modello (come modeld.py). */
  fun curvature(action0: Float, vEgo: Double): Double = action0 / max(2.5, vEgo).let { it * it }

  fun steerWheelDeg(
    curvature: Double,
    wheelbase: Double = VehicleProfile.WHEELBASE_M,
    steerRatio: Double = VehicleProfile.STEER_RATIO,
  ): Double =
    Math.toDegrees(atan(curvature * wheelbase)) * steerRatio
}
