# Immagine interna: PWA di acquisizione di Mobile Observer (solo osservazione, nessun controllo del veicolo).
# La camera del telefono richiede HTTPS: mettere un reverse proxy TLS davanti, oppure usare localhost.
FROM nginxinc/nginx-unprivileged:1.27-alpine@sha256:65e3e85dbaed8ba248841d9d58a899b6197106c23cb0ff1a132b7bfe0547e4c0
COPY mobile_observer/web/ /usr/share/nginx/html/
EXPOSE 8080
