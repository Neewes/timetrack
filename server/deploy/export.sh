#!/bin/sh
# Wird per Cron (App-Benutzer, Standard claude) alle 10 Minuten aufgerufen: legt lesbare Kopien der Daten nach
# /srv/zeitapp/export/ (für die Samba-Freigabe, siehe samba-setup.sh):
#   zeiten.csv, kunden.csv, benutzer.csv  – Semikolon-getrennt, UTF-8 mit BOM (öffnet direkt in Excel)
#   zeitapp.db                            – konsistente Kopie der Datenbank (z. B. für „DB Browser for SQLite“)
# Die laufende Datenbank in data/ ist im WAL-Modus und darf nicht über das Netzwerk geöffnet werden.
set -eu
set -a; . /srv/zeitapp/config.env; set +a
export TZ="${ZEITAPP_TZ:-Europe/Berlin}"
DB="${ZEITAPP_DB:-/srv/zeitapp/data/zeitapp.db}"
OUT=/srv/zeitapp/export
TMP="$OUT/.tmp"
mkdir -p "$TMP"

sqlite3 "$DB" ".backup '$TMP/zeitapp.db'"
# Kopie als einzelne Datei (ohne -wal/-shm), damit sie sich auch über die Freigabe öffnen lässt
sqlite3 "$TMP/zeitapp.db" "PRAGMA journal_mode=DELETE" >/dev/null

csv() {  # csv <datei> <sql>  – liest aus der Kopie, nicht aus der laufenden Datenbank
  printf '\357\273\277' > "$TMP/$1"
  sqlite3 -header -csv -separator ';' "$TMP/zeitapp.db" "$2" >> "$TMP/$1"
}

csv zeiten.csv "
SELECT e.id AS ID,
       strftime('%d.%m.%Y', e.start_ts, 'unixepoch', 'localtime') AS Datum,
       strftime('%H:%M', e.start_ts, 'unixepoch', 'localtime')    AS Beginn,
       CASE WHEN e.end_ts IS NULL THEN 'läuft'
            ELSE strftime('%H:%M', e.end_ts, 'unixepoch', 'localtime') END AS Ende,
       CASE WHEN e.duration_s IS NULL THEN ''
            ELSE printf('%d:%02d', e.duration_s / 3600, e.duration_s % 3600 / 60) END AS Dauer,
       CASE WHEN e.duration_s IS NULL THEN ''
            ELSE replace(printf('%.2f', e.duration_s / 3600.0), '.', ',') END AS Stunden,
       c.name AS Kunde,
       c.number AS Kundennummer,
       COALESCE(NULLIF(u.display_name, ''), u.username) AS Mitarbeiter,
       e.note AS Notiz,
       e.source AS Quelle,
       CASE WHEN e.booked_ts IS NULL THEN ''
            ELSE strftime('%d.%m.%Y %H:%M', e.booked_ts, 'unixepoch', 'localtime') END AS Gebucht
FROM entries e
JOIN customers c ON c.id = e.customer_id
JOIN users u     ON u.id = e.user_id
ORDER BY e.start_ts DESC"

csv kunden.csv "
SELECT id AS ID, number AS Kundennummer, name AS Name, note AS Notiz,
       strftime('%d.%m.%Y', created_ts, 'unixepoch', 'localtime') AS Angelegt
FROM customers ORDER BY name COLLATE NOCASE"

csv benutzer.csv "
SELECT id AS ID, username AS Benutzername, display_name AS Name,
       CASE is_admin WHEN 1 THEN 'ja' ELSE 'nein' END AS Admin,
       CASE active   WHEN 1 THEN 'ja' ELSE 'nein' END AS Aktiv
FROM users ORDER BY username COLLATE NOCASE"

chmod 644 "$TMP"/*
mv -f "$TMP"/* "$OUT"/
rm -f "$OUT/zeitapp.db-wal" "$OUT/zeitapp.db-shm"
rmdir "$TMP"
