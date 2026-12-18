# Immagine interna: PWA di acquisizione di Mobile Observer (solo osservazione, nessun controllo del veicolo).
# La camera del telefono richiede HTTPS: mettere un reverse proxy TLS davanti, oppure usare localhost.
FROM nginxinc/nginx-unprivileged:1.27-alpine
COPY mobile_observer/web/ /usr/share/nginx/html/
EXPOSE 8080
