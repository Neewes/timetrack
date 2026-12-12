#!/bin/bash
# Wöchentliches Abbild (Image) der ganzen SD-Karte eines Raspberry Pi auf die Samba-Freigabe, die in den
# Server-Einstellungen der Web-App eingetragen ist. Läuft als ROOT über den systemd-Timer zeitapp-image.timer
# (Montag 02:00, also in der Nacht von Sonntag auf Montag) und über „Jetzt erstellen“ in der App.
#
# Eingerichtet wird es einmalig mit deploy/pi-image-setup.sh; das kopiert dieses Skript nach
# /usr/local/sbin/zeitapp-system-image (gehört root). Root führt nie etwas aus /srv/zeitapp/current aus, weil
# der App-Benutzer dort schreiben darf.
#
# Vorgehen (statt „dd“ von der laufenden Karte, das halb geschriebene Dateien und den leeren Platz mitkopiert):
#   1. Freigabe einhängen, Image-Datei nur so groß wie nötig anlegen, Partitionstabelle der Karte übernehmen
#      (gleiche PARTUUIDs → /etc/fstab und cmdline.txt passen ohne Änderung)
#   2. Boot-Partition 1:1 kopieren, Root-Partition neu formatieren (gleiche UUID) und mit rsync befüllen –
#      dafür wird der Zeitapp-Dienst kurz angehalten, damit die Datenbank in sich stimmig ist
#   3. Image mit gzip packen, alte Images über der eingestellten Anzahl löschen
# Zurückspielen: .img.gz mit dem Raspberry Pi Imager („Eigenes Image“) auf eine Karte schreiben, danach auf dem
# Pi „sudo raspi-config nonint do_expand_rootfs && sudo reboot“, damit die Partition die ganze Karte nutzt.
#
# Aufruf: zeitapp-system-image [--now]     --now = auch wenn das wöchentliche Image ausgeschaltet ist
set -euo pipefail
umask 077
export LC_ALL=C PATH=/usr/sbin:/usr/bin:/sbin:/bin

HOME_DIR=/srv/zeitapp
APP_USER=${ZEITAPP_USER:-claude}         # aus zeitapp-image.service (pi-image-setup.sh)
case "$APP_USER" in ""|root|-*|*[!a-z0-9_-]*) echo "Ungültiger ZEITAPP_USER: $APP_USER" >&2; exit 2 ;; esac
STATE_DIR=/var/lib/zeitapp-image          # gehört root, für alle lesbar: Status für die App
STATUS="$STATE_DIR/status.json"
REQUEST="$HOME_DIR/backups/.image-request"  # legt die App bei „Jetzt erstellen“ an
WORK=/run/zeitapp-image
NAS="$WORK/nas"
ROOTMNT="$WORK/root"
START=$(date +%s)
MANUAL=false
[ "${1:-}" = "--now" ] && MANUAL=true
[ -e "$REQUEST" ] && MANUAL=true
rm -f "$REQUEST"

mkdir -p "$STATE_DIR"
chmod 755 "$STATE_DIR"

json_escape() { python3 -c 'import json,sys; print(json.dumps(sys.argv[1], ensure_ascii=False))' "$1"; }

status() {   # status running|ok|error "Meldung"
  local tmp="$STATE_DIR/.status.tmp"
  printf '{"ts": %s, "state": "%s", "ok": %s, "message": %s}\n' "$(date +%s)" "$1" \
    "$([ "$1" = ok ] && echo true || echo false)" "$(json_escape "$2")" > "$tmp"
  chmod 644 "$tmp"
  mv -f "$tmp" "$STATUS"
}

exec 9>/run/zeitapp-image.lock
flock -n 9 || { echo "Läuft bereits"; exit 0; }   # vor dem trap: nichts von einem laufenden Durchgang aufräumen

LOOP="" APP_STOPPED=false IMG=""
cleanup() {
  local rc=$?
  set +e
  if $APP_STOPPED; then app_ctl start; fi
  mountpoint -q "$ROOTMNT" && umount "$ROOTMNT"
  [ -n "$LOOP" ] && losetup -d "$LOOP"
  [ -n "$IMG" ] && rm -f "$IMG" "$IMG.gz.part"
  mountpoint -q "$NAS" && umount "$NAS"
  rm -f "$WORK/cred"
  if [ $rc -ne 0 ] && [ -n "${FAIL:-}" ]; then status error "$FAIL"; fi
  exit $rc
}
trap cleanup EXIT
fail() { FAIL="$1"; echo "FEHLER: $1" >&2; exit 1; }
trap 'FAIL="${FAIL:-Abgebrochen in Zeile $LINENO: $BASH_COMMAND}"' ERR

app_ctl() { systemctl --user -M "$APP_USER@" "$@" zeitapp.service; }

# Nur eine Datei lesen, die wirklich dem App-Benutzer gehört – kein Symlink (sonst könnte er root z. B. /etc/shadow
# lesen und auf „seine“ Freigabe schicken lassen).
safe_file() {
  [ -f "$1" ] && [ ! -L "$1" ] && [ "$(stat -c %U "$1")" = "$APP_USER" ]
}

# config.env wird NICHT mit „.“ eingelesen (root würde sonst ausführen, was der App-Benutzer hineinschreibt).
conf() {
  local v
  v=$(sed -n "s/^$1=//p" "$HOME_DIR/config.env" | tail -n 1)
  v=${v#\'}; v=${v%\'}; v=${v#\"}; v=${v%\"}
  printf '%s' "$v"
}

safe_file "$HOME_DIR/config.env" || fail "$HOME_DIR/config.env fehlt"
ENABLED=$(conf ZEITAPP_IMAGE_WEEKLY | tr 'A-Z' 'a-z')
case "$ENABLED" in 1|true|yes|ja|on) ;; *) $MANUAL || { echo "Wöchentliches Image ist ausgeschaltet"; exit 0; } ;; esac
KEEP=$(conf ZEITAPP_IMAGE_KEEP); case "$KEEP" in ''|*[!0-9]*) KEEP=4 ;; esac
[ "$KEEP" -ge 1 ] && [ "$KEEP" -le 52 ] || KEEP=4
SHARE=$(conf ZEITAPP_BACKUP_SMB_SHARE)
SUBDIR=$(conf ZEITAPP_BACKUP_SMB_DIR)

status running "Image wird erstellt …"

[ -n "$SHARE" ] || fail "Kein Netzlaufwerk eingetragen (Server-Einstellungen → Backup auf Netzlaufwerk)"
# gleiche Regeln wie app/smb.py: //server[:port]/freigabe
SHARE_RE='^//[A-Za-z0-9._-]+(:[0-9]{1,5})?/[^/\\"'"'"';[:cntrl:]]{1,80}$'
DIR_RE='^[^\\"'"'"';[:cntrl:]]{0,200}$'
[[ "$SHARE" =~ $SHARE_RE ]] || fail "Ungültige Freigabe: $SHARE"
SUBDIR=${SUBDIR//\\//}
case "/$SUBDIR/" in */../*|*/./*) fail "Ungültiger Unterordner" ;; esac
[[ "$SUBDIR" =~ $DIR_RE ]] || fail "Ungültiger Unterordner"
safe_file "$HOME_DIR/smb.credentials" || fail "Keine Anmeldedaten für das Netzlaufwerk gespeichert"
for tool in mount.cifs rsync sfdisk losetup mkfs.ext4 findmnt lsblk gzip; do
  command -v "$tool" >/dev/null || fail "$tool fehlt – einmalig deploy/pi-image-setup.sh als root ausführen"
done

# ---------- Karte erkennen ----------
ROOTSRC=$(findmnt -no SOURCE /)
case "$ROOTSRC" in /dev/*) ;; *) fail "Root-Dateisystem liegt nicht auf einer Karte/Platte ($ROOTSRC) – nur für Raspberry Pi" ;; esac
DISK=/dev/$(lsblk -no PKNAME "$ROOTSRC")
BOOTSRC=$(findmnt -no SOURCE /boot/firmware 2>/dev/null || findmnt -no SOURCE /boot 2>/dev/null || true)
[ -b "$DISK" ] && [ -b "$BOOTSRC" ] || fail "Boot-Partition nicht gefunden"
[ "/dev/$(lsblk -no PKNAME "$BOOTSRC")" = "$DISK" ] || fail "Boot- und Root-Partition liegen auf verschiedenen Laufwerken"
[ "$(lsblk -no FSTYPE "$ROOTSRC")" = ext4 ] || fail "Root-Dateisystem ist kein ext4"
ROOTNUM=$(cat "/sys/class/block/${ROOTSRC#/dev/}/partition")
BOOTNUM=$(cat "/sys/class/block/${BOOTSRC#/dev/}/partition")
ROOTSTART=$(cat "/sys/class/block/${ROOTSRC#/dev/}/start")     # in 512-Byte-Sektoren
[ "$(lsblk -nro NAME "$DISK" | wc -l)" -eq 3 ] || fail "Unerwartete Partitionierung (erwartet: Boot + Root)"

# ---------- Freigabe einhängen ----------
mkdir -p "$NAS" "$ROOTMNT"
chmod 700 "$WORK"
mountpoint -q "$NAS" && umount "$NAS"
# smbclient-Format „username = x“ → mount.cifs-Format „username=x“
sed -n 's/^[[:space:]]*\(username\|password\|domain\)[[:space:]]*=[[:space:]]\?\(.*\)$/\1=\2/p' \
  "$HOME_DIR/smb.credentials" > "$WORK/cred"
grep -q '^username=.' "$WORK/cred" || fail "Anmeldedaten für das Netzlaufwerk unvollständig"
if ! ERR=$(mount -t cifs "$SHARE" "$NAS" -o "credentials=$WORK/cred,uid=0,gid=0,file_mode=0600,dir_mode=0700,nosuid,nodev,noexec" 2>&1); then
  case "$ERR" in
    *"Permission denied"*|*"error(13)"*) fail "Anmeldung am Netzlaufwerk fehlgeschlagen" ;;
    *"No such file"*|*"error(2)"*) fail "Freigabe $SHARE nicht gefunden" ;;
    *"Host is down"*|*"error(112)"*|*"timed out"*) fail "Netzlaufwerk nicht erreichbar" ;;
    *) fail "Netzlaufwerk ließ sich nicht einhängen: $ERR" ;;
  esac
fi
rm -f "$WORK/cred"
DEST="$NAS${SUBDIR:+/$SUBDIR}/system-images"
mkdir -p "$DEST"
[ ! -L "$DEST" ] || fail "Zielordner ist ein Symlink"

# ---------- Image anlegen ----------
USED_MB=$(df -B1M --output=used / | tail -n 1 | tr -d ' ')
# Platz: belegte Daten + 20 % + 512 MB Reserve für ext4-Verwaltung und damit das System starten kann
ROOT_MB=$(( USED_MB * 12 / 10 + 512 ))
IMG_BYTES=$(( ROOTSTART * 512 + ROOT_MB * 1024 * 1024 ))
FREE_KB=$(df -k --output=avail "$DEST" | tail -n 1 | tr -d ' ')
[ "$FREE_KB" -gt $(( IMG_BYTES / 1024 * 2 )) ] || fail "Zu wenig Platz auf dem Netzlaufwerk (nötig ca. $(( IMG_BYTES * 2 / 1024 / 1024 / 1024 + 1 )) GB)"

NAME="zeitapp-system-$(date +%Y-%m-%d_%H%M)"
IMG="$DEST/$NAME.img"
truncate -s "$IMG_BYTES" "$IMG"
# Partitionstabelle übernehmen; Root-Partition bekommt den Rest der (kleineren) Image-Datei
sfdisk -d "$DISK" | sed -e '/^last-lba:/d' \
  -e "/^\/dev\/[^ ]*[^0-9]$ROOTNUM :/s/, *size= *[0-9]*//" | sfdisk -q "$IMG" >/dev/null
LOOP=$(losetup -Pf --show "$IMG")
for _ in 1 2 3 4 5; do [ -b "${LOOP}p$ROOTNUM" ] && break; sleep 1; done
[ -b "${LOOP}p$ROOTNUM" ] || fail "Partitionen im Image nicht gefunden"

echo "Kopiere Boot-Partition"
dd if="$BOOTSRC" of="${LOOP}p$BOOTNUM" bs=4M conv=fsync status=none

echo "Formatiere Root-Partition im Image"
mkfs.ext4 -q -F -L "$(lsblk -no LABEL "$ROOTSRC")" -U "$(lsblk -no UUID "$ROOTSRC")" "${LOOP}p$ROOTNUM"
mount "${LOOP}p$ROOTNUM" "$ROOTMNT"

echo "Halte Zeitapp an und kopiere das System"
STOP_AT=$(date +%s)
if app_ctl is-active --quiet 2>/dev/null; then app_ctl stop && APP_STOPPED=true; fi
sync
rsync -aHAXx --numeric-ids --delete \
  --exclude='/proc/*' --exclude='/sys/*' --exclude='/dev/*' --exclude='/run/*' --exclude='/tmp/*' \
  --exclude='/mnt/*' --exclude='/media/*' --exclude='/lost+found' --exclude='/var/tmp/*' \
  --exclude='/var/swap' --exclude='/swapfile' --exclude='/var/cache/apt/archives/*.deb' \
  / "$ROOTMNT/" || [ $? -eq 24 ]          # 24 = Dateien verschwanden während des Kopierens (Logs) – harmlos
if $APP_STOPPED; then app_ctl start; APP_STOPPED=false; fi
STOPPED_S=$(( $(date +%s) - STOP_AT ))

umount "$ROOTMNT"
losetup -d "$LOOP"; LOOP=""

echo "Packe Image"
gzip -1 -c "$IMG" > "$IMG.gz.part"
mv -f "$IMG.gz.part" "$IMG.gz"
rm -f "$IMG"; IMG=""
SIZE=$(du -h "$DEST/$NAME.img.gz" | cut -f1)

# Alte Images löschen: nur die neuesten KEEP behalten
DELETED=0
while read -r old; do
  rm -f -- "$DEST/$old"; DELETED=$(( DELETED + 1 ))
done < <(ls -1 "$DEST" | grep -E '^zeitapp-system-[0-9_-]+\.img\.gz$' | sort -r | tail -n +$(( KEEP + 1 )))

umount "$NAS"
MSG="$NAME.img.gz ($SIZE) auf $SHARE${SUBDIR:+/$SUBDIR}/system-images in $(( ($(date +%s) - START) / 60 )) min"
[ $DELETED -gt 0 ] && MSG="$MSG, $DELETED ältere(s) gelöscht"
status ok "$MSG"
echo "$MSG (Zeitapp war ca. $STOPPED_S s angehalten)"
