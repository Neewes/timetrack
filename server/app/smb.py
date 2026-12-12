"""Sicherungen auf eine Samba-/Windows-Freigabe kopieren – mit smbclient, ohne etwas einzuhängen
(im unprivilegierten Container darf der App-Benutzer kein CIFS mounten).

Einstellungen (config.env, gesetzt über die Server-Einstellungen der Web-App):
  ZEITAPP_BACKUP_SMB_SHARE   //nas/backup        (leer = aus)
  ZEITAPP_BACKUP_SMB_DIR     zeitapp             Unterordner, wird angelegt
  ZEITAPP_BACKUP_SMB_DAYS    90                  ältere Sicherungen dort löschen (0 = nie)
Anmeldung: <home>/smb.credentials (Rechte 600, Format von „smbclient -A“: username/password/domain).
"""
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

SHARE_RE = re.compile(r"^//[A-Za-z0-9._-]+(:\d{1,5})?/[^/\\\"';\n\r\t]{1,80}$")
DIR_RE = re.compile(r"^[^\\\"';\n\r\t]{0,200}$")
USER_RE = re.compile(r"^[^\n\r\"';]{0,100}$")
FILE_RE = re.compile(r"^\s+(zeitapp-(\d{4}-\d{2}-\d{2})_\d{6}\.db\.gz)\s")
TIMEOUT = 60


class SmbError(Exception):
    """Freigabe nicht erreichbar, Anmeldung falsch o. Ä. – die Meldung ist für Menschen gedacht."""


def available():
    return shutil.which("smbclient") is not None


def credentials_file(home):
    return Path(home) / "smb.credentials"


def status_file(home):
    return Path(home) / "backups" / "smb-status.json"


def write_credentials(home, user, password, workgroup=""):
    """Anmeldedaten für smbclient -A ablegen (nur der App-Benutzer darf lesen). password=None = altes behalten."""
    path = credentials_file(home)
    old = read_credentials(home)
    if password is None:
        password = old.get("password", "")
    for v in (user, password, workgroup):
        if "\n" in v or "\r" in v:
            raise ValueError("Zeilenumbrüche sind in Benutzer, Passwort und Domäne nicht erlaubt")
    tmp = path.with_name(".smb.credentials.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"username = {user}\npassword = {password}\n")
        if workgroup:
            f.write(f"domain = {workgroup}\n")
    os.replace(tmp, path)


def read_credentials(home):
    result = {}
    try:
        for line in credentials_file(home).read_text(encoding="utf-8").splitlines():
            k, _, v = line.partition("=")
            if _:
                result[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    return result


def _dirs(directory):
    return [p for p in directory.replace("\\", "/").split("/") if p.strip()]


def _run(home, share, commands):
    """smbclient mit einer Befehlsfolge ausführen; liefert die Ausgabe oder wirft SmbError."""
    if not available():
        raise SmbError("smbclient ist auf dem Server nicht installiert (einmalig als root: apt install smbclient)")
    if not credentials_file(home).exists():
        raise SmbError("Noch keine Anmeldedaten für die Freigabe gespeichert")
    try:
        p = subprocess.run(["smbclient", share, "-A", str(credentials_file(home)), "-c", "; ".join(commands)],
                           capture_output=True, text=True, timeout=TIMEOUT, env={**os.environ, "LC_ALL": "C"})
    except subprocess.TimeoutExpired:
        raise SmbError(f"Keine Antwort von {share} (Zeitüberschreitung nach {TIMEOUT} s)")
    out = (p.stdout + p.stderr).strip()
    err = _explain(out)
    if p.returncode != 0 or err:
        raise SmbError(err or f"smbclient meldet Fehler {p.returncode}: {out[-300:]}")
    return out


def _explain(out):
    """Bekannte smbclient-Fehler in Klartext übersetzen."""
    known = [
        ("NT_STATUS_LOGON_FAILURE", "Anmeldung fehlgeschlagen – Benutzer oder Passwort falsch"),
        ("NT_STATUS_ACCESS_DENIED", "Zugriff verweigert – der Benutzer darf dort nicht schreiben"),
        ("NT_STATUS_BAD_NETWORK_NAME", "Freigabe nicht gefunden – Name hinter dem Server prüfen"),
        ("NT_STATUS_HOST_UNREACHABLE", "Server nicht erreichbar"),
        ("NT_STATUS_IO_TIMEOUT", "Server nicht erreichbar (Zeitüberschreitung)"),
        ("NT_STATUS_CONNECTION_REFUSED", "Server lehnt die Verbindung ab – läuft dort Samba/Dateifreigabe?"),
        ("NT_STATUS_UNSUCCESSFUL", "Server nicht gefunden – Name bzw. IP-Adresse prüfen"),
        ("NT_STATUS_RESOURCE_NAME_NOT_FOUND", "Servername nicht gefunden – besser die IP-Adresse eintragen"),
        ("NT_STATUS_DISK_FULL", "Auf der Freigabe ist kein Platz mehr"),
        ("NT_STATUS_OBJECT_PATH_NOT_FOUND", "Unterordner nicht gefunden"),
    ]
    for code, text in known:
        if code in out:
            return text
    return None


def _run_mkdirs(home, share, directory, more):
    """Unterordner Stufe für Stufe anlegen. smbclient bricht eine Befehlsfolge beim ersten Fehler ab –
    „mkdir“ auf einen vorhandenen Ordner ist einer. Deshalb erst wechseln; nur wenn das scheitert, anlegen."""
    parts = _dirs(directory)
    for i in range(len(parts)):
        try:
            _run(home, share, [f'cd "{p}"' for p in parts[:i + 1]])
        except SmbError as e:
            if "Unterordner nicht gefunden" not in str(e) and "NT_STATUS_OBJECT_NAME_NOT_FOUND" not in str(e):
                raise
            _run(home, share, [f'cd "{p}"' for p in parts[:i]] + [f'mkdir "{parts[i]}"'])
    return _run(home, share, [f'cd "{p}"' for p in parts] + more)


def test(home, share, directory):
    """Verbindung, Anmeldung und Schreibrecht prüfen: Ordner anlegen, Testdatei schreiben und wieder löschen."""
    probe = Path(home) / "backups" / ".smb-test"
    probe.parent.mkdir(parents=True, exist_ok=True)
    probe.write_text(f"Zeitapp-Verbindungstest {datetime.now().isoformat(timespec='seconds')}\n")
    try:
        _run_mkdirs(home, share, directory, [f'put "{probe}" ".zeitapp-test"', 'del ".zeitapp-test"'])
    finally:
        probe.unlink(missing_ok=True)
    where = share + ("/" + "/".join(_dirs(directory)) if _dirs(directory) else "")
    return f"Verbindung in Ordnung – {where} ist beschreibbar"


def upload(home, share, directory, local_file, keep_days=90):
    """Sicherung hochladen und dort Sicherungen löschen, die älter als keep_days sind. Liefert eine Meldung."""
    local_file = Path(local_file)
    out = _run_mkdirs(home, share, directory, [f'put "{local_file}" "{local_file.name}"', "ls"])
    deleted = []
    if keep_days and keep_days > 0:
        cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - keep_days * 86400))
        old = [m.group(1) for line in out.splitlines() if (m := FILE_RE.match(line)) and m.group(2) < cutoff]
        if old:
            _run(home, share, [f'cd "{p}"' for p in _dirs(directory)] + [f'del "{n}"' for n in old])
            deleted = old
    msg = f"{local_file.name} nach {share} kopiert"
    if deleted:
        msg += f", {len(deleted)} alte Sicherung(en) dort gelöscht"
    return msg


def save_status(home, ok, message):
    path = status_file(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ts": int(time.time()), "ok": ok, "message": message}, ensure_ascii=False))


def load_status(home):
    try:
        return json.loads(status_file(home).read_text())
    except (FileNotFoundError, ValueError):
        return None
