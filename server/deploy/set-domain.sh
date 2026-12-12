#!/bin/sh
# Domain eintragen (oder mit "" entfernen) und Caddy neu laden – als App-Benutzer auf dem Server:
#   /srv/zeitapp/current/deploy/set-domain.sh zeiten.example.de
# Vorher: DNS-Eintrag (A bzw. AAAA) zeigt auf den Anschluss, Router gibt TCP 80 und 443 an
# <server-ip> frei. Caddy holt dann das Zertifikat von Let's Encrypt und verlängert es selbst.
set -eu
[ $# -eq 1 ] || { echo "Aufruf: $0 <domain>   (leer \"\" = zurück zum internen Zertifikat)" >&2; exit 2; }
DOMAIN=$1
case "$DOMAIN" in
  ""|*.*) ;;
  *) echo "Ungültige Domain: $DOMAIN" >&2; exit 2 ;;
esac
[ -z "$DOMAIN" ] || printf '%s\n' "$DOMAIN" | grep -Eq '^[A-Za-z0-9.-]+$' || { echo "Ungültige Domain: $DOMAIN" >&2; exit 2; }
CFG=/srv/zeitapp/config.env
if grep -q '^ZEITAPP_DOMAIN=' "$CFG"; then
  sed -i "s|^ZEITAPP_DOMAIN=.*|ZEITAPP_DOMAIN=$DOMAIN|" "$CFG"
else
  echo "ZEITAPP_DOMAIN=$DOMAIN" >> "$CFG"
fi
"$(dirname "$0")/caddy.sh"
[ -z "$DOMAIN" ] || echo "Test: curl -vI https://$DOMAIN/api/health 2>&1 | grep -i issuer   (Caddy-Log als root: journalctl -u caddy)"
