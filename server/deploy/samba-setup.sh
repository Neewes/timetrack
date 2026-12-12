#!/bin/sh
# EINMALIG als root auf dem eigenen Server ausführen (wiederholbar):
#   ssh root@<server-ip> 'sh -s' < server/deploy/samba-setup.sh
# Richtet die Samba-Freigabe \\<server-ip>\zeitapp ein: der Ordner /srv/zeitapp, nur lesend,
# nur aus dem Heimnetz. Anmeldung als Benutzer „zeitapp“; das Passwort setzt man danach selbst:
#   ssh -t root@<server-ip> smbpasswd -a zeitapp
set -eu
# Benutzer, unter dem die App läuft: ZEITAPP_USER, sonst Besitzer von /srv/zeitapp, sonst „claude“.
APP_USER=${ZEITAPP_USER:-$(stat -c %U /srv/zeitapp 2>/dev/null || echo claude)}
case "$APP_USER" in ""|root|-*|*[!a-z0-9_-]*) echo "Ungültiger Benutzer für die App: „$APP_USER“ (ZEITAPP_USER setzen)" >&2; exit 2 ;; esac
id "$APP_USER" >/dev/null 2>&1 || { echo "Benutzer $APP_USER fehlt – zuerst root-setup.sh" >&2; exit 1; }
apt-get update
apt-get install -y --no-install-recommends samba

# Eigener Login nur für Samba (keine Shell, kein Home). Dateizugriff läuft als App-Benutzer (force user).
id zeitapp >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin zeitapp

[ -f /etc/samba/smb.conf.orig ] || cp /etc/samba/smb.conf /etc/samba/smb.conf.orig
cat > /etc/samba/smb.conf <<'SMB'
# Zeitapp: erzeugt von server/deploy/samba-setup.sh (Original: smb.conf.orig)
[global]
	workgroup = WORKGROUP
	server string = Zeitapp
	server role = standalone server
	security = user
	map to guest = never
	# nur Heimnetz und lokal, keine öffentliche IPv6
	hosts allow = 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 127.0.0.1
	hosts deny = ALL
	server min protocol = SMB2_10
	load printers = no
	printing = bsd
	printcap name = /dev/null
	disable spoolss = yes
	log file = /var/log/samba/log.%m
	max log size = 1000

[zeitapp]
	comment = Zeitapp – Website und Daten (nur lesen)
	path = /srv/zeitapp
	valid users = zeitapp
	force user = @APP_USER@
	read only = yes
	browseable = yes
	# Geheimnisse und die laufende Datenbank nicht anbieten – die Daten liegen lesbar in export/
	veto files = /config.env/cloudflare.token/data/
	hide dot files = yes
SMB
sed -i "s/@APP_USER@/$APP_USER/" /etc/samba/smb.conf

testparm -s >/dev/null
systemctl enable smbd >/dev/null 2>&1
systemctl restart smbd
systemctl disable --now nmbd >/dev/null 2>&1 || true   # NetBIOS wird nicht gebraucht
echo "fertig – Passwort setzen: ssh -t root@<server-ip> smbpasswd -a zeitapp"
