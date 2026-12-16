# Mobile Observer (prototipo M0)

Guida simulata: mostra a video i comandi (volante, accelerazione, frenata) che openpilot darebbe guardando la strada dal telefono, e registra video, GPS e IMU. **Solo osservazione, nessun controllo del veicolo.**

- `web/index.html`: PWA di acquisizione (apri da Chrome Android via HTTPS; salva `.jsonl` + `.webm`).
- `core/`: log JSONL, matrice di warp per camere di telefono, metriche.
- Test: `python -m pytest mobile_observer/tests` (il test web richiede `playwright` per Python).

Piano completo: `docs/mobile_observer/PIANO.md`. Formato log: `docs/mobile_observer/LOG_FORMAT.md`.
