package it.openpilot.observer

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.util.AttributeSet
import android.view.View

/** HUD: volante simulato, barra accelerazione/frenata, fase. SIMULAZIONE: nessun comando al veicolo. */
class HudView(ctx: Context, attrs: AttributeSet? = null) : View(ctx, attrs) {
  var steerDeg = 0f
  var accel = 0f
  var speedKmh = 0f
  var info = ""
  private val p = Paint(Paint.ANTI_ALIAS_FLAG)

  fun phase(): String = when {
    accel < -0.3f -> "FRENA"
    accel > 0.3f -> "ACCELERA"
    else -> "MANTIENI"
  }

  override fun onDraw(c: Canvas) {
    val dp = resources.displayMetrics.density
    val cx = width / 2f; val cy = height - 90 * dp
    p.color = Color.argb(140, 0, 0, 0); p.style = Paint.Style.FILL
    c.drawRoundRect(cx - 220 * dp, cy - 70 * dp, cx + 220 * dp, cy + 60 * dp, 16 * dp, 16 * dp, p)
    // volante
    c.save(); c.rotate(-steerDeg, cx - 140 * dp, cy)
    p.color = Color.WHITE; p.style = Paint.Style.STROKE; p.strokeWidth = 5 * dp
    c.drawCircle(cx - 140 * dp, cy, 40 * dp, p)
    c.drawLine(cx - 180 * dp, cy, cx - 100 * dp, cy, p)
    c.drawLine(cx - 140 * dp, cy, cx - 140 * dp, cy + 40 * dp, p)
    c.restore()
    // barra accelerazione (verde su, rosso giu)
    val bx = cx + 150 * dp
    p.style = Paint.Style.FILL; p.color = Color.DKGRAY
    c.drawRect(bx, cy - 55 * dp, bx + 20 * dp, cy + 45 * dp, p)
    val h = minOf(Math.abs(accel) / 3f, 1f) * 50 * dp
    p.color = if (accel >= 0) Color.rgb(80, 200, 80) else Color.rgb(230, 70, 70)
    if (accel >= 0) c.drawRect(bx, cy - h, bx + 20 * dp, cy, p) else c.drawRect(bx, cy, bx + 20 * dp, cy + h, p)
    // testo
    p.color = Color.WHITE; p.textSize = 22 * dp
    c.drawText("Volante %+.0f°".format(steerDeg), cx - 70 * dp, cy - 25 * dp, p)
    c.drawText("%+.1f m/s²  %.0f km/h".format(accel, speedKmh), cx - 70 * dp, cy + 5 * dp, p)
    p.textSize = 26 * dp; p.isFakeBoldText = true
    c.drawText(phase(), cx - 70 * dp, cy + 38 * dp, p)
    p.isFakeBoldText = false; p.textSize = 14 * dp
    c.drawText("SIMULAZIONE - nessun comando al veicolo  $info", 12 * dp, 24 * dp, p)
  }
}
