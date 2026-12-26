package it.openpilot.observer

/**
 * Geometria usata solo per convertire la curvatura in angolo volante mostrato.
 * Clio V: passo 2,58-2,59 m (carwow.co.uk: 2,58 m; renault.fr per la nuova Clio: 2,59 m).
 * Rapporto di sterzo 14,5: STIMATO, nessuna fonte pubblica trovata. L'HUD lo dichiara con "stima".
 * Per misurarlo: giri di volante da fine corsa a fine corsa N, angolo medio delle ruote ~35 gradi
 * -> rapporto = (N * 360 / 2) / 35.
 */
object VehicleProfile {
  const val WHEELBASE_M = 2.583
  const val STEER_RATIO = 14.5
  const val STEER_RATIO_IS_ESTIMATE = true
}
