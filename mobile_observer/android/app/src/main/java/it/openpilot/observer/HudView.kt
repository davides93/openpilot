package it.openpilot.observer

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.util.AttributeSet
import android.view.View
import kotlin.math.abs

/** HUD: volante simulato, barra accelerazione/frenata, fase. SIMULAZIONE: nessun comando al veicolo. */
class HudView(ctx: Context, attrs: AttributeSet? = null) : View(ctx, attrs) {
  enum class GpsStatus { DENIED, NO_FIX, ACTIVE }
  enum class ModelStatus { IDLE, LOADING, READY, ERROR }

  data class AccelBarGeometry(
    val trackTop: Float,
    val trackBottom: Float,
    val zeroY: Float,
    val fillTop: Float,
    val fillBottom: Float,
  )

  data class BannerBounds(
    val left: Float,
    val top: Float,
    val maxRight: Float,
  ) {
    val maxWidth: Float get() = (maxRight - left).coerceAtLeast(0f)
  }

  var steerDeg = 0f
  var accel = 0f
  var speedKmh = 0f
  var info = ""
  /** true: regola di arresto di openpilot (STOP). */
  var stop = false
  /** Indica da dove viene la frenata, es. "auto davanti". Vuoto: modello. */
  var phaseNote = ""
  /** Avviso arancione quando il risultato e' degradato (frequenza bassa, FOV stimato...). */
  var degradedText: String? = null
  var gpsStatus: GpsStatus = GpsStatus.NO_FIX
  var modelStatus: ModelStatus = ModelStatus.IDLE
  var topEndReservedPx = 0f

  private var safeLeft = 0
  private var safeTop = 0
  private var safeRight = 0
  private var safeBottom = 0
  private val p = Paint(Paint.ANTI_ALIAS_FLAG)

  fun updateSafeInsets(left: Int, top: Int, right: Int, bottom: Int) {
    if (safeLeft == left && safeTop == top && safeRight == right && safeBottom == bottom) return
    safeLeft = left
    safeTop = top
    safeRight = right
    safeBottom = bottom
    invalidate()
  }

  fun phase(): String = phaseFor(accel, stop) + (if (phaseNote.isNotBlank() && !stop) " ($phaseNote)" else "")

  override fun onDraw(c: Canvas) {
    val dp = resources.displayMetrics.density
    val cx = width / 2f
    val cy = height - safeBottom - 90 * dp
    p.color = Color.argb(140, 0, 0, 0)
    p.style = Paint.Style.FILL
    c.drawRoundRect(cx - 220 * dp, cy - 70 * dp, cx + 220 * dp, cy + 60 * dp, 16 * dp, 16 * dp, p)

    // volante
    c.save()
    c.rotate(-steerDeg, cx - 140 * dp, cy)
    p.color = Color.WHITE
    p.style = Paint.Style.STROKE
    p.strokeWidth = 5 * dp
    c.drawCircle(cx - 140 * dp, cy, 40 * dp, p)
    c.drawLine(cx - 180 * dp, cy, cx - 100 * dp, cy, p)
    c.drawLine(cx - 140 * dp, cy, cx - 140 * dp, cy + 40 * dp, p)
    c.restore()

    // barra accelerazione simmetrica (verde su, rosso giu) con tacca zero a cy
    val bx = cx + 150 * dp
    val barWidth = 20 * dp
    val bar = computeAccelBarGeometry(cy, dp, accel)
    p.style = Paint.Style.FILL
    p.color = Color.DKGRAY
    c.drawRect(bx, bar.trackTop, bx + barWidth, bar.trackBottom, p)
    p.color = if (accel >= 0f) Color.rgb(80, 200, 80) else Color.rgb(230, 70, 70)
    c.drawRect(bx, bar.fillTop, bx + barWidth, bar.fillBottom, p)
    p.color = Color.WHITE
    p.style = Paint.Style.STROKE
    p.strokeWidth = 2 * dp
    c.drawLine(bx - 3 * dp, bar.zeroY, bx + barWidth + 3 * dp, bar.zeroY, p)

    // testo pannello inferiore
    p.style = Paint.Style.FILL
    p.color = Color.WHITE
    p.textSize = 22 * dp
    p.isFakeBoldText = false
    c.drawText("Volante %+.0f° (stima)".format(steerDeg), cx - 70 * dp, cy - 25 * dp, p)
    c.drawText(formatAccelSpeedLine(accel, speedKmh, gpsStatus), cx - 70 * dp, cy + 5 * dp, p)
    p.textSize = 26 * dp
    p.isFakeBoldText = true
    c.drawText(phase(), cx - 70 * dp, cy + 38 * dp, p)

    // banner superiore con scrim scuro dentro i safe insets senza sovrapporsi a recBtn
    val reserved = if (topEndReservedPx > 0f) topEndReservedPx else DEFAULT_TOP_END_RESERVED_DP * dp
    val bounds = computeTopBannerBounds(width.toFloat(), safeLeft, safeTop, safeRight, reserved, dp)
    var nextTop = drawBadge(
      c = c,
      text = formatTopBannerText(info),
      left = bounds.left,
      top = bounds.top,
      maxWidth = bounds.maxWidth,
      bgColor = Color.argb(185, 0, 0, 0),
      textColor = Color.WHITE,
      bold = false,
      dp = dp,
    )

    // badge avviso GPS quando negato o senza segnale
    val gpsWarning = gpsWarningText(gpsStatus)
    if (gpsWarning != null) {
      nextTop = drawBadge(
        c = c,
        text = gpsWarning,
        left = bounds.left,
        top = nextTop + 6 * dp,
        maxWidth = bounds.maxWidth,
        bgColor = Color.argb(210, 176, 92, 0),
        textColor = Color.WHITE,
        bold = true,
        dp = dp,
      )
    }

    // avviso risultato degradato (frequenza sotto i 20 Hz del modello, ecc.)
    degradedText?.let { warning ->
      nextTop = drawBadge(
        c = c,
        text = warning,
        left = bounds.left,
        top = nextTop + 6 * dp,
        maxWidth = bounds.maxWidth,
        bgColor = Color.argb(210, 176, 92, 0),
        textColor = Color.WHITE,
        bold = true,
        dp = dp,
      )
    }

    // indicatore di caricamento modello
    if (modelStatus == ModelStatus.LOADING) {
      drawBadge(
        c = c,
        text = MODEL_LOADING_TEXT,
        left = bounds.left,
        top = nextTop + 6 * dp,
        maxWidth = bounds.maxWidth,
        bgColor = Color.argb(205, 28, 86, 150),
        textColor = Color.WHITE,
        bold = true,
        dp = dp,
      )
    }
  }

  private fun drawBadge(
    c: Canvas,
    text: String,
    left: Float,
    top: Float,
    maxWidth: Float,
    bgColor: Int,
    textColor: Int,
    bold: Boolean,
    dp: Float,
  ): Float {
    val padH = 10 * dp
    val padV = 6 * dp
    p.style = Paint.Style.FILL
    p.textSize = 14 * dp
    p.isFakeBoldText = bold
    val availTextW = (maxWidth - 2 * padH).coerceAtLeast(24 * dp)
    val fitted = ellipsizeToWidth(text, availTextW)
    val textW = p.measureText(fitted)
    val fm = p.fontMetrics
    val textH = fm.descent - fm.ascent
    val right = (left + textW + 2 * padH).coerceAtMost(left + maxWidth)
    val bottom = top + textH + 2 * padV

    p.color = bgColor
    c.drawRoundRect(left, top, right, bottom, 8 * dp, 8 * dp, p)
    p.color = textColor
    c.drawText(fitted, left + padH, top + padV - fm.ascent, p)
    p.isFakeBoldText = false
    return bottom
  }

  private fun ellipsizeToWidth(text: String, maxWidth: Float): String {
    if (p.measureText(text) <= maxWidth) return text
    val ellipsis = "…"
    val ellipsisW = p.measureText(ellipsis)
    val count = p.breakText(text, true, (maxWidth - ellipsisW).coerceAtLeast(0f), null)
    return if (count <= 0) ellipsis else text.substring(0, count).trimEnd() + ellipsis
  }

  companion object {
    const val ACCEL_HALF_TRACK_DP = 50f
    const val MAX_ACCEL_MPS2 = 3f
    const val BANNER_MARGIN_START_DP = 12f
    const val BANNER_MARGIN_TOP_DP = 8f
    const val BANNER_GAP_BEFORE_REC_DP = 8f
    const val DEFAULT_TOP_END_RESERVED_DP = 104f
    const val MODEL_LOADING_TEXT = "Caricamento modello di guida…"

    fun phaseFor(accel: Float, stop: Boolean): String = if (stop) "STOP" else phaseForAccel(accel)

    fun phaseForAccel(accel: Float): String = when {
      accel < -0.3f -> "FRENA"
      accel > 0.3f -> "ACCELERA"
      else -> "MANTIENI"
    }

    fun computeAccelBarGeometry(cy: Float, dp: Float, accel: Float): AccelBarGeometry {
      val half = ACCEL_HALF_TRACK_DP * dp
      val trackTop = cy - half
      val trackBottom = cy + half
      val clampedFraction = minOf(abs(accel) / MAX_ACCEL_MPS2, 1f)
      val h = clampedFraction * half
      val fillTop = if (accel >= 0f) cy - h else cy
      val fillBottom = if (accel >= 0f) cy else cy + h
      return AccelBarGeometry(
        trackTop = trackTop,
        trackBottom = trackBottom,
        zeroY = cy,
        fillTop = fillTop,
        fillBottom = fillBottom,
      )
    }

    fun computeTopBannerBounds(
      viewWidth: Float,
      safeLeft: Int,
      safeTop: Int,
      safeRight: Int,
      topEndReservedPx: Float,
      dp: Float,
    ): BannerBounds {
      val left = safeLeft + BANNER_MARGIN_START_DP * dp
      val top = safeTop + BANNER_MARGIN_TOP_DP * dp
      val maxRight = (viewWidth - safeRight - topEndReservedPx - BANNER_GAP_BEFORE_REC_DP * dp)
        .coerceAtLeast(left)
      return BannerBounds(left = left, top = top, maxRight = maxRight)
    }

    fun formatTopBannerText(info: String): String =
      if (info.isBlank()) "SIMULAZIONE - nessun comando al veicolo"
      else "SIMULAZIONE - nessun comando al veicolo  $info"

    fun gpsWarningText(status: GpsStatus): String? = when (status) {
      GpsStatus.DENIED -> "GPS negato · sterzo stimato (2.5 m/s)"
      GpsStatus.NO_FIX -> "GPS senza segnale · sterzo stimato (2.5 m/s)"
      GpsStatus.ACTIVE -> null
    }

    fun formatAccelSpeedLine(accel: Float, speedKmh: Float, status: GpsStatus): String = when (status) {
      GpsStatus.ACTIVE -> "%+.1f m/s²  %.0f km/h".format(accel, speedKmh)
      GpsStatus.DENIED -> "%+.1f m/s²  -- km/h (GPS negato)".format(accel)
      GpsStatus.NO_FIX -> "%+.1f m/s²  -- km/h (attesa GPS)".format(accel)
    }
  }
}
