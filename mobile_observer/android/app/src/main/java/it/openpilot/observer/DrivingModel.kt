package it.openpilot.observer

import ai.onnxruntime.OnnxJavaType
import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer

/** Esegue driving_supercombo.onnx (openpilot 1.0). Solo osservazione: l'output non va mai al veicolo. */
class DrivingModel(modelBytes: ByteArray, lhdTrafficRight: Boolean = true) {
  data class Output(
    val action0: Float,
    val action1: Float,
    val laneProb: FloatArray,
    val ms: Long,
    val lead: LeadFollow.RawLead,
  )

  private val env = OrtEnvironment.getEnvironment()
  private val session: OrtSession = env.createSession(
    modelBytes,
    OrtSession.SessionOptions().apply { setIntraOpNumThreads(4) },
  )
  private val traffic = floatArrayOf(if (lhdTrafficRight) 1f else 0f, if (lhdTrafficRight) 0f else 1f)

  private val imgShape = longArrayOf(2, 6, 128, 256)
  private val stateImgShape = longArrayOf(2, 5, 6, 128, 256)
  private val stateDesireShape = longArrayOf(132, 1, 8)
  private val stateFeatShape = longArrayOf(128, 1, 512)

  private val imgBuf = ByteBuffer.allocateDirect(2 * 6 * 128 * 256)
  private var prev: OrtSession.Result? = null
  private var stateImg = zerosU8(stateImgShape)
  private var stateDesire = zerosF32(stateDesireShape)
  private var stateFeat = zerosF32(stateFeatShape)

  private fun zerosU8(shape: LongArray) =
    OnnxTensor.createTensor(env, ByteBuffer.allocateDirect(shape.reduce { a, b -> a * b }.toInt()), shape, OnnxJavaType.UINT8)

  private fun zerosF32(shape: LongArray): OnnxTensor {
    val n = shape.reduce { a, b -> a * b }.toInt()
    return OnnxTensor.createTensor(env, ByteBuffer.allocateDirect(n * 4).order(ByteOrder.nativeOrder()).asFloatBuffer(), shape)
  }

  /**
   * road e wide: 6*128*256 byte ciascuno. Come in modeld.py la camera e' una sola, ma la seconda immagine
   * ha un warp diverso (geometria "wide", Geometry.warpMatrixWide), non e' la copia della prima.
   */
  fun step(road: ByteArray, wide: ByteArray, actionT: Float = 0.35f): Output {
    val t0 = System.nanoTime()
    imgBuf.clear(); imgBuf.put(road); imgBuf.put(wide); imgBuf.rewind()
    val inputs = HashMap<String, OnnxTensor>()
    val tmp = ArrayList<OnnxTensor>()
    fun add(name: String, t: OnnxTensor, own: Boolean = true) { inputs[name] = t; if (own) tmp.add(t) }
    add("new_img", OnnxTensor.createTensor(env, imgBuf, imgShape, OnnxJavaType.UINT8))
    add("desire", OnnxTensor.createTensor(env, FloatBuffer.wrap(FloatArray(8)), longArrayOf(8)))
    add("traffic_convention", OnnxTensor.createTensor(env, FloatBuffer.wrap(traffic), longArrayOf(1, 2)))
    add("action_t", OnnxTensor.createTensor(env, FloatBuffer.wrap(floatArrayOf(actionT, actionT)), longArrayOf(1, 2)))
    add("state_img_q", stateImg, false)
    add("state_desire_q", stateDesire, false)
    add("state_feat_q", stateFeat, false)

    val res = session.run(inputs)
    tmp.forEach { it.close() }
    val flat = (res.get("outputs").get() as OnnxTensor).floatBuffer
    val a0 = flat.get(ACTION_START); val a1 = flat.get(ACTION_START + 1)
    val lane = FloatArray(8) { flat.get(LANE_PROB_START + it) }
    // auto davanti: selezione 0, tempo 0 (x, v) + logit di probabilita' + velocita' del piano (stima del modello)
    val lead = LeadFollow.RawLead(
      x0 = flat.get(LeadFollow.LEAD_START),
      v0 = flat.get(LeadFollow.LEAD_START + 2),
      probLogit = flat.get(LeadFollow.LEAD_PROB_START),
      modelVEgo = flat.get(LeadFollow.PLAN_START + 3),
    )
    // gli stati nuovi vivono nel risultato; chiudo il precedente solo dopo averli sostituiti
    val old = prev
    stateImg = res.get("next_state_img_q").get() as OnnxTensor
    stateDesire = res.get("next_state_desire_q").get() as OnnxTensor
    stateFeat = res.get("next_state_feat_q").get() as OnnxTensor
    prev = res
    old?.close()
    return Output(a0, a1, lane, (System.nanoTime() - t0) / 1_000_000, lead)
  }

  fun close() { prev?.close(); session.close() }

  companion object {
    const val ACTION_START = 2062      // slice 'action' di 'outputs' [1,2580]
    const val LANE_PROB_START = 528
  }
}
