package it.openpilot.observer

import android.content.Context
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager

/** Campo visivo orizzontale dai dati reali della camera posteriore (Camera2), al posto dei 70 gradi stimati. */
object CameraSpecs {
  const val DEFAULT_HFOV_DEG = 70.0
  data class Fov(val hfovDeg: Double, val source: String)

  fun backCameraFov(ctx: Context): Fov {
    try {
      val cm = ctx.getSystemService(Context.CAMERA_SERVICE) as CameraManager
      val back = cm.cameraIdList.filter {
        cm.getCameraCharacteristics(it).get(CameraCharacteristics.LENS_FACING) == CameraCharacteristics.LENS_FACING_BACK
      }
      val id = back.firstOrNull() ?: return Fov(DEFAULT_HFOV_DEG, "stimato")
      val ch = cm.getCameraCharacteristics(id)
      val f = ch.get(CameraCharacteristics.LENS_INFO_AVAILABLE_FOCAL_LENGTHS)?.firstOrNull()
      val size = ch.get(CameraCharacteristics.SENSOR_INFO_PHYSICAL_SIZE)
      if (f == null || size == null) return Fov(DEFAULT_HFOV_DEG, "stimato")
      val fov = Geometry.hfovDeg(f.toDouble(), size.width.toDouble())
      if (fov < 40.0 || fov > 110.0) return Fov(DEFAULT_HFOV_DEG, "stimato")
      val note = if (back.size > 1) "camera2:$id (più camere posteriori, controllare)" else "camera2:$id"
      return Fov(fov, note)
    } catch (e: Exception) {
      return Fov(DEFAULT_HFOV_DEG, "stimato")
    }
  }
}
