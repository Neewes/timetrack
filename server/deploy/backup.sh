#!/bin/sh
# Wird per Cron (App-Benutzer, Standard claude) aufgerufen: sichert die SQLite-Datei nach $ZEITAPP_BACKUPS.
set -eu
set -a; . /srv/zeitapp/config.env; set +a
export TZ="${ZEITAPP_TZ:-Europe/Berlin}"
cd /srv/zeitapp/current
exec /usr/bin/python3 -m app.backup
