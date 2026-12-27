package it.openpilot.observer

import java.nio.ByteBuffer
import org.junit.Assert.assertEquals
import org.junit.Test

class PlaneCopyTest {
  @Test fun copyPlaneHandlesStridesAndInterleavedChroma() {
    // sorgente 4x2 con row stride 6 e pixel stride 2 (come U/V interleavati): valori 10..17 nelle posizioni utili
    val src = ByteBuffer.allocate(12)
    for (y in 0 until 2) for (x in 0 until 4) src.put(y * 6 + x, (10 + y * 4 + x).toByte())
    val dst = ByteBuffer.allocate(8)
    PlaneCopy.copyPlane(src, 6, 1, dst, 4, 1, 4, 2)
    for (i in 0 until 8) assertEquals(10 + i, dst.get(i).toInt())

    val src2 = ByteBuffer.allocate(16)
    for (y in 0 until 2) for (x in 0 until 2) src2.put(y * 8 + x * 2, (1 + y * 2 + x).toByte())
    val dst2 = ByteBuffer.allocate(4)
    PlaneCopy.copyPlane(src2, 8, 2, dst2, 2, 1, 2, 2)
    for (i in 0 until 4) assertEquals(1 + i, dst2.get(i).toInt())
  }
}
