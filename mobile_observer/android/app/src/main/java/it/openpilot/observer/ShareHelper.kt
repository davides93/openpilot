package it.openpilot.observer

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.util.Log
import android.widget.Toast
import androidx.core.content.FileProvider
import java.io.File

/** Condivisione dei file di registrazione: parte solo da un'azione esplicita dell'utente, i file restano sul telefono. */
object ShareHelper {
  fun share(activity: Activity, files: List<File>, subject: String) {
    if (files.isEmpty()) {
      Toast.makeText(activity, "Nessun file da condividere", Toast.LENGTH_SHORT).show()
      return
    }
    try {
      val uris = ArrayList<Uri>()
      for (f in files) uris.add(FileProvider.getUriForFile(activity, "${activity.packageName}.files", f))
      val send = Intent(Intent.ACTION_SEND_MULTIPLE).apply {
        type = "*/*"
        putParcelableArrayListExtra(Intent.EXTRA_STREAM, uris)
        putExtra(Intent.EXTRA_SUBJECT, subject)
        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
      }
      activity.startActivity(Intent.createChooser(send, "Condividi $subject"))
    } catch (e: Exception) {
      Log.e("Observer", "share", e)
      Toast.makeText(activity, "Impossibile condividere i file", Toast.LENGTH_LONG).show()
    }
  }
}
