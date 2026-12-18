package it.openpilot.observer

import org.junit.Assert.assertEquals
import org.junit.Test

class GeometryTest {
  @Test fun warpMatrixMatchesPythonReference() {
    // riferimento: mobile_observer.core.phone_camera.phone_warp_matrix(K(70deg,1280x720), (0, 0.02, -0.03))
    val k = Geometry.intrinsicsFromFov(1280, 720, 70.0)
    assertEquals(914.0147243149534, k[0], 1e-9)
    val m = Geometry.warpMatrix(k, 0.0, 0.02, -0.03)
    val ref = doubleArrayOf(1.025055569962286, 0.013456151073729434, 349.1184989929909,
      0.011866351728459802, 1.0121189098154, 290.2723249720215,
      3.296208813461062e-05, 2.196666809698905e-05, 0.9898662224419389)
    for (i in 0..8) assertEquals("m[$i]", ref[i], m[i], 1e-9)
  }

  @Test fun curvatureScaling() {
    assertEquals(0.01, Geometry.curvature(2.25f, 15.0), 1e-9) // 2.25/225
    assertEquals(0.32, Geometry.curvature(2.0f, 0.0), 1e-9)   // v clampata a 2.5
  }
}
