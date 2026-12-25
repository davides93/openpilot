# Mobile Observer (prototipo M0)

Guida simulata: mostra a video i comandi (volante, accelerazione, frenata) che openpilot darebbe guardando la strada dal telefono, e registra video, GPS e IMU. **Solo osservazione, nessun controllo del veicolo.**

- `web/index.html`: PWA per acquisizione e replay. Aprila via HTTPS e aggiungila alla schermata Home da Safari su iPhone o installala dal menu di Chrome su Android. Quando appare «Replay disponibile anche offline», puoi rivedere gli scenari e importare log JSONL senza connessione. I log restano sul dispositivo.
- `core/`: log JSONL, matrice di warp per camere di telefono, metriche.
- Test: `python -m pytest mobile_observer/tests` (il test web richiede `playwright` per Python).

Piano completo: `docs/mobile_observer/PIANO.md`. Formato log: `docs/mobile_observer/LOG_FORMAT.md`.

## App Android (guida simulata)
`android/`: Kotlin, CameraX + ONNX Runtime Android. Esegue `driving_supercombo.onnx` sul frame della camera posteriore e mostra l'HUD con volante, accelerazione/frenata e fase. Pulsante REC: salva un `.jsonl` (gps + cmd) in `Android/data/it.openpilot.observer/files/`.
Il modello (non committato) viene scaricato dalla CI con `python3 lfs.py pull` e inserito negli assets.

**APK**: la CI (`.github/workflows/mobile-observer.yml`) esegue i test del modello e dell'app e pubblica l'APK debug nella prerelease `dev-latest` di GitHub Releases. Installazione: abilita le origini sconosciute.

**Limiti noti**: FOV camera stimato a 70° (nessuna calibrazione), inferenza su CPU (il modello è pensato per 20 Hz: sotto questa frequenza i comandi sono meno fedeli), la velocità viene dal GPS, nessuna prova su telefono reale.

## Replay locale su iOS e Android

Apri la pagina web da Safari o Chrome in HTTPS. Da fermo carica il JSONL registrato su Android per riprodurre gli eventi cmd, oppure scegli un esempio sintetico di curva, rallentamento o rettilineo. Il riepilogo indica il picco di sterzo e l’accelerazione minima della traccia. La barra temporale mostra il comando precedente o coincidente con il tempo selezionato. Nessun caricamento in rete. Il browser non esegue inferenza sul video. La registrazione salva il formato offerto dal browser, MP4 oppure WebM.
