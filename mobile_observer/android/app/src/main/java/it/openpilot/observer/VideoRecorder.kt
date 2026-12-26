package it.openpilot.observer

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.media.MediaMuxer
import androidx.camera.core.ImageProxy
import java.io.File
import java.nio.ByteBuffer

/**
 * Salva in MP4 gli stessi frame che vede il modello (stessa risoluzione, stessi timestamp), cosi' il video e il log
 * si allineano frame per frame. Il file resta sul telefono (cartella dell'app) finche' non lo condividi.
 *
 * Usa un codificatore hardware e non blocca mai l'analisi: se il codificatore e' occupato il frame video viene
 * scartato e contato in [dropped]. Tutte le chiamate devono arrivare dallo stesso thread (quello dell'analisi).
 */
class VideoRecorder(val file: File, private val width: Int, private val height: Int, rotationDegrees: Int) {
  private val codec: MediaCodec = MediaCodec.createEncoderByType(MIME)
  private val muxer = MediaMuxer(file.absolutePath, MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4)
  private val info = MediaCodec.BufferInfo()
  private var track = -1
  private var muxerStarted = false
  private var firstTsNs = -1L
  private var lastPtsUs = -1L
  private var finished = false

  var dropped = 0
    private set
  var encoded = 0
    private set

  val firstFrameNs: Long get() = firstTsNs

  init {
    val fmt = MediaFormat.createVideoFormat(MIME, width, height).apply {
      setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420Flexible)
      setInteger(MediaFormat.KEY_BIT_RATE, BIT_RATE)
      setInteger(MediaFormat.KEY_FRAME_RATE, FRAME_RATE_HINT)
      setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 1)
    }
    codec.configure(fmt, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
    muxer.setOrientationHint(rotationDegrees)
    codec.start()
  }

  /** Codifica un frame. Ritorna il tempo speso in ms (0 se il frame e' stato scartato). */
  fun encode(img: ImageProxy): Double {
    if (finished) return 0.0
    val t0 = System.nanoTime()
    val index = codec.dequeueInputBuffer(0)
    if (index < 0) {
      dropped++
      drain()
      return 0.0
    }
    val image = codec.getInputImage(index)
    if (image == null) {
      codec.queueInputBuffer(index, 0, 0, 0, 0)
      dropped++
      return 0.0
    }
    val ts = img.imageInfo.timestamp
    if (firstTsNs < 0) firstTsNs = ts
    var ptsUs = (ts - firstTsNs) / 1000
    if (ptsUs <= lastPtsUs) ptsUs = lastPtsUs + 1
    lastPtsUs = ptsUs

    val src = img.planes
    val dst = image.planes
    PlaneCopy.copyPlane(src[0].buffer, src[0].rowStride, src[0].pixelStride, dst[0].buffer, dst[0].rowStride, dst[0].pixelStride, width, height)
    PlaneCopy.copyPlane(src[1].buffer, src[1].rowStride, src[1].pixelStride, dst[1].buffer, dst[1].rowStride, dst[1].pixelStride, width / 2, height / 2)
    PlaneCopy.copyPlane(src[2].buffer, src[2].rowStride, src[2].pixelStride, dst[2].buffer, dst[2].rowStride, dst[2].pixelStride, width / 2, height / 2)
    codec.queueInputBuffer(index, 0, width * height * 3 / 2, ptsUs, 0)
    encoded++
    drain()
    return (System.nanoTime() - t0) / 1e6
  }

  /** Chiude il file (EOS, svuota il codificatore, chiude il muxer). Sicuro da chiamare piu' volte. */
  fun finish() {
    if (finished) return
    finished = true
    try {
      val index = codec.dequeueInputBuffer(FINISH_TIMEOUT_US)
      if (index >= 0) codec.queueInputBuffer(index, 0, 0, lastPtsUs + 1, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
      var tries = 0
      var eos = false
      while (!eos && tries < 200) {
        eos = drain(FINISH_TIMEOUT_US)
        tries++
      }
    } catch (_: Exception) {
      // il file potrebbe essere incompleto: lo si vede dalla dimensione
    } finally {
      try { codec.stop() } catch (_: Exception) {}
      codec.release()
      try { if (muxerStarted) muxer.stop() } catch (_: Exception) {}
      try { muxer.release() } catch (_: Exception) {}
    }
  }

  /** Scrive nel file i frame gia' codificati. Ritorna true quando arriva la fine del flusso. */
  private fun drain(timeoutUs: Long = 0): Boolean {
    while (true) {
      val out = codec.dequeueOutputBuffer(info, timeoutUs)
      when {
        out == MediaCodec.INFO_TRY_AGAIN_LATER -> return false
        out == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> {
          track = muxer.addTrack(codec.outputFormat)
          muxer.start()
          muxerStarted = true
        }
        out >= 0 -> {
          val buf = codec.getOutputBuffer(out)
          val config = info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0
          if (buf != null && info.size > 0 && muxerStarted && !config) {
            buf.position(info.offset)
            buf.limit(info.offset + info.size)
            muxer.writeSampleData(track, buf, info)
          }
          codec.releaseOutputBuffer(out, false)
          if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) return true
        }
      }
    }
  }

  companion object {
    const val MIME = "video/avc"
    const val BIT_RATE = 3_000_000
    const val FRAME_RATE_HINT = 15
    private const val FINISH_TIMEOUT_US = 20_000L
  }
}
