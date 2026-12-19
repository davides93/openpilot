# Formato log Mobile Observer (v1)

File `.jsonl`, una riga per evento: `{"t": secondi dall'avvio (monotoni), "type": ..., "d": {...}}`.
Il primo evento è sempre `meta`. Il video è un file separato con lo stesso prefisso (`obs-<id>.webm`).

| type | campi `d` |
|---|---|
| meta | format, ua, width, height, fps, (intrinseche/calibrazione quando note) |
| gps | lat, lon, speed (m/s), heading, acc, ts (epoch ms) |
| imu | ax, ay, az (m/s², con gravità), gx, gy, gz (deg/s) |
| frame | idx, t del frame (per sincronizzare il video) |
| obd | pid, value (solo query mode 01, sola lettura) |
| cmd | steer_deg (volante equivalente, + = sinistra), accel (m/s²), phase; comandi SIMULATI, mai inviati al veicolo |
| model | output del modello (plan, lane lines, lead, meta) |

Mappatura prevista verso cereal: gps -> gpsLocationExternal, imu -> accelerometer/gyroscope, model -> modelV2, obd -> carState.
