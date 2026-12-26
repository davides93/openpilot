package it.openpilot.observer

import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/** Elenco delle registrazioni salvate in Android/data/it.openpilot.observer/files/: obs-<ms>.jsonl e, se c'e', obs-<ms>.mp4. */
object Recordings {
  data class Recording(val startMs: Long, val json: File, val video: File?) {
    val files: List<File> get() = listOfNotNull(json, video)
  }

  private val NAME = Regex("""obs-(\d+)\.jsonl""")

  /** Dalla piu' recente alla piu' vecchia. Un video vuoto (registrazione interrotta) non conta. */
  fun list(dir: File?): List<Recording> {
    val all = dir?.listFiles() ?: return emptyList()
    return all.mapNotNull { f ->
      val m = NAME.matchEntire(f.name) ?: return@mapNotNull null
      val start = m.groupValues[1].toLongOrNull() ?: return@mapNotNull null
      val mp4 = File(f.parentFile, "obs-$start.mp4")
      Recording(start, f, if (mp4.exists() && mp4.length() > 0) mp4 else null)
    }.sortedByDescending { it.startMs }
  }

  fun sizeLabel(bytes: Long): String = when {
    bytes >= 1_000_000 -> "%.1f MB".format(Locale.ROOT, bytes / 1_000_000.0)
    bytes >= 1_000 -> "%.0f kB".format(Locale.ROOT, bytes / 1_000.0)
    else -> "$bytes B"
  }

  fun label(r: Recording, locale: Locale = Locale.getDefault()): String {
    val date = SimpleDateFormat("dd/MM/yyyy HH:mm:ss", locale).format(Date(r.startMs))
    val video = r.video?.let { "video ${sizeLabel(it.length())}" } ?: "senza video"
    return "$date\nlog ${sizeLabel(r.json.length())} · $video"
  }
}
