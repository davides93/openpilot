package it.openpilot.observer

import android.graphics.Color
import android.os.Bundle
import android.view.Gravity
import android.view.ViewGroup
import android.widget.ArrayAdapter
import android.widget.LinearLayout
import android.widget.ListView
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat

/** Storico delle registrazioni salvate nell'app: tocca una voce per condividere il JSON (con o senza video) o eliminarla. */
class RecordingsActivity : AppCompatActivity() {
  private lateinit var list: ListView
  private lateinit var empty: TextView
  private var items: List<Recordings.Recording> = emptyList()

  override fun onCreate(savedInstanceState: Bundle?) {
    super.onCreate(savedInstanceState)
    title = "Registrazioni"
    val dp = resources.displayMetrics.density
    val pad = (16 * dp).toInt()

    val header = TextView(this).apply {
      text = "Registrazioni salvate sul telefono"
      textSize = 20f
      setTextColor(Color.WHITE)
      setPadding(pad, pad, pad, pad / 2)
    }
    val hint = TextView(this).apply {
      text = "Tocca una registrazione per condividere il JSON (con o senza video) o eliminarla. " +
        (if (DownloadCopier.supported) "Una copia va in ${DownloadCopier.DISPLAY_PATH} e resta anche se disinstalli l'app. " else "") +
        "Contiene il percorso GPS: condividila solo con chi vuoi."
      textSize = 13f
      setTextColor(Color.rgb(200, 200, 205))
      setPadding(pad, 0, pad, pad / 2)
    }
    empty = TextView(this).apply {
      text = "Nessuna registrazione. Premi REC nella schermata principale."
      textSize = 15f
      gravity = Gravity.CENTER
      setTextColor(Color.WHITE)
      setPadding(pad, pad * 2, pad, pad)
    }
    list = ListView(this).apply {
      setOnItemClickListener { _, _, position, _ -> items.getOrNull(position)?.let { showActions(it) } }
    }
    val root = LinearLayout(this).apply {
      orientation = LinearLayout.VERTICAL
      setBackgroundColor(Color.rgb(16, 18, 22))
      addView(header, ViewGroup.LayoutParams(-1, -2))
      addView(hint, ViewGroup.LayoutParams(-1, -2))
      addView(empty, ViewGroup.LayoutParams(-1, -2))
      addView(list, LinearLayout.LayoutParams(-1, 0, 1f))
    }
    setContentView(root)
    ViewCompat.setOnApplyWindowInsetsListener(root) { v, insets ->
      val safe = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
      v.setPadding(safe.left, safe.top, safe.right, safe.bottom)
      insets
    }
    ViewCompat.requestApplyInsets(root)
  }

  override fun onResume() {
    super.onResume()
    refresh()
    DownloadCopier.sync(this) {
      copyStates = it
      if (!isDestroyed) refresh()
    }
  }

  private fun refresh() {
    items = Recordings.list(getExternalFilesDir(null))
    val labels = items.map { "${Recordings.label(it)}\n${copyLabel(it)}" }
    list.adapter = object : ArrayAdapter<String>(this, android.R.layout.simple_list_item_1, labels) {
      override fun getView(position: Int, convertView: android.view.View?, parent: ViewGroup): android.view.View {
        val v = super.getView(position, convertView, parent) as TextView
        v.setTextColor(Color.WHITE)
        v.textSize = 16f
        return v
      }
    }
    empty.visibility = if (items.isEmpty()) android.view.View.VISIBLE else android.view.View.GONE
  }

  private var copyStates: Map<String, Recordings.CopyState> = emptyMap()

  private fun copyLabel(r: Recordings.Recording): String = when {
    !DownloadCopier.supported -> "solo nell'app: condividila prima di disinstallare"
    else -> copyStates[r.json.name]?.label ?: "controllo la copia in Download..."
  }

  private fun showActions(r: Recordings.Recording) {
    val options = ArrayList<String>()
    options.add("Condividi solo il JSON")
    if (r.video != null) options.add("Condividi JSON e video")
    options.add("Elimina")
    AlertDialog.Builder(this)
      .setTitle(Recordings.label(r).replace("\n", " · "))
      .setItems(options.toTypedArray()) { _, which ->
        when (options[which]) {
          "Condividi solo il JSON" -> ShareHelper.share(this, listOf(r.json), r.json.name)
          "Condividi JSON e video" -> ShareHelper.share(this, r.files, r.json.name)
          else -> confirmDelete(r)
        }
      }
      .setNegativeButton("Annulla", null)
      .show()
  }

  private fun confirmDelete(r: Recordings.Recording) {
    AlertDialog.Builder(this)
      .setTitle("Eliminare la registrazione?")
      .setMessage("Cancella dall'app ${r.json.name}${if (r.video != null) " e il video" else ""}. Non si può annullare. " +
        "L'eventuale copia in Download resta: per toglierla usa l'app File.")
      .setPositiveButton("Elimina") { _, _ ->
        val ok = r.files.map { it.delete() }.all { it }
        Toast.makeText(this, if (ok) "Registrazione eliminata" else "Impossibile eliminare", Toast.LENGTH_SHORT).show()
        refresh()
      }
      .setNegativeButton("Annulla", null)
      .show()
  }
}
