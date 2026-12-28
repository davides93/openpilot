package it.openpilot.observer

import android.Manifest
import android.annotation.SuppressLint
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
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
  private var converterWide: FrameConverter? = null
  private val frame6 = ByteArray(FrameConverter.OUT)
  private val frameWide = ByteArray(FrameConverter.OUT)

  // stato della guida simulata (toccato solo dal thread di analisi)
  private val leadTracker = LeadFollow.Tracker()
  private var smoothedAccel = 0.0
  private var lastFrameNs = 0L
  private var periodMs = 0.0
  private var framesSeen = 0
  private var lastFlushMs = 0L

  // video MP4 degli stessi frame del modello (solo sul telefono): `video` si tocca solo dal thread di analisi
  @Volatile private var videoFile: File? = null
  @Volatile private var videoFailed = false
  @Volatile private var recordingName: String? = null
  private var video: VideoRecorder? = null
  private var videoStartLogged = false

  private var fov = CameraSpecs.Fov(CameraSpecs.DEFAULT_HFOV_DEG, "stimato")
  private var sensorManager: SensorManager? = null
  private lateinit var shareBtn: Button
  private lateinit var historyBtn: Button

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
    sensorManager = getSystemService(SENSOR_SERVICE) as? SensorManager
    fov = CameraSpecs.backCameraFov(this)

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
    shareBtn = Button(this).apply {
      text = "Condividi"
      visibility = View.GONE
      setOnClickListener { shareLatestRecording() }
    }
    historyBtn = Button(this).apply {
      text = "Storico"
      setOnClickListener {
        if (recording.get()) {
          Toast.makeText(this@MainActivity, "Ferma la registrazione prima di aprire lo storico", Toast.LENGTH_SHORT).show()
        } else {
          startActivity(Intent(this@MainActivity, RecordingsActivity::class.java))
        }
      }
    }
    topControls = LinearLayout(this).apply {
      orientation = LinearLayout.VERTICAL
      gravity = Gravity.END
      addView(recBtn, LinearLayout.LayoutParams(-2, -2))
      addView(shareBtn, LinearLayout.LayoutParams(-2, -2).apply { topMargin = (6 * dp).toInt() })
      addView(historyBtn, LinearLayout.LayoutParams(-2, -2).apply { topMargin = (6 * dp).toInt() })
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
    updateShareButton()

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
    updateShareButton()
    if (initialPermissionHandled || hasCameraPermission()) {
      initialPermissionHandled = true
      syncStateForPermissions()
    }
  }

  override fun onStart() {
    super.onStart()
    DownloadCopier.sync(this) // recupera le copie in Download mancate (app chiusa di colpo, spazio finito, vecchie versioni)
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
            val nowNs = SystemClock.elapsedRealtimeNanos()
            val frameT0 = System.nanoTime()
            val out = synchronized(modelLock) {
              val m = model ?: return@synchronized null
              if (converter == null) {
                val k = Geometry.intrinsicsFromFov(img.width, img.height, fov.hfovDeg)
                converter = FrameConverter(Geometry.warpMatrix(k), img.width, img.height)
                converterWide = FrameConverter(Geometry.warpMatrixWide(k), img.width, img.height)
              }
              val flipped = img.imageInfo.rotationDegrees == 180
              converter!!.convert(img, flipped, frame6)
              converterWide!!.convert(img, flipped, frameWide)
              m.step(frame6, frameWide)
            }
            if (out != null) {
              val totalMs = (System.nanoTime() - frameT0) / 1_000_000
              // frequenza reale: tempo tra un frame elaborato e il successivo (non solo l'inferenza)
              val dtS = if (lastFrameNs > 0L) ((nowNs - lastFrameNs) / 1e9).coerceIn(0.01, 0.5) else 0.1
              lastFrameNs = nowNs
              periodMs = if (periodMs == 0.0) dtS * 1000 else 0.9 * periodMs + 0.1 * dtS * 1000
              framesSeen++
              val hz = 1000.0 / periodMs

              val currentSpeed = speed
              val gps = hasGpsFix
              val curv = Geometry.curvature(out.action0, currentSpeed)
              val steer = Geometry.steerWheelDeg(curv)

              // frenata: minimo tra accelerazione del modello e quella per l'auto davanti (come longitudinal_planner).
              // Senza GPS la velocita' e' ignota: la regola dell'auto davanti resta spenta.
              val rawLead = if (gps) LeadFollow.leadFromRaw(out.lead, currentSpeed) else null
              val lead = leadTracker.update(rawLead)
              val modelAccel = out.action1.toDouble()
              val (aCombined, fromLead) = LeadFollow.combine(modelAccel, lead, currentSpeed)
              smoothedAccel = if (framesSeen == 1) aCombined else LeadFollow.smooth(aCombined, smoothedAccel, dtS)
              val stop = LeadFollow.shouldStop(currentSpeed, aCombined)

              val notes = ArrayList<String>()
              if (framesSeen >= MIN_FRAMES_FOR_RATE_CHECK && hz < MIN_OK_HZ) {
                notes.add("%.0f Hz invece di 20: risultato degradato".format(hz))
              }
              if (fov.source == "stimato") notes.add("campo visivo stimato")
              if (!gps) notes.add("senza GPS: frenata su auto davanti spenta")
              val info = "%.0f Hz · %d ms/frame".format(hz, totalMs) +
                (if (lead != null) " · auto davanti %.0f m".format(lead.dRel) else "")

              // video: stessi frame del modello; mai bloccante (se il codificatore e' occupato il frame video si scarta)
              var videoMs = 0.0
              if (recording.get()) {
                val vf = videoFile
                if (video == null && vf != null && !videoFailed) {
                  try {
                    video = VideoRecorder(vf, img.width, img.height, img.imageInfo.rotationDegrees)
                    videoStartLogged = false
                    write("video", """{"file":"${vf.name}","w":${img.width},"h":${img.height},"rotation":${img.imageInfo.rotationDegrees}}""")
                  } catch (e: Exception) {
                    videoFailed = true
                    video = null
                    Log.e(TAG, "video", e)
                    write("video_error", """{"msg":"${e.javaClass.simpleName}"}""")
                  }
                }
                val vr = video
                if (vr != null) {
                  videoMs = vr.encode(img)
                  if (!videoStartLogged && vr.encoded > 0) {
                    videoStartLogged = true
                    write("video_start", """{"first_frame_ns":${vr.firstFrameNs}}""")
                  }
                }
              } else if (video != null) {
                video?.finish()
                video = null
              }

              frames++
              runOnUiThread {
                if (destroyed || isFinishing) return@runOnUiThread
                hud.steerDeg = steer.toFloat()
                hud.accel = smoothedAccel.toFloat()
                hud.stop = stop
                hud.phaseNote = if (fromLead) "auto davanti" else ""
                hud.speedKmh = (currentSpeed * 3.6).toFloat()
                hud.info = info
                hud.degradedText = if (notes.isEmpty()) null else notes.joinToString(" · ")
                hud.invalidate()
              }
              if (recording.get()) {
                write(
                  "cmd",
                  """{"steer_deg":$steer,"accel":$smoothedAccel,"accel_model":$modelAccel,"accel_raw_combined":$aCombined,"from_lead":$fromLead,"stop":$stop,"curv":$curv,"action0":${out.action0},"v_ego":$currentSpeed,"gps_fix":$gps,"hz":$hz,"ms":${out.ms},"ms_total":$totalMs,"video_ms":$videoMs,"video_dropped":${video?.dropped ?: 0},"frame_ns":${img.imageInfo.timestamp},"ts_ns":$nowNs,"lead_x":${out.lead.x0},"lead_v":${out.lead.v0},"lead_logit":${out.lead.probLogit},"model_v":${out.lead.modelVEgo},"lead_used":${lead != null},"lead_d":${lead?.dRel ?: -1.0},"lead_vabs":${lead?.vLead ?: -1.0}}""",
                )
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
        val now = SystemClock.elapsedRealtime()
        if (now - lastFlushMs > FLUSH_EVERY_MS) {
          log?.flush() // se il sistema chiude l'app di colpo si perdono al massimo pochi secondi
          lastFlushMs = now
        }
      }
      true
    } catch (e: IOException) {
      Log.e(TAG, "write log", e)
      if (recording.compareAndSet(true, false)) {
        closeLogSafely()
        finishRecordingAsync()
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

  private val sensorListener = object : SensorEventListener {
    override fun onSensorChanged(e: SensorEvent) {
      if (!recording.get()) return
      val type = if (e.sensor.type == Sensor.TYPE_GYROSCOPE) "gyro" else "accel"
      write(type, """{"x":${e.values[0]},"y":${e.values[1]},"z":${e.values[2]},"ts_ns":${e.timestamp}}""")
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {}
  }

  private fun startSensors() {
    val sm = sensorManager ?: return
    sm.getDefaultSensor(Sensor.TYPE_GYROSCOPE)?.let { sm.registerListener(sensorListener, it, SensorManager.SENSOR_DELAY_GAME) }
    sm.getDefaultSensor(Sensor.TYPE_ACCELEROMETER)?.let { sm.registerListener(sensorListener, it, SensorManager.SENSOR_DELAY_GAME) }
  }

  private fun stopSensors() {
    sensorManager?.unregisterListener(sensorListener)
  }

  private fun latestRecording(): Recordings.Recording? = Recordings.list(getExternalFilesDir(null)).firstOrNull()

  private fun updateShareButton() {
    shareBtn.visibility = if (latestRecording() != null) View.VISIBLE else View.GONE
  }

  /** Condivide l'ultima registrazione (.jsonl e, se c'e', il video). Lo storico completo e' in RecordingsActivity. */
  private fun shareLatestRecording() {
    val r = latestRecording()
    if (r == null) {
      Toast.makeText(this, "Nessuna registrazione da condividere", Toast.LENGTH_SHORT).show()
      return
    }
    ShareHelper.share(this, r.files, r.json.name)
  }

  /**
   * Chiude l'MP4 sul thread di analisi (lo stesso che lo scrive), cosi' il file e' sempre completo, poi copia la
   * registrazione in Download. Il log va chiuso prima di chiamarla.
   */
  private fun finishRecordingAsync() {
    if (executor.isShutdown) return
    val name = recordingName
    executor.execute {
      video?.finish()
      video = null
      if (name != null) {
        DownloadCopier.recordingClosed(name)
        DownloadCopier.sync(this)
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
      recordingName = fileName
      DownloadCopier.recordingStarted(fileName)
      videoFailed = false
      videoFile = File(dir, fileName.removeSuffix(".jsonl") + ".mp4")
      try {
        synchronized(this) {
          log = FileWriter(f)
        }
        t0 = SystemClock.elapsedRealtime()
        val ok = write(
          "meta",
          """{"format":2,"device":"${android.os.Build.MODEL}","app":"android-0.2","hfov_deg":${fov.hfovDeg},"hfov_source":"${fov.source}","wheelbase_m":${VehicleProfile.WHEELBASE_M},"steer_ratio":${VehicleProfile.STEER_RATIO},"steer_ratio_estimated":${VehicleProfile.STEER_RATIO_IS_ESTIMATE},"elapsed_ns0":${SystemClock.elapsedRealtimeNanos()},"pitch_deg":0,"yaw_deg":0,"calibration":"nessuna","lead_rule":"openpilot-safe-distance-approx","two_frames":"road+wide-warp"}""",
        )
        if (!ok) {
          closeLogSafely()
          DownloadCopier.recordingClosed(fileName)
          Toast.makeText(this, "Impossibile avviare la registrazione", Toast.LENGTH_LONG).show()
          return
        }
        recording.set(true)
        startSensors()
        recBtn.text = "STOP"
        updateRecButtonState()
        Toast.makeText(this, formatRecordingStartedMessage(f.name), Toast.LENGTH_SHORT).show()
      } catch (e: IOException) {
        Log.e(TAG, "open log", e)
        closeLogSafely()
        DownloadCopier.recordingClosed(fileName)
        recording.set(false)
        recBtn.text = "REC"
        updateRecButtonState()
        Toast.makeText(this, "Impossibile avviare la registrazione", Toast.LENGTH_LONG).show()
      }
    } else {
      recording.set(false)
      stopSensors()
      videoFile = null
      closeLogSafely()
      finishRecordingAsync()
      recBtn.text = "REC"
      updateRecButtonState()
      updateShareButton()
      Toast.makeText(this, RECORDING_STOPPED_MESSAGE, Toast.LENGTH_SHORT).show()
    }
  }

  override fun onDestroy() {
    destroyed = true
    stopLocationUpdates()
    stopSensors()
    recording.set(false)
    closeLogSafely()
    finishRecordingAsync()
    synchronized(modelLock) {
      model?.close()
      model = null
    }
    executor.shutdown()
    super.onDestroy()
  }

  companion object {
    const val TAG = "Observer"
    private const val MIN_OK_HZ = 17.0 // il modello e' addestrato a 20 Hz: sotto questa soglia l'HUD avvisa
    private const val MIN_FRAMES_FOR_RATE_CHECK = 15
    private const val FLUSH_EVERY_MS = 2000L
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
