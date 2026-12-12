#!/bin/sh
# Erzeugt /srv/zeitapp/caddy/zeitapp.caddy aus config.env und lädt Caddy neu (als App-Benutzer, ohne root).
# /etc/caddy/Caddyfile importiert diese Datei (siehe root-setup.sh); neu geladen wird über die
# Caddy-Admin-API auf localhost:2019.
#
#   Ohne ZEITAPP_DOMAIN: HTTPS auf :443 mit Caddys eigenem Zertifikat (Browser warnen),
#                        :80 leitet auf HTTPS um.
#   Mit  ZEITAPP_DOMAIN: Zertifikat automatisch von Let's Encrypt, :80 nur Umleitung + ACME.
#   Immer:               :8080 per HTTP nur über IPv4 und nur für private Absender (sonst 403).
#   ZEITAPP_LAN_ONLY=true: nur :8080, kein :80/:443 und kein Zertifikat (z. B. Test-Klon im Heimnetz);
#                        ZEITAPP_DOMAIN wird dann ignoriert.
set -eu
BASE=/srv/zeitapp
set -a; . "$BASE/config.env"; set +a
APP="${ZEITAPP_HOST:-127.0.0.1}:${ZEITAPP_PORT:-8081}"
LAN_PORT="${ZEITAPP_LAN_PORT:-8080}"
DOMAIN="${ZEITAPP_DOMAIN:-}"
case "$(echo "${ZEITAPP_LAN_ONLY:-}" | tr A-Z a-z)" in
  1|true|yes|ja) LAN_ONLY=1 ;;
  *) LAN_ONLY= ;;
esac
# LAN-Port nur über IPv4 annehmen: Die öffentliche IPv6 des Containers bekommt auf diesem Port gar keine
# Verbindung. Öffentliches IPv4 kommt nur über eine Router-Portfreigabe herein (für 8080 nie anlegen).
# tcp4/0.0.0.0 lässt sich beim Booten immer binden – konkrete Adressen (DHCP/SLAAC) wären ein Wettlauf.
LAN_BIND="${ZEITAPP_LAN_BIND:-tcp4/0.0.0.0}"
OUT="$BASE/caddy/zeitapp.caddy"
mkdir -p "$BASE/caddy"
chmod 755 "$BASE/caddy"

case "$APP" in
  127.*|localhost:*) ;;
  *) echo "WARNUNG: ZEITAPP_HOST ist nicht 127.0.0.1 – die App wäre am Proxy vorbei erreichbar" >&2 ;;
esac

TMP=$(mktemp "$BASE/caddy/.zeitapp.XXXXXX")
{
  echo "# Automatisch erzeugt von deploy/caddy.sh – nicht von Hand ändern, sondern config.env anpassen."
  echo
  echo "(zeitapp_proxy) {"
  echo "	encode gzip"
  echo "	reverse_proxy $APP"
  echo "}"
  if [ -n "$LAN_ONLY" ]; then
    echo
    echo "# ZEITAPP_LAN_ONLY: kein öffentlicher Zugang (kein :80/:443), nur der Heimnetz-Port unten."
  else
  echo
  if [ -n "$DOMAIN" ]; then
    echo "# Öffentlich: nur HTTPS, Zertifikat von Let's Encrypt (Port 80 und 443 müssen freigegeben sein)."
    echo "$DOMAIN {"
  else
    echo "# Öffentlich: nur HTTPS. Noch keine Domain → eigenes Zertifikat von Caddys lokaler CA."
    echo "https:// {"
    echo "	tls internal {"
    echo "		on_demand"
    echo "	}"
  fi
  echo "	header Strict-Transport-Security \"max-age=31536000\""
  echo "	import zeitapp_proxy"
  echo "}"
  fi
  if [ -z "$DOMAIN" ] && [ -z "$LAN_ONLY" ]; then
    echo
    echo "# Port 80: nur Umleitung auf HTTPS."
    echo "http:// {"
    echo "	redir https://{host}{uri} 308"
    echo "}"
  fi
  echo
  echo "# Heimnetz: HTTP auf :$LAN_PORT, nur IPv4 und nur für private Absender."
  echo "http://:$LAN_PORT {"
  echo "	bind $LAN_BIND"
  echo "	@lan remote_ip 127.0.0.0/8 ::1/128 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 fc00::/7 fe80::/10"
  echo "	handle @lan {"
  echo "		import zeitapp_proxy"
  echo "	}"
  echo "	handle {"
  echo "		respond \"Nur im Heimnetz per HTTP – bitte HTTPS verwenden\" 403"
  echo "	}"
  echo "}"
} > "$TMP"
chmod 644 "$TMP"
mv "$TMP" "$OUT"

caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 || {
  caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
  exit 1
}
if ! curl -fsS -m 3 -o /dev/null http://localhost:2019/config/ 2>/dev/null; then
  echo "Konfiguration geschrieben, aber Caddy läuft nicht – als root starten: systemctl start caddy" >&2
  exit 1
fi
caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
if [ -n "$LAN_ONLY" ]; then
  echo "Caddy neu geladen (nur Heimnetz, :$LAN_PORT)"
else
  echo "Caddy neu geladen (${DOMAIN:-ohne Domain, internes Zertifikat})"
fi
