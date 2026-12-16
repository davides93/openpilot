# Mobile Observer: piano

**Scopo**: guida simulata (shadow mode). L'app guarda la strada con la camera del telefono, esegue il modello openpilot e mostra a video, in tempo reale, i comandi che darebbe: angolo volante, accelerazione/frenata, fase (mantieni, accelera, frena, stop). Registra anche video, GPS e IMU (opzionalmente OBD-II) per confrontare i comandi simulati con la guida umana reale sulle strade italiane. **Solo osservazione: nessun controllo del veicolo, nessuna scrittura sul bus CAN.**

## Piattaforma
- M0-M2: core Python offline + PWA di acquisizione (verificabile in CI con Chromium e camera finta).
- M3: app nativa Android (CameraX/Camera2 per le intrinseche, ONNX Runtime Mobile, servizio foreground, BLE).
- Flutter scartato: camera, inferenza e BLE passano comunque da codice nativo.

## Comandi simulati
`mobile_observer/core/shadow_commands.py` replica `get_action_from_model` (plan -> curvatura e accelerazione desiderate, con lo stesso smoothing e la stessa logica di stop) e converte la curvatura in angolo volante equivalente (modello cinematico, passo e rapporto sterzo configurabili: i valori Clio V sono stime da verificare). La PWA ha un HUD (volante, accelerazione, fase) alimentabile con `window.setCommand(...)`; `?demo` mostra dati sintetici. I comandi sono registrati come eventi `cmd` e non vengono mai inviati al veicolo. Le curvature sono in convenzione openpilot (+ = sinistra).

## Fatti dal repo
- Il modello lavora su frame virtuali 512x256 YUV (focale 910 road, 455 wide): `openpilot/common/transformations/model.py`. Il telefono fornisce solo intrinseche e calibrazione a `get_warp_matrix`.
- Il runtime attuale è tinygrad compilato per hardware comma, non portabile: serve ONNX Runtime/TFLite. `driving_supercombo.onnx` (~70 MB) e `dmonitoring_model.onnx` sono puntatori git-LFS non scaricati in questo fork.
- Per l'Italia: `traffic_convention` guida a destra, `desire` a zero.
- Con una sola camera il frame road viene duplicato per l'ingresso wide.

## Calibrazione
Disattivare zoom digitale ed EIS. Intrinseche da Camera2 o da scacchiera OpenCV. Estrinseche (pitch/yaw) stimate online come calibrationd; senza di esse le metriche laterali non valgono. Camera principale del telefono (~70-80° HFOV) più larga della narrow comma: registrare a 1080p o più.

## Metriche (offline)
Confidenza e incertezza del plan; deviazione traiettoria prevista a 1/2/4 s vs traiettoria reale da GPS+IMU; curvatura prevista vs yaw-rate/v; velocità plan vs GPS/OBD; stabilità del lead; falsi positivi di frenata prevista. Aggregazione per geocella, tipo di strada (OSM) e condizioni.

## Renault Clio V
Upstream openpilot/opendbc non supporta Renault, e la Clio V non ha un'interfaccia LKA/ACC documentata. Percorsi, dal più semplice:
1. **OBD-II con ELM327 BLE** (OBDLink o vLinker; i cloni v1.5 sono inaffidabili): PID standard mode 01 (velocità 0x0D, giri 0x0C, acceleratore) a 5-10 Hz. Solo lettura, con whitelist mode 01/22.
2. **UDS Renault** (angolo sterzo, freno): DID proprietari, da ricavare dalla community; il gateway filtra la diagnostica.
3. **Sniffing CAN passivo** con panda in modalità silenziosa e cabana, per costruire un DBC Renault: ricerca, richiede accesso ai cablaggi.
Il controllo attivo è fuori scope: manca un safety model panda per Renault e una modifica non omologata di sterzo/freno crea problemi di Codice della Strada e assicurativi. Non verificato: quali DID/PID rispondono sulla Clio V reale, da testare in M3.

## Milestone
- **M0** (questo PR): spec log, core Python (warp, log, metriche, comandi simulati), PWA con HUD, test.
- **M1**: inferenza ONNX (runner con stati ricorrenti, `git lfs pull` dei pesi) che alimenta l'HUD dal vivo, più overlay del path sul video.
- **M2**: calibrazione, report HTML per tratta.
- **M3**: app Android nativa + OBD BLE.
- **M4**: dashcam esterna (WiFi/RTSP; il Bluetooth non regge il video), DID Renault, DBC sperimentale.

## Rischi, licenza, privacy
- Prestazioni su mobile del modello da ~70 MB (provare FP16/INT8); I/O del modello cambia spesso upstream: fissare una versione.
- Codice openpilot MIT; verificare la licenza dei pesi prima di distribuirli in uno store (meglio scaricarli al primo avvio con hash fissato).
- Video e GPS sono dati personali (volti, targhe). Uso personale: rischio basso. Per condivisione di dataset: blur, base giuridica, upload solo opt-in.
