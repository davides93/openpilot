package it.openpilot.observer

import android.content.ContentUris
import android.content.ContentValues
import android.content.Context
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.util.Log
import android.widget.Toast
import androidx.annotation.RequiresApi
import java.io.File
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors

/**
 * Copia ogni registrazione conclusa in Download/OpenPilot Observer. Android cancella la cartella dell'app quando la
 * disinstalli; i file in Download invece restano. Da Android 10 non serve nessun permesso per scriverci.
 *
 * Il lavoro gira su un thread suo: non rallenta ne' il modello ne' l'interfaccia. [sync] copia tutto quello che manca,
 * quindi recupera da solo anche le registrazioni di versioni precedenti e le copie interrotte o fallite.
 */
object DownloadCopier {
  const val FOLDER = "OpenPilot Observer"
  const val DISPLAY_PATH = "Download/$FOLDER"
  private val RELATIVE_PATH = "${Environment.DIRECTORY_DOWNLOADS}/$FOLDER/"
  private const val TAG = "Observer"
  private const val PREFS = "download_copies"
  // tipo generico: con un tipo preciso Android potrebbe cambiare l'estensione .jsonl
  private const val MIME_JSON = "application/octet-stream"

  private val executor = Executors.newSingleThreadExecutor()
  private val main by lazy { Handler(Looper.getMainLooper()) }
  private val inProgress = ConcurrentHashMap.newKeySet<String>()

  val supported: Boolean get() = Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q

  /** Da chiamare prima di creare i file: finche' e' attiva, la registrazione non viene copiata. */
  fun recordingStarted(jsonName: String) {
    inProgress.add(jsonName)
  }

  /** Da chiamare quando log e video sono chiusi. */
  fun recordingClosed(jsonName: String) {
    inProgress.remove(jsonName)
  }

  /**
   * Stato delle copie per lo Storico, letto da Download e non dal solo registro: chi lo guarda sta decidendo se puo'
   * disinstallare. Interroga MediaStore: non chiamarla dal thread principale.
   */
  private fun states(context: Context, items: List<Recordings.Recording>): Map<String, Recordings.CopyState> {
    val present = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) published(context) else emptyMap()
    val done = copied(context)
    return items.associate { it.json.name to Recordings.copyState(it, present, done) }
  }

  /** Copia in Download quello che manca. [onDone] arriva sempre, sul thread principale, con lo stato delle copie. */
  fun sync(context: Context, onDone: ((Map<String, Recordings.CopyState>) -> Unit)? = null) {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return
    val app = context.applicationContext
    executor.execute {
      var ok = 0
      var failed = 0
      for (r in Recordings.list(app.getExternalFilesDir(null))) {
        for (f in Recordings.toCopy(r, inProgress, copied(app))) {
          try {
            val size = copy(app, f)
            app.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putLong(f.name, size).commit()
            ok++
          } catch (e: Exception) {
            if (!f.exists()) continue // eliminata dallo Storico durante la copia
            Log.e(TAG, "copia in Download: ${f.name}", e)
            failed++
          }
        }
      }
      val msg = message(ok, failed)
      val states = if (onDone != null) states(app, Recordings.list(app.getExternalFilesDir(null))) else emptyMap()
      main.post {
        if (msg != null) Toast.makeText(app, msg, Toast.LENGTH_LONG).show()
        onDone?.invoke(states)
      }
    }
  }

  internal fun message(ok: Int, failed: Int): String? = when {
    failed > 0 -> "Copia in Download non riuscita: non disinstallare l'app. Libera spazio e riaprila per riprovare."
    ok > 0 -> "Registrazione copiata in $DISPLAY_PATH"
    else -> null
  }

  private fun copied(context: Context): Map<String, Long> =
    context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).all.mapNotNull { (k, v) -> (v as? Long)?.let { k to it } }.toMap()

  /** Nome e dimensione delle copie complete presenti ora in Download. Vuoto se la lettura fallisce: mai un falso "copiata". */
  @RequiresApi(Build.VERSION_CODES.Q)
  private fun published(context: Context): Map<String, Long> {
    val m = HashMap<String, Long>()
    try {
      context.contentResolver.query(
        MediaStore.Downloads.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY),
        arrayOf(MediaStore.MediaColumns.DISPLAY_NAME, MediaStore.MediaColumns.SIZE),
        "${MediaStore.MediaColumns.IS_PENDING} = 0 AND ${MediaStore.MediaColumns.RELATIVE_PATH} = ?", arrayOf(RELATIVE_PATH), null,
      )?.use { while (it.moveToNext()) m[it.getString(0) ?: continue] = it.getLong(1) }
    } catch (e: Exception) {
      Log.e(TAG, "lettura copie in Download", e)
      return emptyMap()
    }
    return m
  }

  /** Il file resta nascosto (IS_PENDING) finche' non e' completo: in Download non compaiono mai copie a meta'. */
  @RequiresApi(Build.VERSION_CODES.Q)
  private fun copy(context: Context, src: File): Long {
    val resolver = context.contentResolver
    val collection = MediaStore.Downloads.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
    deleteInterruptedCopies(context, collection, src.name)
    val values = ContentValues().apply {
      put(MediaStore.MediaColumns.DISPLAY_NAME, src.name)
      put(MediaStore.MediaColumns.MIME_TYPE, if (src.extension == "mp4") "video/mp4" else MIME_JSON)
      put(MediaStore.MediaColumns.RELATIVE_PATH, RELATIVE_PATH)
      put(MediaStore.MediaColumns.IS_PENDING, 1)
    }
    val uri = resolver.insert(collection, values) ?: throw IOException("insert nullo")
    try {
      val expected = src.length()
      val written = src.inputStream().use { input ->
        val out = resolver.openOutputStream(uri, "w") ?: throw IOException("output nullo")
        out.use { input.copyTo(it, 1 shl 16) }
      }
      if (written != expected) throw IOException("copiati $written byte su $expected")
      val publish = ContentValues().apply { put(MediaStore.MediaColumns.IS_PENDING, 0) }
      if (resolver.update(uri, publish, null, null) != 1) throw IOException("pubblicazione non riuscita")
      return written
    } catch (e: Exception) {
      try { resolver.delete(uri, null, null) } catch (_: Exception) {}
      throw e
    }
  }

  /** Toglie i resti nascosti di una copia interrotta (app chiusa a meta'). Le copie complete non si toccano mai. */
  @RequiresApi(Build.VERSION_CODES.Q)
  @Suppress("DEPRECATION") // setIncludePending: unica via anche su Android 10
  private fun deleteInterruptedCopies(context: Context, collection: Uri, name: String) {
    val c = MediaStore.MediaColumns.IS_PENDING
    val where = "$c = 1 AND ${MediaStore.MediaColumns.DISPLAY_NAME} = ? AND ${MediaStore.MediaColumns.RELATIVE_PATH} = ?"
    val ids = ArrayList<Long>()
    context.contentResolver.query(
      MediaStore.setIncludePending(collection), arrayOf(MediaStore.MediaColumns._ID), where, arrayOf(name, RELATIVE_PATH), null,
    )?.use { while (it.moveToNext()) ids.add(it.getLong(0)) }
    for (id in ids) context.contentResolver.delete(ContentUris.withAppendedId(collection, id), null, null)
  }
}
