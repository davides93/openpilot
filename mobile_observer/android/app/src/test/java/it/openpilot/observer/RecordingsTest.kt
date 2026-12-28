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

  @Test fun copiesOnlyFinishedAndMissingFiles() {
    val d = tempDir()
    File(d, "obs-1000.jsonl").writeText("abc")
    File(d, "obs-1000.mp4").writeText("video")
    File(d, "obs-2000.jsonl").writeText("") // avvio fallito: niente da copiare
    val (empty, r) = Recordings.list(d)
    fun names(inProgress: Set<String>, copied: Map<String, Long>) = Recordings.toCopy(r, inProgress, copied).map { it.name }

    assertEquals(listOf("obs-1000.jsonl", "obs-1000.mp4"), names(emptySet(), emptyMap()))
    assertEquals(listOf("obs-1000.jsonl", "obs-1000.mp4"), names(setOf("obs-9999.jsonl"), emptyMap()))
    assertTrue(names(setOf("obs-1000.jsonl"), emptyMap()).isEmpty()) // ancora in corso
    assertEquals(listOf("obs-1000.mp4"), names(emptySet(), mapOf("obs-1000.jsonl" to 3L)))
    assertEquals(listOf("obs-1000.jsonl"), names(emptySet(), mapOf("obs-1000.jsonl" to 2L, "obs-1000.mp4" to 5L))) // copia vecchia
    assertTrue(names(emptySet(), mapOf("obs-1000.jsonl" to 3L, "obs-1000.mp4" to 5L)).isEmpty())
    assertTrue(Recordings.toCopy(empty, emptySet(), emptyMap()).isEmpty())
    d.deleteRecursively()
  }

  @Test fun copyStateTrustsOnlyWhatIsReallyInDownload() {
    val d = tempDir()
    File(d, "obs-1000.jsonl").writeText("abc")
    File(d, "obs-1000.mp4").writeText("video")
    val r = Recordings.list(d).single()
    val both = mapOf("obs-1000.jsonl" to 3L, "obs-1000.mp4" to 5L)
    assertEquals(Recordings.CopyState.COPIED, Recordings.copyState(r, both, both))
    assertEquals(Recordings.CopyState.REMOVED, Recordings.copyState(r, mapOf("obs-1000.jsonl" to 3L), both)) // video tolto da Download
    assertEquals(Recordings.CopyState.REMOVED, Recordings.copyState(r, emptyMap(), both))
    assertEquals(Recordings.CopyState.MISSING, Recordings.copyState(r, emptyMap(), emptyMap()))
    assertEquals(Recordings.CopyState.MISSING, Recordings.copyState(r, mapOf("obs-1000.jsonl" to 2L), emptyMap()))
    d.deleteRecursively()
  }

  @Test fun copyFailureIsNeverHiddenBySuccess() {
    assertNull(DownloadCopier.message(0, 0))
    assertTrue(DownloadCopier.message(1, 0)!!.contains(DownloadCopier.DISPLAY_PATH))
    assertTrue(DownloadCopier.message(1, 1)!!.contains("non disinstallare"))
  }
}
