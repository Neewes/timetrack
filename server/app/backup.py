"""Sicherung der SQLite-Datei (konsistent über die Backup-API, auch während der Dienst läuft) – lokal und,
wenn in den Server-Einstellungen eingerichtet, zusätzlich auf eine Samba-Freigabe (app/smb.py).

Aufruf: python3 -m app.backup [ZIELORDNER] [TAGE_AUFHEBEN]
"""
import gzip
import os
import shutil
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import smb
from .config import BASE


def backup(db_path, target_dir, keep_days=30, tz=None):
    """tz: Zeitzone für den Dateinamen – Cronjob und „Jetzt sichern“ in der App sollen gleich heißen."""
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(tz).strftime("%Y-%m-%d_%H%M%S")
    tmp = target_dir / f".zeitapp-{stamp}.db"
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    dst = sqlite3.connect(tmp)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    final = target_dir / f"zeitapp-{stamp}.db.gz"
    with open(tmp, "rb") as f, gzip.open(final, "wb") as g:
        shutil.copyfileobj(f, g)
    tmp.unlink()
    os.chmod(final, 0o600)
    cutoff = time.time() - keep_days * 86400
    for old in target_dir.glob("zeitapp-*.db.gz"):
        if old.stat().st_mtime < cutoff:
            old.unlink()
    return final


def copy_to_share(home, env, final):
    """Sicherung auf die Freigabe kopieren. (None, "") = nicht eingerichtet, sonst (ok, Meldung).
    Ergebnis steht danach in backups/smb-status.json (Anzeige in den Server-Einstellungen)."""
    share = env.get("ZEITAPP_BACKUP_SMB_SHARE", "")
    if not share:
        return None, ""
    try:
        msg = smb.upload(home, share, env.get("ZEITAPP_BACKUP_SMB_DIR", ""), final,
                         int(env.get("ZEITAPP_BACKUP_SMB_DAYS", "90") or 0))
        ok = True
    except smb.SmbError as e:
        msg, ok = str(e), False
    smb.save_status(home, ok, msg)
    return ok, msg


if __name__ == "__main__":
    db_path = os.environ.get("ZEITAPP_DB", str(BASE / "data" / "zeitapp.db"))
    target = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("ZEITAPP_BACKUPS", str(BASE / "backups"))
    keep = int(sys.argv[2]) if len(sys.argv) > 2 else int(os.environ.get("ZEITAPP_BACKUP_DAYS", "30"))
    final = backup(db_path, target, keep, ZoneInfo(os.environ.get("ZEITAPP_TZ", "Europe/Berlin")))
    print(final)
    ok, msg = copy_to_share(os.environ.get("ZEITAPP_HOME", "/srv/zeitapp"), os.environ, final)
    if ok is not None:
        print(("Freigabe: " if ok else "FEHLER Freigabe: ") + msg, file=sys.stdout if ok else sys.stderr)
        if not ok:
            sys.exit(1)
