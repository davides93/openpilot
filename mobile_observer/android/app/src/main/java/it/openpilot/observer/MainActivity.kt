package it.openpilot.observer

import android.Manifest
import android.annotation.SuppressLint
import android.content.pm.PackageManager
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Bundle
import android.os.SystemClock
import android.util.Log
import android.util.Size
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.FrameLayout
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import java.io.File
import java.io.FileWriter
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

class MainActivity : AppCompatActivity() {
  private lateinit var preview: PreviewView
  private lateinit var hud: HudView
  private lateinit var recBtn: Button
  private val executor = Executors.newSingleThreadExecutor()
  private var model: DrivingModel? = null
  private var converter: FrameConverter? = null
  private val frame6 = ByteArray(FrameConverter.OUT)
  @Volatile private var speed = 0.0
  private var log: FileWriter? = null
  private val recording = AtomicBoolean(false)
  private var t0 = 0L
  private var frames = 0

  override fun onCreate(savedInstanceState: Bundle?) {
    super.onCreate(savedInstanceState)
    window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    preview = PreviewView(this)
    hud = HudView(this)
    recBtn = Button(this).apply { text = "REC"; setOnClickListener { toggleRec() } }
    val root = FrameLayout(this)
    root.addView(preview)
    root.addView(hud)
    root.addView(recBtn, FrameLayout.LayoutParams(-2, -2, Gravity.TOP or Gravity.END))
    setContentView(root)
    val need = arrayOf(Manifest.permission.CAMERA, Manifest.permission.ACCESS_FINE_LOCATION)
    if (need.all { ContextCompat.checkSelfPermission(this, it) == PackageManager.PERMISSION_GRANTED }) start()
    else ActivityCompat.requestPermissions(this, need, 1)
  }

  override fun onRequestPermissionsResult(code: Int, perms: Array<out String>, res: IntArray) {
    super.onRequestPermissionsResult(code, perms, res)
    if (res.isNotEmpty() && res[0] == PackageManager.PERMISSION_GRANTED) start()
    else Toast.makeText(this, "Serve il permesso camera", Toast.LENGTH_LONG).show()
  }

  @SuppressLint("MissingPermission")
  private fun start() {
    val lm = getSystemService(LOCATION_SERVICE) as LocationManager
    if (ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED) {
      lm.requestLocationUpdates(LocationManager.GPS_PROVIDER, 500, 0f, object : LocationListener {
        override fun onLocationChanged(l: Location) {
          if (l.hasSpeed()) speed = l.speed.toDouble()
          if (recording.get()) write("gps", """{"lat":${l.latitude},"lon":${l.longitude},"speed":${l.speed},"acc":${l.accuracy}}""")
        }
      })
    }
    executor.execute {
      try {
        val bytes = assets.open("driving_supercombo.onnx").readBytes()
        model = DrivingModel(bytes)
        runOnUiThread { hud.info = "modello pronto" }
      } catch (e: Exception) {
        Log.e(TAG, "modello", e)
        runOnUiThread { hud.info = "modello NON caricato: ${e.message}"; hud.invalidate() }
      }
    }
    val providerF = ProcessCameraProvider.getInstance(this)
    providerF.addListener({
      val provider = providerF.get()
      val pv = Preview.Builder().build().also { it.setSurfaceProvider(preview.surfaceProvider) }
      val analysis = ImageAnalysis.Builder()
        .setTargetResolution(Size(1280, 720))
        .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
        .build()
      analysis.setAnalyzer(executor) { img ->
        try {
          val m = model
          if (m != null) {
            if (converter == null) {
              val k = Geometry.intrinsicsFromFov(img.width, img.height, HFOV_DEG)
              converter = FrameConverter(Geometry.warpMatrix(k), img.width, img.height)
            }
            converter!!.convert(img, img.imageInfo.rotationDegrees == 180, frame6)
            val out = m.step(frame6)
            val curv = Geometry.curvature(out.action0, speed)
            val steer = Geometry.steerWheelDeg(curv)
            frames++
            runOnUiThread {
              hud.steerDeg = steer.toFloat(); hud.accel = out.action1; hud.speedKmh = (speed * 3.6).toFloat()
              hud.info = "${out.ms} ms/frame"; hud.invalidate()
            }
            if (recording.get()) write("cmd", """{"steer_deg":$steer,"accel":${out.action1},"curv":$curv,"ms":${out.ms}}""")
          }
        } catch (e: Exception) {
          Log.e(TAG, "frame", e)
        } finally { img.close() }
      }
      provider.unbindAll()
      provider.bindToLifecycle(this, CameraSelector.DEFAULT_BACK_CAMERA, pv, analysis)
    }, ContextCompat.getMainExecutor(this))
  }

  private fun write(type: String, json: String) {
    val t = (SystemClock.elapsedRealtime() - t0) / 1000.0
    synchronized(this) { log?.write("""{"t":$t,"type":"$type","d":$json}""" + "\n") }
  }

  private fun toggleRec() {
    if (!recording.get()) {
      val f = File(getExternalFilesDir(null), "obs-${System.currentTimeMillis()}.jsonl")
      log = FileWriter(f); t0 = SystemClock.elapsedRealtime()
      write("meta", """{"format":1,"device":"${android.os.Build.MODEL}","app":"android-0.1","hfov_deg":$HFOV_DEG}""")
      recording.set(true); recBtn.text = "STOP"
      Toast.makeText(this, f.absolutePath, Toast.LENGTH_LONG).show()
    } else {
      recording.set(false); recBtn.text = "REC"
      synchronized(this) { log?.close(); log = null }
    }
  }

  override fun onDestroy() { super.onDestroy(); model?.close(); executor.shutdown() }

  companion object {
    const val TAG = "Observer"
    const val HFOV_DEG = 70.0 // stima: da sostituire con la calibrazione reale
  }
}
