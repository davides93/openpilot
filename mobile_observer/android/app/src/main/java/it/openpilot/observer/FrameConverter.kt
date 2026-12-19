package it.openpilot.observer

import androidx.camera.core.ImageProxy

/**
 * Da frame YUV_420_888 della camera al tensore uint8 [6,128,256] del modello:
 * Y a 4 sotto-campioni (0::2,0::2 / 1::2,0::2 / 0::2,1::2 / 1::2,1::2), U e V (128x256).
 * Il frame virtuale 512x256 si ottiene col warp M (modello -> camera).
 */
class FrameConverter(private val m: DoubleArray, srcW: Int, srcH: Int) {
  companion object { const val W = 512; const val H = 256; const val OUT = 6 * 128 * 256 }

  private val w = srcW
  private val h = srcH
  // mappa precalcolata: coordinate sorgente (x*16 fixed point non necessario: float)
  private val sx = FloatArray(W * H)
  private val sy = FloatArray(W * H)
  var valid = 0
    private set

  init {
    var ok = 0
    for (y in 0 until H) for (x in 0 until W) {
      val d = m[6] * x + m[7] * y + m[8]
      val px = ((m[0] * x + m[1] * y + m[2]) / d).toFloat()
      val py = ((m[3] * x + m[4] * y + m[5]) / d).toFloat()
      sx[y * W + x] = px; sy[y * W + x] = py
      if (px >= 0 && px <= w - 1 && py >= 0 && py <= h - 1) ok++
    }
    valid = ok
  }

  /** Scrive 6*128*256 byte in `out`. rotation180: frame capovolto (sensorLandscape rovesciato). */
  fun convert(img: ImageProxy, rotation180: Boolean, out: ByteArray) {
    val yP = img.planes[0]; val uP = img.planes[1]; val vP = img.planes[2]
    val yBuf = yP.buffer; val uBuf = uP.buffer; val vBuf = vP.buffer
    val yRs = yP.rowStride; val uRs = uP.rowStride; val uPs = uP.pixelStride
    val vRs = vP.rowStride; val vPs = vP.pixelStride
    val plane = 128 * 256
    for (cy in 0 until 128) for (cx in 0 until 256) {
      for (q in 0 until 4) {
        // q: 0=(0,0) 1=(1,0) 2=(0,1) 3=(1,1) -> (dy,dx) = (q&1, q>>1)
        val my = cy * 2 + (q and 1)
        val mx = cx * 2 + (q shr 1)
        val i = my * W + mx
        var px = sx[i]; var py = sy[i]
        if (rotation180) { px = (w - 1) - px; py = (h - 1) - py }
        val v = if (px < 0f || py < 0f || px > w - 1 || py > h - 1) 0 else sampleY(yBuf, yRs, px, py)
        out[q * plane + cy * 256 + cx] = v.toByte()
      }
      // crominanza al centro del blocco 2x2 del frame modello
      val i = (cy * 2) * W + cx * 2
      var px = (sx[i] + sx[i + 1 + W]) / 2f; var py = (sy[i] + sy[i + 1 + W]) / 2f
      if (rotation180) { px = (w - 1) - px; py = (h - 1) - py }
      var u = 128; var v = 128
      if (px >= 0f && py >= 0f && px <= w - 1 && py <= h - 1) {
        val cxs = (px / 2).toInt(); val cys = (py / 2).toInt()
        u = uBuf.get(cys * uRs + cxs * uPs).toInt() and 0xFF
        v = vBuf.get(cys * vRs + cxs * vPs).toInt() and 0xFF
      }
      out[4 * plane + cy * 256 + cx] = u.toByte()
      out[5 * plane + cy * 256 + cx] = v.toByte()
    }
  }

  private fun sampleY(buf: java.nio.ByteBuffer, rs: Int, x: Float, y: Float): Int {
    val x0 = x.toInt(); val y0 = y.toInt()
    val x1 = minOf(x0 + 1, w - 1); val y1 = minOf(y0 + 1, h - 1)
    val fx = x - x0; val fy = y - y0
    val a = buf.get(y0 * rs + x0).toInt() and 0xFF
    val b = buf.get(y0 * rs + x1).toInt() and 0xFF
    val c = buf.get(y1 * rs + x0).toInt() and 0xFF
    val d = buf.get(y1 * rs + x1).toInt() and 0xFF
    return ((a * (1 - fx) + b * fx) * (1 - fy) + (c * (1 - fx) + d * fx) * fy + 0.5f).toInt()
  }
}
