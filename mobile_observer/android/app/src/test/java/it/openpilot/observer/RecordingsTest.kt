package it.openpilot.observer

import java.io.File
import java.util.Locale
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class RecordingsTest {
  private fun tempDir(): File = File.createTempFile("obs", "dir").let { it.delete(); it.mkdirs(); it }

  @Test fun listsNewestFirstWithOptionalVideoAndIgnoresOtherFiles() {
    val d = tempDir()
    File(d, "obs-1000.jsonl").writeText("a")
    File(d, "obs-3000.jsonl").writeText("bbb")
    File(d, "obs-3000.mp4").writeText("video")
    File(d, "obs-2000.jsonl").writeText("cc")
    File(d, "obs-2000.mp4").writeText("") // video vuoto: ignorato
    File(d, "altro.txt").writeText("x")
    File(d, "obs-abc.jsonl").writeText("x")
    val r = Recordings.list(d)
    assertEquals(listOf(3000L, 2000L, 1000L), r.map { it.startMs })
    assertNotNull(r[0].video)
    assertNull(r[1].video)
    assertNull(r[2].video)
    assertEquals(2, r[0].files.size)
    d.deleteRecursively()
  }

  @Test fun oldRecordingsWithoutVideoAreListed() {
    val d = tempDir()
    File(d, "obs-1766000000000.jsonl").writeText("{}")
    val r = Recordings.list(d)
    assertEquals(1, r.size)
    assertTrue(Recordings.label(r[0], Locale.ITALY).contains("senza video"))
    d.deleteRecursively()
  }

  @Test fun missingDirIsEmptyAndSizesAreReadable() {
    assertTrue(Recordings.list(null).isEmpty())
    assertEquals("512 B", Recordings.sizeLabel(512))
    assertEquals("2 kB", Recordings.sizeLabel(2_000))
    assertEquals("14.1 MB", Recordings.sizeLabel(14_100_000))
  }
}
