#!/bin/sh
# Läuft auf dem Container als App-Benutzer (von deploy.sh aufgerufen, kein root nötig).
# Legt Konfiguration/Ordner an, richtet systemd-User-Dienst, Caddy-Proxy und Backup-Cronjob ein.
set -eu
BASE=/srv/zeitapp
cd "$BASE"
mkdir -p data backups export
chmod 700 data backups

if [ ! -f config.env ]; then
  umask 077
  cp current/deploy/config.env.example config.env
fi
chmod 600 config.env

# Startpasswort für den ersten Admin (wirkt nur, solange es noch keinen Benutzer gibt – also beim
# ersten Start bzw. beim Update einer Datenbank aus der Zeit vor der Benutzerverwaltung)
if ! grep -q '^ZEITAPP_ADMIN_PASSWORD=.' config.env; then
  PW=$(python3 -c 'import secrets; print(secrets.token_urlsafe(12))')
  sed -i '/^ZEITAPP_ADMIN_PASSWORD=/d' config.env
  grep -q '^ZEITAPP_ADMIN_USER=' config.env || echo 'ZEITAPP_ADMIN_USER=admin' >> config.env
  echo "ZEITAPP_ADMIN_PASSWORD=$PW" >> config.env
  echo "Startpasswort für den ersten Admin erzeugt – anzeigen mit: grep ADMIN $BASE/config.env"
fi

# Ältere config.env auf Proxy-Betrieb umstellen (Token und eigene Werte bleiben erhalten)
sed -i 's/^ZEITAPP_HOST=0\.0\.0\.0$/ZEITAPP_HOST=127.0.0.1/' config.env
if grep -q '^ZEITAPP_PORT=8080$' config.env && ! grep -q '^ZEITAPP_LAN_PORT=' config.env; then
  sed -i 's/^ZEITAPP_PORT=8080$/ZEITAPP_PORT=8081/' config.env
fi
grep -q '^ZEITAPP_LAN_PORT=' config.env || echo 'ZEITAPP_LAN_PORT=8080' >> config.env
grep -q '^ZEITAPP_DOMAIN=' config.env  || echo 'ZEITAPP_DOMAIN=' >> config.env

export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
mkdir -p "$HOME/.config/systemd/user"
cp current/deploy/zeitapp.service "$HOME/.config/systemd/user/zeitapp.service"
systemctl --user daemon-reload
systemctl --user enable zeitapp.service >/dev/null 2>&1
systemctl --user restart zeitapp.service

# Reverse-Proxy (HTTPS nach außen, HTTP nur im LAN)
current/deploy/caddy.sh

# Backup täglich 03:17, Eintrag nur einmal anlegen
LINE="17 3 * * * $BASE/current/deploy/backup.sh >> $BASE/backups/backup.log 2>&1"
{ crontab -l 2>/dev/null | grep -v 'zeitapp/current/deploy/backup.sh' || true; echo "$LINE"; } | crontab -

# DynDNS (AAAA bei Cloudflare) alle 5 Minuten; tut nichts, solange ZEITAPP_DYNDNS_NAME leer ist
grep -q '^ZEITAPP_DYNDNS_NAME=' config.env || printf 'ZEITAPP_DYNDNS_NAME=\nZEITAPP_DYNDNS_PROXIED=true\n' >> config.env
LINE="*/5 * * * * /usr/bin/python3 $BASE/current/deploy/dyndns.py >> $BASE/dyndns.log 2>&1"
{ crontab -l 2>/dev/null | grep -v 'zeitapp/current/deploy/dyndns.py' || true; echo "$LINE"; } | crontab -

# Lesbare Kopie der Daten (CSV + Datenbank-Kopie) für die Samba-Freigabe alle 10 Minuten
LINE="*/10 * * * * $BASE/current/deploy/export.sh >> $BASE/export/export.log 2>&1"
{ crontab -l 2>/dev/null | grep -v 'zeitapp/current/deploy/export.sh' || true; echo "$LINE"; } | crontab -

sleep 1
systemctl --user is-active zeitapp.service

# Ersten Export erst, wenn die App läuft – sie passt beim Start die Datenbank an (neue Tabellen), und ein
# Export davor findet sie noch nicht. Ein Fehler hier bricht den Deploy nicht ab; der Cronjob holt es nach.
PORT=$(sed -n 's/^ZEITAPP_PORT=//p' config.env); PORT=${PORT:-8081}
for _ in 1 2 3 4 5 6 7 8 9 10; do
  curl -fsS -m 2 -o /dev/null "http://127.0.0.1:$PORT/api/health" 2>/dev/null && break
  sleep 1
done
current/deploy/export.sh || echo "WARNUNG: Export fehlgeschlagen – der Cronjob versucht es in 10 Minuten erneut" >&2
