#!/bin/sh
# EINMALIG als root auf dem Raspberry Pi ausführen (wiederholbar, auch nach einem Update dieses Skripts):
#   ssh root@<pi> 'sh -s' < server/deploy/pi-image-setup.sh
# oder auf dem Pi:  sudo sh /srv/zeitapp/current/deploy/pi-image-setup.sh
#
# Richtet das wöchentliche Abbild der SD-Karte auf das Netzlaufwerk ein (deploy/system-image.sh):
#   - zeitapp-image.timer   Montag 02:00 (Nacht von Sonntag auf Montag); tut nichts, solange es in den
#                           Server-Einstellungen der Web-App ausgeschaltet ist
#   - zeitapp-image.path    startet das Image, wenn die App bei „Jetzt erstellen“ die Datei
#                           /srv/zeitapp/backups/.image-request anlegt
# Ein- und ausgeschaltet, Anzahl und Freigabe werden in der Web-App eingestellt (config.env).
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
SRC="$HERE/system-image.sh"
[ -f "$SRC" ] || SRC=/srv/zeitapp/current/deploy/system-image.sh
[ "$(id -u)" -eq 0 ] || { echo "Bitte als root ausführen" >&2; exit 1; }
# Benutzer, unter dem die App läuft: ZEITAPP_USER, sonst Besitzer von /srv/zeitapp, sonst „claude“.
APP_USER=${ZEITAPP_USER:-$(stat -c %U /srv/zeitapp 2>/dev/null || echo claude)}
case "$APP_USER" in ""|root|-*|*[!a-z0-9_-]*) echo "Ungültiger Benutzer für die App: „$APP_USER“ (ZEITAPP_USER setzen)" >&2; exit 2 ;; esac

apt-get update
# cifs-utils: Netzlaufwerk einhängen · rsync: Dateien ins Image · fdisk: sfdisk · e2fsprogs: mkfs.ext4
apt-get install -y --no-install-recommends cifs-utils rsync fdisk e2fsprogs util-linux gzip python3

# Eigene Kopie, die nur root ändern kann – nie aus /srv/zeitapp/current ausführen (dort schreibt der App-Benutzer).
install -o root -g root -m 0755 "$SRC" /usr/local/sbin/zeitapp-system-image
install -d -o root -g root -m 0755 /var/lib/zeitapp-image

cat > /etc/systemd/system/zeitapp-image.service <<UNIT
[Unit]
Description=Zeitapp – Abbild der SD-Karte auf das Netzlaufwerk
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
Environment=ZEITAPP_USER=$APP_USER
ExecStart=/usr/local/sbin/zeitapp-system-image
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=4h
UNIT

cat > /etc/systemd/system/zeitapp-image.timer <<'UNIT'
[Unit]
Description=Zeitapp – wöchentliches Abbild der SD-Karte (Montag 02:00)

[Timer]
OnCalendar=Mon *-*-* 02:00:00
RandomizedDelaySec=5min
Persistent=false

[Install]
WantedBy=timers.target
UNIT

cat > /etc/systemd/system/zeitapp-image.path <<'UNIT'
[Unit]
Description=Zeitapp – Abbild auf Anforderung aus der Web-App („Jetzt erstellen“)

[Path]
PathExists=/srv/zeitapp/backups/.image-request
Unit=zeitapp-image.service

[Install]
WantedBy=paths.target
UNIT

systemctl daemon-reload
systemctl enable --now zeitapp-image.timer zeitapp-image.path
echo "fertig – nächster Lauf:"
systemctl list-timers zeitapp-image.timer --no-pager | sed -n 2p
echo "Einschalten in der Web-App: Mein Konto → Server-Einstellungen → Wöchentliches System-Image"
