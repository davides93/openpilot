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

**Limiti noti**: inferenza su CPU (il modello è pensato per 20 Hz: sotto i 17 Hz l'HUD mostra un avviso arancione "risultato degradato"), la velocità viene dal GPS, nessuna calibrazione di pitch e yaw, rapporto di sterzo della Clio V stimato (14,5, nessuna fonte pubblica; vedi `VehicleProfile.kt`). Il campo visivo orizzontale arriva da Camera2 (focale e sensore); se non è disponibile resta il valore stimato di 70° e l'HUD lo dice.

**Frenata sull'auto davanti** (`LeadFollow.kt`, copia di `core/lead_follow.py`): come in openpilot l'accelerazione finale è il minimo tra quella del modello e quella per l'auto davanti. Il lead viene dal modello (probabilità > 0,5, come `radard.py`) e vale solo dopo 3 frame consecutivi (filtro anti frenata fantasma, scelta dell'app). La distanza di sicurezza è quella di `long_mpc.py` (6 m + 1,45 s di distanza + frenata di confort 2,5 m/s²). **Non è l'MPC di openpilot** (non eseguibile su telefono): è un'approssimazione che chiude il divario in 4 s. Senza GPS la regola è spenta e l'HUD lo dice.

**Registrazione (formato 2)**: oltre a GPS e comandi salva giroscopio e accelerometro, uscite del modello sull'auto davanti, velocità usata, frequenza reale e timestamp dei frame, campo visivo e sorgente. Salva anche il video MP4 degli stessi frame che vede il modello (`obs-*.mp4`, stessa cartella; i `frame_ns` dei comandi sono allineati al video, vedi il record `video_start`). Codifica hardware e mai bloccante: se il codificatore è occupato il frame video viene scartato e contato in `video_dropped`; il costo è in `video_ms`. Il pulsante **Condividi** (visibile dopo una registrazione) invia l'ultimo `.jsonl` e il video all'app che scegli; i file restano sul telefono finché non li condividi. Il log viene scritto su disco ogni 2 s.

**Copia in Download**: quando fermi la registrazione, log e video vengono copiati da soli in `Download/OpenPilot Observer`, senza altri permessi (`DownloadCopier.kt`). Android cancella la cartella dell'app quando la disinstalli, la copia in Download invece resta. Se l'app si chiude di colpo o manca spazio, la copia riparte alla riapertura; lo **Storico** controlla in Download e dice per ogni registrazione se la copia c'è davvero. Una copia che cancelli da Download non viene rifatta. Serve Android 10 o successivo: su Android 8 e 9 le registrazioni restano solo nell'app e vanno condivise prima di disinstallarla. Ogni registrazione occupa quindi il doppio dello spazio (video a 3 Mbit/s: circa 1,3 GB all'ora, 2,7 GB con la copia) ed **Elimina** libera solo la parte nell'app. Dopo una chiusura improvvisa il log si recupera, il video può non aprirsi. Attenzione: la copia contiene il percorso GPS e la possono leggere anche le app con accesso a tutti i file, o un backup della cartella Download.

**Storico**: il pulsante **Storico** apre l'elenco di tutte le registrazioni salvate nell'app (anche quelle di build precedenti, senza video, se l'aggiornamento conserva i dati). Tocca una voce per condividere solo il JSON, JSON e video, oppure eliminarla (con conferma; la copia in Download resta). La condivisione parte solo da un'azione esplicita: i log contengono il percorso GPS.

**Firma dell'APK**: senza chiave ogni build è firmata con la chiave di debug del runner, diversa a ogni esecuzione, e per aggiornare l'app bisogna disinstallare la vecchia (cancellando le registrazioni in `Android/data`; restano le copie in Download). Per una firma stabile crea un keystore una volta (`keytool -genkeypair -v -storetype PKCS12 -keystore observer.p12 -alias <nome-distintivo> -keyalg RSA -keysize 2048 -validity 10000`) e aggiungi nei secrets del repository `OBSERVER_KEYSTORE_BASE64` (`base64 -w0 observer.p12`, su Mac `base64 -i observer.p12`), `OBSERVER_KEYSTORE_PASSWORD`, `OBSERVER_KEY_ALIAS`, `OBSERVER_KEY_PASSWORD`. Per l'alias usa un nome che non compare altrove: GitHub nasconde nei log ogni testo uguale a un secret. Non committare mai il keystore e tienine una copia di riserva: se lo perdi, le versioni nuove non si installano più sopra la vecchia. La prima build con la nuova chiave richiede comunque di disinstallare l'app una volta.

**APK dal telefono**: ogni push su master aggiorna la prerelease `dev-latest` (pagina Releases del repository, da aprire con Chrome sul telefono già connesso a GitHub). Il titolo riporta la versione. Il modello è già dentro l'APK: `driving_supercombo.onnx` tra gli artifact della CI serve solo alla build.

**Release**: un tag `observer-vX.Y.Z` pubblica una release con l'APK e l'immagine web su GHCR. L'app prende il nome `X.Y.Z` dal tag e, come `versionCode`, il numero dell'ultima build di `mobile-observer`, così si installa sopra le build di sviluppo già uscite e quelle successive si installano sopra la release. Senza chiave di firma nei secrets la release si ferma.

## Replay locale su iOS e Android

Apri la pagina web da Safari o Chrome in HTTPS. Da fermo carica il JSONL registrato su Android per riprodurre gli eventi cmd, oppure scegli un esempio sintetico di curva, rallentamento o rettilineo. Il riepilogo indica il picco di sterzo e l’accelerazione minima della traccia. La barra temporale mostra il comando precedente o coincidente con il tempo selezionato. Nessun caricamento in rete. Il browser non esegue inferenza sul video. La registrazione salva il formato offerto dal browser, MP4 oppure WebM.
