#!/bin/sh
# EINMALIG als root auf dem eigenen Server ausführen (wiederholbar, ändert nur diesen Container):
#   ssh root@<server-ip> 'sh -s' < server/deploy/root-setup.sh
#   ssh root@<server-ip> 'ZEITAPP_USER=zeit sh -s' < server/deploy/root-setup.sh    anderer Benutzer
# Danach läuft alles als dieser Benutzer (Standard „claude“); fehlt er, wird er angelegt.
set -eu
# Benutzer, unter dem die App läuft: ZEITAPP_USER, sonst Besitzer von /srv/zeitapp, sonst „claude“.
APP_USER=${ZEITAPP_USER:-$(stat -c %U /srv/zeitapp 2>/dev/null || echo claude)}
case "$APP_USER" in ""|root|-*|*[!a-z0-9_-]*) echo "Ungültiger Benutzer für die App: „$APP_USER“ (ZEITAPP_USER setzen)" >&2; exit 2 ;; esac
if ! id "$APP_USER" >/dev/null 2>&1; then
  useradd -m -s /bin/bash "$APP_USER"
  # Die SSH-Schlüssel von root übernehmen, damit deploy.sh sich gleich als dieser Benutzer anmelden kann.
  if [ -s /root/.ssh/authorized_keys ]; then
    H=$(getent passwd "$APP_USER" | cut -d: -f6)
    install -d -m 700 -o "$APP_USER" -g "$APP_USER" "$H/.ssh"
    install -m 600 -o "$APP_USER" -g "$APP_USER" /root/.ssh/authorized_keys "$H/.ssh/authorized_keys"
  fi
  echo "Benutzer $APP_USER angelegt"
fi
apt-get update
# sqlite3/curl: Wartung und Health-Check · caddy: HTTPS-Reverse-Proxy (der Dienst selbst braucht nur python3)
# smbclient: Backup auf ein Netzlaufwerk (Server-Einstellungen in der Web-App; ohne Einhängen, also ohne root)
apt-get install -y --no-install-recommends sqlite3 curl caddy smbclient
mkdir -p /srv/zeitapp/caddy && chown "$APP_USER:$APP_USER" /srv/zeitapp /srv/zeitapp/caddy
loginctl enable-linger "$APP_USER"   # User-Dienste des App-Benutzers starten beim Booten ohne Anmeldung

# Caddy liest die vom App-Benutzer erzeugte Konfiguration (deploy/caddy.sh). Er lädt sie über die
# Admin-API (localhost:2019) neu, dafür ist kein root nötig.
cat > /etc/caddy/Caddyfile <<'CADDY'
# Zeitapp: Konfiguration wird vom App-Benutzer in /srv/zeitapp/caddy/ erzeugt (server/deploy/caddy.sh).
{
	admin localhost:2019
}
import /srv/zeitapp/caddy/*.caddy
CADDY
# Falls Caddy beim Booten scheitert (z. B. Netzwerk noch nicht bereit), automatisch neu starten.
mkdir -p /etc/systemd/system/caddy.service.d
cat > /etc/systemd/system/caddy.service.d/zeitapp.conf <<'UNIT'
[Unit]
StartLimitIntervalSec=0
[Service]
Restart=on-failure
RestartSec=5
UNIT
systemctl daemon-reload
systemctl enable caddy
systemctl restart caddy
echo "fertig – weiter mit server/deploy/deploy.sh"
