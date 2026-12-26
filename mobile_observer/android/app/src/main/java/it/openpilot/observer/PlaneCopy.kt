package it.openpilot.observer

import java.nio.ByteBuffer

/** Copia di piani YUV, separata da VideoRecorder per poterla provare con un test JVM puro. */
internal object PlaneCopy {
  /** Copia un piano rispettando row stride e pixel stride di sorgente e destinazione. */
  fun copyPlane(
    src: ByteBuffer,
    srcRowStride: Int,
    srcPixelStride: Int,
    dst: ByteBuffer,
    dstRowStride: Int,
    dstPixelStride: Int,
    w: Int,
    h: Int,
  ) {
    val s = src.duplicate()
    if (srcPixelStride == 1 && dstPixelStride == 1) {
      val row = ByteArray(w)
      for (y in 0 until h) {
        s.position(y * srcRowStride)
        s.get(row, 0, w)
        dst.position(y * dstRowStride)
        dst.put(row, 0, w)
      }
    } else {
      for (y in 0 until h) {
        for (x in 0 until w) {
          dst.put(y * dstRowStride + x * dstPixelStride, s.get(y * srcRowStride + x * srcPixelStride))
        }
      }
    }
  }
}
