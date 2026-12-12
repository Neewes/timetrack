#!/usr/bin/env python3
"""DynDNS für den AAAA-Eintrag bei Cloudflare (läuft als App-Benutzer per Cron alle 5 Minuten).

Ermittelt die aktuelle öffentliche IPv6 des Containers (globale Adresse der Schnittstelle,
keine ULA fd00::/8, keine temporäre Privacy-Adresse) und setzt den AAAA-Eintrag von
ZEITAPP_DYNDNS_NAME über die Cloudflare-API darauf. Geschrieben wird nur bei einer Änderung.
A-Einträge (IPv4) werden nicht angefasst.

Konfiguration:
  /srv/zeitapp/config.env       ZEITAPP_DYNDNS_NAME=zeit.example.com
                                ZEITAPP_DYNDNS_PROXIED=true   (nur beim Neuanlegen; ein
                                bestehender Eintrag behält seine Einstellung aus dem Dashboard)
  /srv/zeitapp/cloudflare.token API-Token (Rechte 600), Berechtigung „Zone → DNS → Bearbeiten“
                                für die Zone example.com. Liegt bewusst nicht in config.env,
                                damit der Zeitapp-Dienst ihn nicht in seiner Umgebung hat.

  dyndns.py           aktualisieren (still, außer bei Änderung oder Fehler)
  dyndns.py --check   nur anzeigen, was getan würde, nichts schreiben
"""
import datetime
import ipaddress
import json
import subprocess
import sys
import urllib.error
import urllib.request

BASE = "/srv/zeitapp"
CONFIG = f"{BASE}/config.env"
TOKEN_FILE = f"{BASE}/cloudflare.token"
API = "https://api.cloudflare.com/client/v4"


def log(msg, err=False):
    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    print(f"{stamp} {msg}", file=sys.stderr if err else sys.stdout)


def read_env(path):
    env = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return env


def current_ipv6():
    """Stabile globale IPv6 der Schnittstelle mit der Standardroute."""
    out = subprocess.run(["ip", "-6", "-o", "addr", "show", "scope", "global"],
                         capture_output=True, text=True, check=True).stdout
    candidates = []
    for line in out.splitlines():
        parts = line.split()
        addr = ipaddress.IPv6Address(parts[parts.index("inet6") + 1].split("/")[0])
        flags = set(parts)
        if not addr.is_global or "temporary" in flags or "deprecated" in flags or "tentative" in flags:
            continue
        candidates.append(addr)
    if not candidates:
        return None
    # Bei mehreren Präfixen (z. B. kurz nach einem Wechsel) die von der Route bevorzugte nehmen
    try:
        route = subprocess.run(["ip", "-6", "route", "get", "2606:4700:4700::1111"],
                               capture_output=True, text=True, check=True).stdout.split()
        src = ipaddress.IPv6Address(route[route.index("src") + 1])
        if src in candidates:
            return str(src)
    except (subprocess.CalledProcessError, ValueError, IndexError):
        pass
    return str(candidates[0])


def cf(token, method, path, body=None):
    req = urllib.request.Request(
        API + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            data = json.load(e)
        except ValueError:
            raise SystemExit(f"{datetime.datetime.now().isoformat(timespec='seconds')} Cloudflare-API {method} {path}: HTTP {e.code}")
    if not data.get("success"):
        msgs = "; ".join(f"{x.get('code')}: {x.get('message')}" for x in data.get("errors", []))
        raise SystemExit(f"{datetime.datetime.now().isoformat(timespec='seconds')} Cloudflare-API {method} {path}: {msgs or 'Fehler'}")
    return data["result"]


def find_zone(token, name):
    labels = name.split(".")
    for i in range(len(labels) - 1):
        candidate = ".".join(labels[i:])
        zones = cf(token, "GET", f"/zones?name={candidate}")
        if zones:
            return zones[0]["id"]
    raise SystemExit(f"Keine Cloudflare-Zone für {name} gefunden (Token-Berechtigung prüfen)")


def main():
    check = "--check" in sys.argv[1:]
    env = read_env(CONFIG)
    name = (env.get("ZEITAPP_DYNDNS_NAME") or "").lower().rstrip(".")
    if not name:
        if check:
            print("ZEITAPP_DYNDNS_NAME ist nicht gesetzt – DynDNS aus")
        return 0
    try:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            token = f.read().strip()
    except FileNotFoundError:
        token = ""
    if not token:
        log(f"DynDNS: {TOKEN_FILE} fehlt oder ist leer", err=True)
        return 1

    ip = current_ipv6()
    if not ip:
        log("DynDNS: keine öffentliche IPv6 gefunden", err=True)
        return 1

    zone = env.get("ZEITAPP_CF_ZONE_ID") or find_zone(token, name)
    records = cf(token, "GET", f"/zones/{zone}/dns_records?type=AAAA&name={name}")
    proxied_new = env.get("ZEITAPP_DYNDNS_PROXIED", "true").lower() in ("1", "true", "yes", "ja")

    if records and all(r["content"] == ip for r in records):
        if check:
            print(f"{name} AAAA {ip} – aktuell (proxied={records[0]['proxied']})")
        return 0
    if check:
        old = ", ".join(r["content"] for r in records) or "kein Eintrag"
        print(f"{name} AAAA: {old} → {ip} (würde geändert, --check schreibt nichts)")
        return 0

    if records:
        for r in records[1:]:  # doppelte AAAA-Einträge zusammenführen
            cf(token, "DELETE", f"/zones/{zone}/dns_records/{r['id']}")
        r = records[0]
        cf(token, "PATCH", f"/zones/{zone}/dns_records/{r['id']}", {"content": ip})
        log(f"{name} AAAA {r['content']} → {ip}")
    else:
        cf(token, "POST", f"/zones/{zone}/dns_records",
           {"type": "AAAA", "name": name, "content": ip, "ttl": 1, "proxied": proxied_new,
            "comment": "Zeitapp-DynDNS (deploy/dyndns.py)"})
        log(f"{name} AAAA {ip} angelegt (proxied={proxied_new})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
