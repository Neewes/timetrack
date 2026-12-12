#!/bin/sh
# Vom Entwicklungsrechner aus: testen, nach /srv/zeitapp/releases/<zeit> kopieren,
# Symlink „current“ umstellen, install.sh ausführen, Health-Check.
#   server/deploy/deploy.sh                                        Live (nur vom Branch main)
#   ZEITAPP_SSH=<benutzer>@<test-ip> server/deploy/deploy.sh       Test-Server
# Ziel und Schlüssel stehen in deploy/deploy.local (nicht im Git, Vorlage: deploy.local.example)
# oder in den Umgebungsvariablen ZEITAPP_LIVE, ZEITAPP_USER (Standard claude), ZEITAPP_SSH, ZEITAPP_KEY.
set -eu
[ ! -f "$(dirname "$0")/deploy.local" ] || . "$(dirname "$0")/deploy.local"
LIVE=${ZEITAPP_LIVE:-}
[ -n "$LIVE" ] || [ -n "${ZEITAPP_SSH:-}" ] || {
  echo "ABBRUCH: kein Ziel – ZEITAPP_LIVE=<server-ip> in deploy/deploy.local eintragen (siehe deploy.local.example)" >&2; exit 2; }
HOST=${ZEITAPP_SSH:-${ZEITAPP_USER:-claude}@$LIVE}
KEY=${ZEITAPP_KEY:-$HOME/.ssh/id_ed25519_zeitapp}
SSH="ssh -i $KEY -o BatchMode=yes $HOST"
cd "$(dirname "$0")/.."

# Sperre: Live nur von main und nur mit committetem Stand (es wird das Arbeitsverzeichnis kopiert).
if [ -n "$LIVE" ] && [ "${HOST#*@}" = "$LIVE" ]; then
  BRANCH=$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "?")
  if [ "$BRANCH" != main ]; then
    echo "ABBRUCH: Live-Deploy ($LIVE) nur vom Branch main – aktuell: $BRANCH" >&2
    echo "Für einen Test-Server: ZEITAPP_SSH=${ZEITAPP_USER:-claude}@<test-ip> $0" >&2
    exit 1
  fi
  if [ -n "$(git status --porcelain -- app web deploy)" ]; then
    echo "ABBRUCH: Live-Deploy nur ohne uncommittete Änderungen in app/, web/, deploy/" >&2
    git status --short -- app web deploy >&2
    exit 1
  fi
fi

echo "== Tests"
python3 -m unittest discover -s tests -q

REL=$(date +%Y%m%d-%H%M%S)
echo "== Kopiere Release $REL"
tar --exclude='__pycache__' --exclude='deploy.local' -czf - app web deploy | $SSH "set -e
  mkdir -p /srv/zeitapp/releases/$REL
  tar -xzf - -C /srv/zeitapp/releases/$REL
  chmod +x /srv/zeitapp/releases/$REL/deploy/*.sh
  ln -sfn releases/$REL /srv/zeitapp/current.new && mv -T /srv/zeitapp/current.new /srv/zeitapp/current
  cd /srv/zeitapp/releases && ls -1d */ | sort | head -n -5 | xargs -r rm -rf"

echo "== Installiere / starte neu"
$SSH /srv/zeitapp/current/deploy/install.sh

echo "== Health-Check"
$SSH 'curl -fsS http://127.0.0.1:8080/api/health
  D=$(sed -n "s/^ZEITAPP_DOMAIN=//p" /srv/zeitapp/config.env)
  L=$(sed -n "s/^ZEITAPP_LAN_ONLY=//p" /srv/zeitapp/config.env | tr A-Z a-z)
  case "$L" in 1|true|yes|ja) ;;
  *) if [ -n "$D" ]; then curl -fsSk --resolve "$D:443:127.0.0.1" "https://$D/api/health"
  else curl -fsSk https://127.0.0.1/api/health; fi ;;
  esac'
echo
if $SSH 'grep -qiE "^ZEITAPP_LAN_ONLY=(1|true|yes|ja)$" /srv/zeitapp/config.env'; then
  echo "fertig: LAN http://${HOST#*@}:8080/ (nur Heimnetz)"
else
  echo "fertig: LAN http://${HOST#*@}:8080/ · HTTPS https://${HOST#*@}/"
fi
