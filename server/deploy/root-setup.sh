#!/bin/sh
# EINMALIG als root auf dem eigenen Server ausführen (wiederholbar, ändert nur diesen Container):
#   ssh root@<server-ip> 'sh -s' < server/deploy/root-setup.sh
# Danach läuft alles als Benutzer claude.
set -eu
apt-get update
# sqlite3/curl: Wartung und Health-Check · caddy: HTTPS-Reverse-Proxy (der Dienst selbst braucht nur python3)
# smbclient: Backup auf ein Netzlaufwerk (Server-Einstellungen in der Web-App; ohne Einhängen, also ohne root)
apt-get install -y --no-install-recommends sqlite3 curl caddy smbclient
mkdir -p /srv/zeitapp/caddy && chown claude:claude /srv/zeitapp /srv/zeitapp/caddy
loginctl enable-linger claude   # User-Dienste von claude starten beim Booten ohne Anmeldung

# Caddy liest die von claude erzeugte Konfiguration (deploy/caddy.sh). claude lädt sie über die
# Admin-API (localhost:2019) neu, dafür ist kein root nötig.
cat > /etc/caddy/Caddyfile <<'CADDY'
# Zeitapp: Konfiguration wird von claude in /srv/zeitapp/caddy/ erzeugt (server/deploy/caddy.sh).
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
