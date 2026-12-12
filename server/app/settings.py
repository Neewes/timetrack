"""Server-Einstellungen für Admins in der Web-App: Domain (Caddy), DynDNS bei Cloudflare, Backup auf eine
Samba-Freigabe – statt sie auf der Konsole in config.env einzutragen.

Werte stehen in <home>/config.env. Die Shell-Skripte lesen sie mit „. config.env“ ein, deshalb wird jeder Wert
streng geprüft und nur in einer Form geschrieben, die die Shell nicht ausführen kann. Geheimnisse (Cloudflare-
Token, Samba-Passwort) liegen in eigenen Dateien mit Rechten 600 und werden nie an den Browser zurückgegeben.
"""
import json
import os
import re
import subprocess
import time
from pathlib import Path

from . import smb
from .config import BASE

DOMAIN_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
CF_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,200}$")
SAFE_RE = re.compile(r"^[A-Za-z0-9._@:/+-]*$")   # so ohne Anführungszeichen in config.env
TRUE = ("1", "true", "yes", "ja", "on")

# Wöchentliches Abbild der SD-Karte (nur Raspberry Pi): läuft als root, eingerichtet mit deploy/pi-image-setup.sh
IMAGE_SCRIPT = Path("/usr/local/sbin/zeitapp-system-image")
IMAGE_PATH_UNIT = Path("/etc/systemd/system/zeitapp-image.path")
IMAGE_STATUS = Path("/var/lib/zeitapp-image/status.json")


# ---------- config.env ----------

def env_path(cfg):
    return Path(cfg.home) / "config.env"


def read_env(cfg):
    env = {}
    try:
        for line in env_path(cfg).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                    v = v[1:-1]
                env[k.strip()] = v
    except FileNotFoundError:
        pass
    return env


def _shell_value(v):
    v = str(v)
    if "\n" in v or "\r" in v or "'" in v:
        raise ValueError("Zeilenumbrüche und ' sind in Einstellungen nicht erlaubt")
    return v if SAFE_RE.match(v) else f"'{v}'"   # in '…' wertet die Shell nichts aus


def write_env(cfg, updates):
    """Schlüssel in config.env ersetzen bzw. anhängen; alles andere (auch Kommentare) bleibt. Atomar, Rechte 600."""
    path = env_path(cfg)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = []
    pending = {k: _shell_value(v) for k, v in updates.items()}
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in pending:
            out.append(f"{key}={pending.pop(key)}")
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in pending.items()]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".config.env.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    os.replace(tmp, path)


def _script(name):
    return BASE / "deploy" / name


def _run_script(args, timeout=60):
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, cwd=str(BASE))
    return p.returncode, (p.stdout + p.stderr).strip()


def on_server(cfg):
    """Nur auf dem Container gibt es Caddy & Co. – lokal (Entwicklung, Tests) wird nichts ausgeführt."""
    return (Path(cfg.home) / "caddy").is_dir() and _script("caddy.sh").exists()


# ---------- Übersicht ----------

def get(cfg):
    env = read_env(cfg)
    cred = smb.read_credentials(cfg.home)
    token_file = Path(cfg.home) / "cloudflare.token"
    backups = sorted(Path(cfg.home, "backups").glob("zeitapp-*.db.gz"))
    last = backups[-1] if backups else None
    return {
        "domain": env.get("ZEITAPP_DOMAIN", ""),
        "lan_only": env.get("ZEITAPP_LAN_ONLY", "").lower() in TRUE,
        "lan_port": env.get("ZEITAPP_LAN_PORT", "8080"),
        "dyndns": {
            "name": env.get("ZEITAPP_DYNDNS_NAME", ""),
            "proxied": env.get("ZEITAPP_DYNDNS_PROXIED", "true").lower() in TRUE,
            "token_set": token_file.exists() and token_file.stat().st_size > 0,
        },
        "backup": {
            "local_count": len(backups),
            "local_last": last.name if last else None,
            "local_last_ts": int(last.stat().st_mtime) if last else None,
            "keep_days": int(env.get("ZEITAPP_BACKUP_DAYS", "30") or 30),
        },
        "smb": {
            "available": smb.available(),
            "share": env.get("ZEITAPP_BACKUP_SMB_SHARE", ""),
            "dir": env.get("ZEITAPP_BACKUP_SMB_DIR", ""),
            "days": int(env.get("ZEITAPP_BACKUP_SMB_DAYS", "90") or 0),
            "user": cred.get("username", ""),
            "workgroup": cred.get("domain", ""),
            "password_set": bool(cred.get("password")),
            "status": smb.load_status(cfg.home),
        },
        "image": {
            "installed": image_installed(),
            "enabled": env.get("ZEITAPP_IMAGE_WEEKLY", "").lower() in TRUE,
            "keep": _int(env.get("ZEITAPP_IMAGE_KEEP"), 4),
            "requested": image_request_file(cfg).exists(),
            "status": image_status(),
        },
        "on_server": on_server(cfg),
    }


# ---------- Domain ----------

def save_domain(cfg, domain):
    domain = (domain or "").strip().lower().rstrip(".")
    if domain.startswith(("http://", "https://")):
        raise ValueError("Nur den Namen eintragen, ohne http:// oder https://")
    if domain and not DOMAIN_RE.match(domain):
        raise ValueError(f"„{domain}“ ist kein gültiger Domainname (z. B. zeiten.example.de)")
    write_env(cfg, {"ZEITAPP_DOMAIN": domain})
    lan_only = read_env(cfg).get("ZEITAPP_LAN_ONLY", "").lower() in TRUE
    if not on_server(cfg):
        return "Gespeichert (kein Server – Caddy nicht neu geladen)"
    code, out = _run_script([str(_script("caddy.sh"))])
    if code != 0:
        raise ValueError("Gespeichert, aber Caddy konnte nicht neu geladen werden: " + out[-400:])
    if lan_only:
        return "Gespeichert. Dieser Server ist auf „nur Heimnetz“ gestellt – die Domain wirkt hier nicht."
    if domain:
        return (f"Gespeichert, Caddy neu geladen. Das Zertifikat für {domain} holt Caddy jetzt selbst – "
                "dafür muss der DNS-Eintrag auf diesen Anschluss zeigen und Port 80/443 freigegeben sein.")
    return "Gespeichert, Caddy neu geladen (ohne Domain: eigenes Zertifikat)"


# ---------- DynDNS (Cloudflare) ----------

def save_dyndns(cfg, name, token=None, proxied=True, remove_token=False):
    """name leer = DynDNS aus. token None/"" = gespeicherten Token behalten."""
    name = (name or "").strip().lower().rstrip(".")
    if name and not DOMAIN_RE.match(name):
        raise ValueError(f"„{name}“ ist kein gültiger DNS-Name")
    token = (token or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if token and not CF_TOKEN_RE.match(token):
        raise ValueError("Der API-Token sieht nicht richtig aus (nur Buchstaben, Ziffern, - und _ – ohne „Bearer“)")
    token_file = Path(cfg.home) / "cloudflare.token"
    if remove_token:
        token_file.unlink(missing_ok=True)
    elif token:
        tmp = token_file.with_name(".cloudflare.token.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(token + "\n")
        os.replace(tmp, token_file)
    write_env(cfg, {"ZEITAPP_DYNDNS_NAME": name, "ZEITAPP_DYNDNS_PROXIED": "true" if proxied else "false"})
    if not name:
        return "Gespeichert – DynDNS ist aus"
    if not token_file.exists():
        return "Gespeichert – es fehlt noch der API-Token, bis dahin passiert nichts"
    return "Gespeichert – der Eintrag wird spätestens in 5 Minuten aktualisiert. „Prüfen“ zeigt den Stand."


def check_dyndns(cfg):
    """dyndns.py --check: zeigt, was gesetzt würde, ändert nichts."""
    if not on_server(cfg):
        return "Prüfen geht nur auf dem Server"
    try:
        code, out = _run_script(["/usr/bin/python3", str(_script("dyndns.py")), "--check"], timeout=40)
    except subprocess.TimeoutExpired:
        return "Cloudflare antwortet nicht (Zeitüberschreitung)"
    out = re.sub(r"^\d{4}-\d{2}-\d{2}T\S+ ", "", out, flags=re.M)   # Zeitstempel der Log-Zeilen weglassen
    return out or ("in Ordnung" if code == 0 else f"Fehler {code}")


# ---------- Backup auf Samba-Freigabe ----------

def save_smb(cfg, share, directory="", user="", password=None, workgroup="", days=90):
    """share leer = Kopie auf die Freigabe aus. password None/"" = gespeichertes behalten."""
    share = (share or "").strip().replace("\\", "/")
    directory = (directory or "").strip().strip("/")
    user, workgroup = (user or "").strip(), (workgroup or "").strip()
    if share and not share.startswith("//"):
        share = "//" + share.lstrip("/")
    if share and not smb.SHARE_RE.match(share):
        raise ValueError("Freigabe bitte als //server/freigabe angeben (z. B. //nas/backup)")
    if not smb.DIR_RE.match(directory) or ".." in directory.split("/"):
        raise ValueError("Ungültiger Unterordner")
    if not smb.USER_RE.match(user) or not smb.USER_RE.match(workgroup):
        raise ValueError("Ungültiger Benutzer bzw. Domäne")
    try:
        days = int(days)
    except (TypeError, ValueError):
        raise ValueError("Aufbewahren: Anzahl Tage als Zahl")
    if not 0 <= days <= 3650:
        raise ValueError("Aufbewahren: 0 bis 3650 Tage (0 = nie löschen)")
    if share and not user:
        raise ValueError("Benutzer für die Freigabe fehlt")
    write_env(cfg, {"ZEITAPP_BACKUP_SMB_SHARE": share, "ZEITAPP_BACKUP_SMB_DIR": directory,
                    "ZEITAPP_BACKUP_SMB_DAYS": str(days)})
    if share:
        smb.write_credentials(cfg.home, user, password if password else None, workgroup)
    else:
        smb.credentials_file(cfg.home).unlink(missing_ok=True)
    return "Gespeichert" if share else "Gespeichert – Kopie auf die Freigabe ist aus"


def test_smb(cfg):
    env = read_env(cfg)
    share = env.get("ZEITAPP_BACKUP_SMB_SHARE", "")
    if not share:
        raise ValueError("Keine Freigabe eingetragen")
    return smb.test(cfg.home, share, env.get("ZEITAPP_BACKUP_SMB_DIR", ""))


def backup_now(cfg):
    """Sicherung wie der nächtliche Cronjob: lokal und – falls eingerichtet – auf die Freigabe."""
    from . import backup
    env = read_env(cfg)
    final = backup.backup(cfg.db_path, Path(cfg.home) / "backups", int(env.get("ZEITAPP_BACKUP_DAYS", "30") or 30),
                          tz=cfg.tz)
    ok, msg = backup.copy_to_share(cfg.home, env, final)
    if ok is None:
        return f"Lokal gesichert: {final.name}"
    if not ok:
        raise ValueError(f"Lokal gesichert ({final.name}), aber nicht auf die Freigabe: {msg}")
    return f"Gesichert: {msg}"


# ---------- Wöchentliches System-Image (Raspberry Pi) ----------

def _int(v, default):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def image_installed():
    return IMAGE_SCRIPT.exists() and IMAGE_PATH_UNIT.exists()


def image_request_file(cfg):
    return Path(cfg.home) / "backups" / ".image-request"


def image_status():
    """Vom Root-Skript geschrieben: {ts, state: running|ok|error, ok, message}."""
    try:
        st = json.loads(IMAGE_STATUS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    # Läuft seit über 6 Stunden „running“, ist der Durchgang abgestürzt (Strom weg o. Ä.)
    if st.get("state") == "running" and time.time() - st.get("ts", 0) > 6 * 3600:
        st.update(state="error", ok=False, message="Abgebrochen (Neustart oder Stromausfall während des Images)")
    return st


def save_image(cfg, enabled, keep=4):
    keep = _int(keep, None)
    if keep is None or not 1 <= keep <= 52:
        raise ValueError("Aufbewahren: 1 bis 52 Images")
    if enabled and not read_env(cfg).get("ZEITAPP_BACKUP_SMB_SHARE"):
        raise ValueError("Zuerst oben das Netzlaufwerk eintragen – dorthin wird das Image geschrieben")
    write_env(cfg, {"ZEITAPP_IMAGE_WEEKLY": "true" if enabled else "false", "ZEITAPP_IMAGE_KEEP": str(keep)})
    if not enabled:
        return "Gespeichert – wöchentliches Image ist aus"
    if not image_installed():
        return "Gespeichert – es fehlt noch die einmalige Einrichtung als root (pi-image-setup.sh)"
    return f"Gespeichert – jeden Montag um 02:00 wird ein Image erstellt, die neuesten {keep} bleiben"


def image_now(cfg):
    """Root-Dienst über eine Auslöser-Datei starten (zeitapp-image.path) – die App selbst hat keine Root-Rechte."""
    if not image_installed():
        raise ValueError("Das System-Image ist auf diesem Server nicht eingerichtet (nur Raspberry Pi, pi-image-setup.sh)")
    if not read_env(cfg).get("ZEITAPP_BACKUP_SMB_SHARE"):
        raise ValueError("Zuerst das Netzlaufwerk eintragen")
    st = image_status()
    if st and st.get("state") == "running":
        raise ValueError("Es wird gerade schon ein Image erstellt")
    req = image_request_file(cfg)
    req.parent.mkdir(parents=True, exist_ok=True)
    req.touch()
    return ("Image wird erstellt – das dauert etwa 20–40 Minuten. Die Zeiterfassung ist dabei wenige Minuten "
            "nicht erreichbar.")
