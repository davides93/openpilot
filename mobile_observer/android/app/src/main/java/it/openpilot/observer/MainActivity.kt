package it.openpilot.observer

import android.Manifest
import android.annotation.SuppressLint
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.location.Location
import android.location.LocationManager
import android.net.Uri
import android.os.Bundle
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import android.util.Size
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import androidx.core.location.LocationListenerCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import java.io.File
import java.io.FileWriter
import java.io.IOException
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

class MainActivity : AppCompatActivity() {
  private lateinit var preview: PreviewView
  private lateinit var hud: HudView
  private lateinit var recBtn: Button
  private lateinit var gpsPromptBtn: Button
  private lateinit var topControls: LinearLayout
  private lateinit var cameraOverlay: LinearLayout
  private lateinit var modelErrorOverlay: LinearLayout

  private val executor = Executors.newSingleThreadExecutor()
  private val modelLock = Any()
  private var model: DrivingModel? = null
  private var converter: FrameConverter? = null
  private val frame6 = ByteArray(FrameConverter.OUT)

  @Volatile private var speed = 0.0
  @Volatile private var hasGpsFix = false
  @Volatile private var destroyed = false

  private var locationManager: LocationManager? = null
  private var locationListener: LocationListenerCompat? = null
  private var cameraStarted = false
  private var cameraActive = false
  private var modelReady = false
  private var modelLoading = false
  private var initialPermissionHandled = false
  private var locationPermissionRequested = false

  private var log: FileWriter? = null
  private val recording = AtomicBoolean(false)
  private var t0 = 0L
  private var frames = 0

  override fun onCreate(savedInstanceState: Bundle?) {
    super.onCreate(savedInstanceState)
    window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    locationManager = getSystemService(LOCATION_SERVICE) as? LocationManager

    val dp = resources.displayMetrics.density
    val marginPx = (8 * dp).toInt()

    preview = PreviewView(this)
    hud = HudView(this)

    recBtn = Button(this).apply {
      text = "REC"
      isEnabled = false
      alpha = DISABLED_ALPHA
      setOnClickListener { toggleRec() }
    }
    gpsPromptBtn = Button(this).apply {
      text = "Attiva GPS"
      visibility = View.GONE
      setOnClickListener { promptLocationPermission() }
    }
    topControls = LinearLayout(this).apply {
      orientation = LinearLayout.VERTICAL
      gravity = Gravity.END
      addView(recBtn, LinearLayout.LayoutParams(-2, -2))
      addView(gpsPromptBtn, LinearLayout.LayoutParams(-2, -2).apply { topMargin = (6 * dp).toInt() })
    }
    topControls.addOnLayoutChangeListener { v, _, _, _, _, _, _, _, _ ->
      val reserved = v.width + marginPx
      if (reserved > 0 && hud.topEndReservedPx != reserved.toFloat()) {
        hud.topEndReservedPx = reserved.toFloat()
        hud.invalidate()
      }
    }

    cameraOverlay = buildCameraOverlay(dp)
    modelErrorOverlay = buildModelErrorOverlay(dp)

    val root = FrameLayout(this)
    root.addView(preview, FrameLayout.LayoutParams(-1, -1))
    root.addView(hud, FrameLayout.LayoutParams(-1, -1))
    root.addView(
      topControls,
      FrameLayout.LayoutParams(-2, -2, Gravity.TOP or Gravity.END).apply {
        topMargin = marginPx
        rightMargin = marginPx
      },
    )
    root.addView(
      modelErrorOverlay,
      FrameLayout.LayoutParams(-2, -2, Gravity.CENTER).apply {
        leftMargin = (24 * dp).toInt()
        rightMargin = (24 * dp).toInt()
      },
    )
    root.addView(cameraOverlay, FrameLayout.LayoutParams(-1, -1))
    setContentView(root)

    ViewCompat.setOnApplyWindowInsetsListener(root) { _, insets ->
      val safe = insets.getInsets(
        WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout(),
      )
      (topControls.layoutParams as FrameLayout.LayoutParams).apply {
        topMargin = safe.top + marginPx
        rightMargin = safe.right + marginPx
      }
      topControls.requestLayout()
      cameraOverlay.setPadding(
        safe.left + (24 * dp).toInt(),
        safe.top + (24 * dp).toInt(),
        safe.right + (24 * dp).toInt(),
        safe.bottom + (24 * dp).toInt(),
      )
      hud.updateSafeInsets(safe.left, safe.top, safe.right, safe.bottom)
      insets
    }
    ViewCompat.requestApplyInsets(root)

    val need = arrayOf(Manifest.permission.CAMERA, Manifest.permission.ACCESS_FINE_LOCATION)
    if (need.all { ContextCompat.checkSelfPermission(this, it) == PackageManager.PERMISSION_GRANTED }) {
      initialPermissionHandled = true
      syncStateForPermissions()
    } else {
      locationPermissionRequested = true
      ActivityCompat.requestPermissions(this, need, REQ_PERMISSIONS)
    }
  }

  private fun buildCameraOverlay(dp: Float): LinearLayout {
    val pad = (24 * dp).toInt()
    val gap = (12 * dp).toInt()
    val title = TextView(this).apply {
      text = "Permesso fotocamera necessario"
      setTextColor(Color.WHITE)
      textSize = 20f
      gravity = Gravity.CENTER
    }
    val message = TextView(this).apply {
      text = "Per osservare la strada e simulare i comandi di guida è necessario concedere l'accesso alla fotocamera."
      setTextColor(Color.rgb(220, 220, 225))
      textSize = 15f
      gravity = Gravity.CENTER
    }
    val retryBtn = Button(this).apply {
      text = "Riprova"
      setOnClickListener {
        locationPermissionRequested = true
        ActivityCompat.requestPermissions(
          this@MainActivity,
          arrayOf(Manifest.permission.CAMERA, Manifest.permission.ACCESS_FINE_LOCATION),
          REQ_PERMISSIONS,
        )
      }
    }
    val settingsBtn = Button(this).apply {
      text = "Apri impostazioni"
      setOnClickListener { openAppSettings() }
    }
    val actions = LinearLayout(this).apply {
      orientation = LinearLayout.HORIZONTAL
      gravity = Gravity.CENTER
      addView(retryBtn, LinearLayout.LayoutParams(-2, -2).apply { rightMargin = gap })
      addView(settingsBtn, LinearLayout.LayoutParams(-2, -2))
    }
    return LinearLayout(this).apply {
      orientation = LinearLayout.VERTICAL
      gravity = Gravity.CENTER
      setBackgroundColor(Color.argb(230, 16, 18, 22))
      setPadding(pad, pad, pad, pad)
      isClickable = true
      isFocusable = true
      visibility = View.GONE
      addView(title, LinearLayout.LayoutParams(-2, -2).apply { bottomMargin = gap })
      addView(message, LinearLayout.LayoutParams(-2, -2).apply { bottomMargin = gap * 2 })
      addView(actions, LinearLayout.LayoutParams(-2, -2))
    }
  }

  private fun buildModelErrorOverlay(dp: Float): LinearLayout {
    val pad = (16 * dp).toInt()
    val gap = (10 * dp).toInt()
    val message = TextView(this).apply {
      text = MODEL_ERROR_MESSAGE
      setTextColor(Color.WHITE)
      textSize = 15f
      gravity = Gravity.CENTER
    }
    val retryBtn = Button(this).apply {
      text = "Riprova"
      setOnClickListener { loadModel() }
    }
    return LinearLayout(this).apply {
      orientation = LinearLayout.VERTICAL
      gravity = Gravity.CENTER
      setBackgroundColor(Color.argb(220, 110, 28, 28))
      setPadding(pad, pad, pad, pad)
      visibility = View.GONE
      addView(message, LinearLayout.LayoutParams(-2, -2).apply { bottomMargin = gap })
      addView(retryBtn, LinearLayout.LayoutParams(-2, -2))
    }
  }

  override fun onResume() {
    super.onResume()
    if (initialPermissionHandled || hasCameraPermission()) {
      initialPermissionHandled = true
      syncStateForPermissions()
    }
  }

  override fun onStop() {
    super.onStop()
    stopLocationUpdates()
  }

  override fun onRequestPermissionsResult(code: Int, perms: Array<out String>, res: IntArray) {
    super.onRequestPermissionsResult(code, perms, res)
    if (code == REQ_PERMISSIONS || code == REQ_LOCATION) {
      initialPermissionHandled = true
      syncStateForPermissions()
    }
  }

  private fun hasCameraPermission(): Boolean =
    ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED

  private fun hasLocationPermission(): Boolean =
    ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED

  private fun syncStateForPermissions() {
    if (!hasCameraPermission()) {
      cameraOverlay.visibility = View.VISIBLE
      gpsPromptBtn.visibility = View.GONE
      modelErrorOverlay.visibility = View.GONE
      stopLocationUpdates()
      updateRecButtonState()
      return
    }

    cameraOverlay.visibility = View.GONE
    if (hasLocationPermission()) {
      gpsPromptBtn.visibility = View.GONE
      startLocationUpdates()
    } else {
      stopLocationUpdates()
      hasGpsFix = false
      speed = 0.0
      hud.gpsStatus = HudView.GpsStatus.DENIED
      hud.invalidate()
      gpsPromptBtn.visibility = View.VISIBLE
    }

    if (!cameraStarted) {
      cameraStarted = true
      startCamera()
    }
    if (!modelReady && !modelLoading && modelErrorOverlay.visibility != View.VISIBLE) {
      loadModel()
    }
    updateRecButtonState()
  }

  private fun promptLocationPermission() {
    val canAskAgain = !locationPermissionRequested ||
      ActivityCompat.shouldShowRequestPermissionRationale(this, Manifest.permission.ACCESS_FINE_LOCATION)
    if (canAskAgain) {
      locationPermissionRequested = true
      ActivityCompat.requestPermissions(this, arrayOf(Manifest.permission.ACCESS_FINE_LOCATION), REQ_LOCATION)
    } else {
      openAppSettings()
    }
  }

  private fun openAppSettings() {
    val intent = Intent(
      Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
      Uri.fromParts("package", packageName, null),
    )
    try {
      startActivity(intent)
    } catch (e: ActivityNotFoundException) {
      Log.e(TAG, "settings", e)
      Toast.makeText(this, "Impossibile aprire le impostazioni", Toast.LENGTH_SHORT).show()
    }
  }

  @SuppressLint("MissingPermission")
  private fun startLocationUpdates() {
    if (!hasLocationPermission()) return
    val lm = locationManager ?: return
    if (locationListener != null) {
      hud.gpsStatus = if (hasGpsFix) HudView.GpsStatus.ACTIVE else HudView.GpsStatus.NO_FIX
      hud.invalidate()
      return
    }
    hud.gpsStatus = if (hasGpsFix) HudView.GpsStatus.ACTIVE else HudView.GpsStatus.NO_FIX
    hud.invalidate()
    val listener = object : LocationListenerCompat {
      override fun onLocationChanged(l: Location) {
        if (l.hasSpeed()) {
          speed = l.speed.toDouble()
          if (!hasGpsFix) {
            hasGpsFix = true
            runOnUiThread {
              hud.gpsStatus = HudView.GpsStatus.ACTIVE
              hud.speedKmh = (speed * 3.6).toFloat()
              hud.invalidate()
            }
          }
        }
        if (recording.get()) {
          write("gps", """{"lat":${l.latitude},"lon":${l.longitude},"speed":${l.speed},"acc":${l.accuracy}}""")
        }
      }

      override fun onProviderDisabled(provider: String) {
        if (provider == LocationManager.GPS_PROVIDER) {
          hasGpsFix = false
          speed = 0.0
          runOnUiThread {
            hud.gpsStatus = if (hasLocationPermission()) HudView.GpsStatus.NO_FIX else HudView.GpsStatus.DENIED
            hud.speedKmh = 0f
            hud.invalidate()
          }
        }
      }
    }
    try {
      lm.requestLocationUpdates(LocationManager.GPS_PROVIDER, 500L, 0f, listener)
      locationListener = listener
    } catch (e: Exception) {
      Log.e(TAG, "gps", e)
      hasGpsFix = false
      hud.gpsStatus = HudView.GpsStatus.NO_FIX
      hud.invalidate()
    }
  }

  private fun stopLocationUpdates() {
    val listener = locationListener ?: return
    locationListener = null
    try {
      locationManager?.removeUpdates(listener)
    } catch (e: SecurityException) {
      Log.e(TAG, "removeUpdates", e)
    }
  }

  private fun loadModel() {
    if (modelLoading || modelReady || destroyed || executor.isShutdown) return
    modelLoading = true
    modelErrorOverlay.visibility = View.GONE
    hud.modelStatus = HudView.ModelStatus.LOADING
    hud.info = "Caricamento modello…"
    hud.invalidate()
    updateRecButtonState()

    executor.execute {
      try {
        val bytes = assets.open("driving_supercombo.onnx").readBytes()
        val loaded = DrivingModel(bytes)
        val shouldKeep = synchronized(modelLock) {
          if (destroyed) {
            false
          } else {
            model?.close()
            model = loaded
            true
          }
        }
        if (!shouldKeep) {
          loaded.close()
          return@execute
        }
        runOnUiThread {
          if (destroyed || isFinishing) return@runOnUiThread
          modelLoading = false
          modelReady = true
          modelErrorOverlay.visibility = View.GONE
          hud.modelStatus = HudView.ModelStatus.READY
          hud.info = "Modello pronto"
          hud.invalidate()
          updateRecButtonState()
        }
      } catch (e: Exception) {
        Log.e(TAG, "modello", e)
        runOnUiThread {
          if (destroyed || isFinishing) return@runOnUiThread
          modelLoading = false
          modelReady = false
          hud.modelStatus = HudView.ModelStatus.ERROR
          hud.info = "Modello non disponibile"
          hud.invalidate()
          modelErrorOverlay.visibility = View.VISIBLE
          updateRecButtonState()
        }
      }
    }
  }

  private fun startCamera() {
    val providerF = ProcessCameraProvider.getInstance(this)
    providerF.addListener({
      if (destroyed || isFinishing) return@addListener
      try {
        val provider = providerF.get()
        val pv = Preview.Builder().build().also { it.setSurfaceProvider(preview.surfaceProvider) }
        val analysis = ImageAnalysis.Builder()
          .setTargetResolution(Size(1280, 720))
          .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
          .build()
        analysis.setAnalyzer(executor) { img ->
          try {
            val out = synchronized(modelLock) {
              val m = model ?: return@synchronized null
              if (converter == null) {
                val k = Geometry.intrinsicsFromFov(img.width, img.height, HFOV_DEG)
                converter = FrameConverter(Geometry.warpMatrix(k), img.width, img.height)
              }
              converter!!.convert(img, img.imageInfo.rotationDegrees == 180, frame6)
              m.step(frame6)
            }
            if (out != null) {
              val currentSpeed = speed
              val curv = Geometry.curvature(out.action0, currentSpeed)
              val steer = Geometry.steerWheelDeg(curv)
              frames++
              runOnUiThread {
                if (destroyed || isFinishing) return@runOnUiThread
                hud.steerDeg = steer.toFloat()
                hud.accel = out.action1
                hud.speedKmh = (currentSpeed * 3.6).toFloat()
                hud.info = "${out.ms} ms/frame"
                hud.invalidate()
              }
              if (recording.get()) {
                write("cmd", """{"steer_deg":$steer,"accel":${out.action1},"curv":$curv,"ms":${out.ms}}""")
              }
            }
          } catch (e: Exception) {
            Log.e(TAG, "frame", e)
          } finally {
            img.close()
          }
        }
        provider.unbindAll()
        provider.bindToLifecycle(this, CameraSelector.DEFAULT_BACK_CAMERA, pv, analysis)
        cameraActive = true
        updateRecButtonState()
      } catch (e: Exception) {
        Log.e(TAG, "camera", e)
        cameraStarted = false
        cameraActive = false
        hud.info = "Fotocamera non disponibile"
        hud.invalidate()
        updateRecButtonState()
      }
    }, ContextCompat.getMainExecutor(this))
  }

  private fun updateRecButtonState() {
    val enabled = canEnableRecordButton(cameraActive, modelReady, recording.get())
    recBtn.isEnabled = enabled
    recBtn.alpha = if (enabled) 1f else DISABLED_ALPHA
  }

  private fun write(type: String, json: String): Boolean {
    val t = (SystemClock.elapsedRealtime() - t0) / 1000.0
    return try {
      synchronized(this) {
        log?.write("""{"t":$t,"type":"$type","d":$json}""" + "\n")
      }
      true
    } catch (e: IOException) {
      Log.e(TAG, "write log", e)
      if (recording.compareAndSet(true, false)) {
        closeLogSafely()
        runOnUiThread {
          if (!destroyed && !isFinishing) {
            recBtn.text = "REC"
            updateRecButtonState()
            Toast.makeText(this, "Errore durante la registrazione", Toast.LENGTH_SHORT).show()
          }
        }
      }
      false
    }
  }

  private fun closeLogSafely() {
    synchronized(this) {
      val writer = log ?: return
      log = null
      try {
        writer.flush()
      } catch (e: IOException) {
        Log.e(TAG, "flush log", e)
      } finally {
        try {
          writer.close()
        } catch (e: IOException) {
          Log.e(TAG, "close log", e)
        }
      }
    }
  }

  private fun toggleRec() {
    if (!recording.get()) {
      if (!canStartRecording(cameraActive, modelReady)) return
      val dir = getExternalFilesDir(null)
      if (dir == null) {
        Toast.makeText(this, "Archiviazione esterna non disponibile", Toast.LENGTH_LONG).show()
        return
      }
      val fileName = "obs-${System.currentTimeMillis()}.jsonl"
      val f = File(dir, fileName)
      try {
        synchronized(this) {
          log = FileWriter(f)
        }
        t0 = SystemClock.elapsedRealtime()
        val ok = write("meta", """{"format":1,"device":"${android.os.Build.MODEL}","app":"android-0.1","hfov_deg":$HFOV_DEG}""")
        if (!ok) {
          closeLogSafely()
          Toast.makeText(this, "Impossibile avviare la registrazione", Toast.LENGTH_LONG).show()
          return
        }
        recording.set(true)
        recBtn.text = "STOP"
        updateRecButtonState()
        Toast.makeText(this, formatRecordingStartedMessage(f.name), Toast.LENGTH_SHORT).show()
      } catch (e: IOException) {
        Log.e(TAG, "open log", e)
        closeLogSafely()
        recording.set(false)
        recBtn.text = "REC"
        updateRecButtonState()
        Toast.makeText(this, "Impossibile avviare la registrazione", Toast.LENGTH_LONG).show()
      }
    } else {
      recording.set(false)
      recBtn.text = "REC"
      closeLogSafely()
      updateRecButtonState()
      Toast.makeText(this, RECORDING_STOPPED_MESSAGE, Toast.LENGTH_SHORT).show()
    }
  }

  override fun onDestroy() {
    destroyed = true
    stopLocationUpdates()
    recording.set(false)
    closeLogSafely()
    synchronized(modelLock) {
      model?.close()
      model = null
    }
    executor.shutdown()
    super.onDestroy()
  }

  companion object {
    const val TAG = "Observer"
    const val HFOV_DEG = 70.0 // stima: da sostituire con la calibrazione reale
    private const val REQ_PERMISSIONS = 1
    private const val REQ_LOCATION = 2
    private const val DISABLED_ALPHA = 0.45f
    const val MODEL_ERROR_MESSAGE = "Impossibile caricare il modello di guida. Riprova tra un momento."
    const val RECORDING_STOPPED_MESSAGE = "Registrazione salvata"

    internal fun canStartRecording(cameraActive: Boolean, modelReady: Boolean): Boolean =
      cameraActive && modelReady

    internal fun canEnableRecordButton(cameraActive: Boolean, modelReady: Boolean, isRecording: Boolean): Boolean =
      isRecording || canStartRecording(cameraActive, modelReady)

    internal fun formatRecordingStartedMessage(fileName: String): String =
      "Registrazione avviata ($fileName)"
  }
}
