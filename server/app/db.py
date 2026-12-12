"""SQLite-Zugriff: Schema, Benutzer, Kunden, Einträge, Timer.

Zeiten werden als Unix-Sekunden (UTC) gespeichert. Ein laufender Timer ist ein
Eintrag ohne end_ts. Jeder Eintrag gehört einem Benutzer. Pro Benutzer dürfen mehrere
Timer gleichzeitig laufen, aber höchstens einer pro Kunde (partieller Unique-Index).

Funktionen mit Parameter user_id filtern auf diesen Benutzer; user_id=None heißt „alle“
(nur für Admins – die Rechteprüfung macht api.py).
"""
import hashlib
import hmac
import logging
import re
import secrets
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path

log = logging.getLogger("zeitapp")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT    NOT NULL,
    display_name  TEXT    NOT NULL DEFAULT '',
    password_hash TEXT    NOT NULL,
    is_admin      INTEGER NOT NULL DEFAULT 0,
    active        INTEGER NOT NULL DEFAULT 1,
    created_ts    INTEGER NOT NULL,
    news_seen     TEXT    NOT NULL DEFAULT ''       -- zuletzt gelesene „Neu in dieser Version“-Kennung
);
CREATE UNIQUE INDEX IF NOT EXISTS users_username ON users(username COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS sessions (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash  TEXT    NOT NULL UNIQUE,
    created_ts  INTEGER NOT NULL,
    last_ts     INTEGER NOT NULL,
    expires_ts  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS api_tokens (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name        TEXT    NOT NULL DEFAULT '',
    token_hash  TEXT    NOT NULL UNIQUE,
    hint        TEXT    NOT NULL DEFAULT '',      -- Anfang des Tokens zum Wiedererkennen
    created_ts  INTEGER NOT NULL,
    last_ts     INTEGER
);

CREATE TABLE IF NOT EXISTS customers (
    id          INTEGER PRIMARY KEY,
    name        TEXT    NOT NULL,
    color       INTEGER NOT NULL DEFAULT 0,
    note        TEXT    NOT NULL DEFAULT '',
    number      TEXT    NOT NULL DEFAULT '',      -- Kundennummer (frei, z. B. „1023“ oder „K-1023“), '' = keine
    created_ts  INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS customers_name ON customers(name COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS entries (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    start_ts    INTEGER NOT NULL,
    end_ts      INTEGER,
    duration_s  INTEGER,
    note        TEXT    NOT NULL DEFAULT '',
    source      TEXT    NOT NULL DEFAULT '',
    booked_ts   INTEGER,                          -- Zeitpunkt „als gebucht markiert“, NULL = ungebucht
    CHECK (end_ts IS NULL OR end_ts >= start_ts)
);
CREATE INDEX IF NOT EXISTS entries_customer ON entries(customer_id, start_ts);
CREATE INDEX IF NOT EXISTS entries_start ON entries(start_ts);
"""
# Indizes auf entries.user_id legt migrate() an – ältere Datenbanken haben die Spalte erst danach.
USER_INDEXES = """
CREATE INDEX IF NOT EXISTS entries_user ON entries(user_id, start_ts);
CREATE UNIQUE INDEX IF NOT EXISTS entries_running_user_customer ON entries(user_id, customer_id) WHERE end_ts IS NULL;
"""

COLORS = 8  # Anzahl der Kundenfarben (gleiche Palette wie die bisherige App)
MAX_NOTE = 2000  # Zeichen pro Notiz
SESSION_DAYS = 90  # Anmeldung in der Web-App bleibt so lange gültig (verlängert sich bei Benutzung)
MIN_PASSWORD = 8
TOUCH_EVERY = 3600  # „zuletzt benutzt“ höchstens stündlich schreiben


class Conflict(Exception):
    """Aktion nicht möglich, weil der Zustand nicht passt (HTTP 409)."""


class NotFound(Exception):
    """Objekt existiert nicht (HTTP 404)."""


class Forbidden(Exception):
    """Keine Berechtigung (HTTP 403)."""


def now():
    return int(time.time())


@contextmanager
def transaction(con):
    """Schreibvorgang als Ganzes: liest und schreibt, ohne dass eine parallele Anfrage dazwischenfunkt
    (z. B. Notiz speichern und gleichzeitig Stopp tippen)."""
    con.execute("BEGIN IMMEDIATE")
    try:
        yield
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise


def clean_note(note, what="Notiz"):
    note = "" if note is None else str(note).strip()
    if len(note) > MAX_NOTE:
        raise ValueError(f"{what} ist zu lang (max. {MAX_NOTE} Zeichen)")
    return note


def sort_key(name):
    """Alphabetische Sortierung: Groß/klein egal, Umlaute wie Grundbuchstaben (Ä → A),
    Zahlen nach Wert („Kunde 2“ vor „Kunde 10“). Gilt für alle Listen, die die API ausgibt."""
    base = unicodedata.normalize("NFKD", name.casefold())
    base = "".join(c for c in base if not unicodedata.combining(c)).replace("ß", "ss")
    return re.sub(r"\d+", lambda m: m.group().zfill(12), base), name


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=10, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA busy_timeout = 10000")
    return con


def init(path, admin_user="admin", admin_password=None):
    """Schema anlegen und migrieren. Gibt es noch keinen Benutzer, wird ein Admin angelegt
    (Passwort aus admin_password, sonst zufällig – dann steht es einmalig im Log)."""
    con = connect(path)
    con.execute("PRAGMA journal_mode = WAL")
    con.executescript(SCHEMA)
    migrate(con, admin_user, admin_password)
    con.close()


def migrate(con, admin_user="admin", admin_password=None):
    """Bestehende Datenbanken erweitern (idempotent)."""
    cols = {r["name"] for r in con.execute("PRAGMA table_info(entries)")}
    if "booked_ts" not in cols:  # Buchungsstatus: vorhandene Einträge gelten als ungebucht
        con.execute("ALTER TABLE entries ADD COLUMN booked_ts INTEGER")
    if "news_seen" not in {r["name"] for r in con.execute("PRAGMA table_info(users)")}:
        con.execute("ALTER TABLE users ADD COLUMN news_seen TEXT NOT NULL DEFAULT ''")
    if "number" not in {r["name"] for r in con.execute("PRAGMA table_info(customers)")}:
        con.execute("ALTER TABLE customers ADD COLUMN number TEXT NOT NULL DEFAULT ''")
    # Kundennummer eindeutig, sofern vergeben (hier statt in SCHEMA: ältere Datenbanken haben die Spalte erst jetzt)
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS customers_number ON customers(number COLLATE NOCASE) WHERE number != ''")
    # früher durfte nur ein Timer insgesamt laufen, dann einer pro Kunde – jetzt einer pro Benutzer und Kunde
    con.execute("DROP INDEX IF EXISTS entries_one_running")
    con.execute("DROP INDEX IF EXISTS entries_running_customer")
    if not con.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        password = admin_password or secrets.token_urlsafe(12)
        create_user(con, admin_user or "admin", password, is_admin=True, display_name="Admin")
        if not admin_password:
            log.warning("Erster Admin „%s“ angelegt – Startpasswort: %s (bitte nach der Anmeldung ändern)",
                        admin_user or "admin", password)
    if "user_id" not in cols:
        _add_entry_owner(con)
    con.executescript(USER_INDEXES)


def _add_entry_owner(con):
    """Einträge bekommen einen Besitzer: alle vorhandenen gehören dem ersten Admin. SQLite kann eine
    NOT-NULL-Spalte mit Fremdschlüssel nicht nachträglich anfügen, deshalb wird die Tabelle neu aufgebaut."""
    owner = con.execute("SELECT id FROM users WHERE is_admin = 1 ORDER BY id LIMIT 1").fetchone()["id"]
    table = re.search(r"CREATE TABLE IF NOT EXISTS entries \((.*?)\n\);", SCHEMA, re.S).group(1)
    con.execute("PRAGMA foreign_keys = OFF")
    try:
        with transaction(con):
            con.execute(f"CREATE TABLE entries_neu ({table})")
            con.execute("""INSERT INTO entries_neu(id, user_id, customer_id, start_ts, end_ts, duration_s, note, source, booked_ts)
                           SELECT id, ?, customer_id, start_ts, end_ts, duration_s, note, source, booked_ts FROM entries""",
                        (owner,))
            con.execute("DROP TABLE entries")
            con.execute("ALTER TABLE entries_neu RENAME TO entries")
            con.execute("CREATE INDEX IF NOT EXISTS entries_customer ON entries(customer_id, start_ts)")
            con.execute("CREATE INDEX IF NOT EXISTS entries_start ON entries(start_ts)")
    finally:
        con.execute("PRAGMA foreign_keys = ON")


# ---------- Passwörter und Tokens ----------

def hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, maxmem=64 * 1024 * 1024)
    return f"scrypt$16384$8$1${salt.hex()}${digest.hex()}"


def check_password(password, stored):
    try:
        algo, n, r, p, salt, digest = stored.split("$")
        if algo != "scrypt":
            return False
        calc = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                              maxmem=64 * 1024 * 1024)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(calc.hex(), digest)


_DUMMY_HASH = hash_password("kein-benutzer")  # gleiche Rechenzeit, auch wenn der Benutzer nicht existiert


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


# ---------- Benutzer ----------

def _user(row):
    return {"id": row["id"], "username": row["username"], "display_name": row["display_name"] or row["username"],
            "is_admin": bool(row["is_admin"]), "active": bool(row["active"]), "created": row["created_ts"],
            "news_seen": row["news_seen"]}


def _clean_username(name):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Benutzername fehlt")
    name = name.strip()
    if not re.fullmatch(r"[\w.@-]{2,50}", name):
        raise ValueError("Benutzername: 2–50 Zeichen, nur Buchstaben, Ziffern und . _ - @ (keine Leerzeichen)")
    return name


def _clean_display(name, fallback):
    name = " ".join(str(name or "").split()) or fallback
    if len(name) > 100:
        raise ValueError("Name ist zu lang (max. 100 Zeichen)")
    return name


def _check_password_rules(password):
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        raise ValueError(f"Passwort muss mindestens {MIN_PASSWORD} Zeichen lang sein")
    if len(password) > 200:
        raise ValueError("Passwort ist zu lang")
    return password


def list_users(con):
    rows = con.execute("""
        SELECT u.*, (SELECT COUNT(*) FROM entries e WHERE e.user_id = u.id) AS entry_count,
               (SELECT MAX(last_ts) FROM sessions s WHERE s.user_id = u.id) AS last_seen
        FROM users u""").fetchall()
    result = []
    for r in rows:
        u = _user(r)
        u.update(entry_count=r["entry_count"], last_seen=r["last_seen"])
        result.append(u)
    return sorted(result, key=lambda u: sort_key(u["display_name"]))


def set_news_seen(con, uid, news_id):
    if not isinstance(news_id, str) or not 0 < len(news_id) <= 40:
        raise ValueError("id fehlt oder ist zu lang")
    con.execute("UPDATE users SET news_seen = ? WHERE id = ?", (news_id, uid))


def get_user(con, uid):
    row = con.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    if not row:
        raise NotFound(f"Benutzer {uid} nicht gefunden")
    return _user(row)


def create_user(con, username, password, is_admin=False, display_name=""):
    username = _clean_username(username)
    _check_password_rules(password)
    if con.execute("SELECT 1 FROM users WHERE username = ? COLLATE NOCASE", (username,)).fetchone():
        raise Conflict(f"Benutzer „{username}“ gibt es schon")
    cur = con.execute("""INSERT INTO users(username, display_name, password_hash, is_admin, active, created_ts)
                         VALUES (?, ?, ?, ?, 1, ?)""",
                      (username, _clean_display(display_name, username), hash_password(password),
                       int(bool(is_admin)), now()))
    return get_user(con, cur.lastrowid)


def _other_active_admins(con, uid):
    return con.execute("SELECT COUNT(*) FROM users WHERE is_admin = 1 AND active = 1 AND id != ?",
                       (uid,)).fetchone()[0]


def update_user(con, uid, username=None, display_name=None, is_admin=None, active=None):
    with transaction(con):
        u = get_user(con, uid)
        if u["is_admin"] and u["active"] and (is_admin is False or active is False) and not _other_active_admins(con, uid):
            raise Conflict("Das ist der letzte aktive Admin – zuerst einen anderen Benutzer zum Admin machen")
        if username is not None:
            username = _clean_username(username)
            if con.execute("SELECT 1 FROM users WHERE username = ? COLLATE NOCASE AND id != ?", (username, uid)).fetchone():
                raise Conflict(f"Benutzer „{username}“ gibt es schon")
            con.execute("UPDATE users SET username = ? WHERE id = ?", (username, uid))
        if display_name is not None:
            con.execute("UPDATE users SET display_name = ? WHERE id = ?",
                        (_clean_display(display_name, username or u["username"]), uid))
        if is_admin is not None:
            con.execute("UPDATE users SET is_admin = ? WHERE id = ?", (int(is_admin), uid))
        if active is not None:
            con.execute("UPDATE users SET active = ? WHERE id = ?", (int(active), uid))
            if not active:  # abmelden: Sitzungen und API-Tokens gelten sofort nicht mehr
                con.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
                con.execute("DELETE FROM api_tokens WHERE user_id = ?", (uid,))
    return get_user(con, uid)


def set_password(con, uid, password, keep_session=None):
    """Neues Passwort; alle Sitzungen außer keep_session (Hash) werden beendet."""
    get_user(con, uid)
    _check_password_rules(password)
    with transaction(con):
        con.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), uid))
        con.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash IS NOT ?", (uid, keep_session))


def verify_user_password(con, uid, password):
    row = con.execute("SELECT password_hash FROM users WHERE id = ?", (uid,)).fetchone()
    return bool(row) and check_password(password or "", row["password_hash"])


def authenticate(con, username, password):
    """Benutzer bei richtigem Passwort, sonst None (auch bei deaktiviertem Benutzer)."""
    row = con.execute("SELECT * FROM users WHERE username = ? COLLATE NOCASE",
                      (str(username or "").strip(),)).fetchone()
    ok = check_password(str(password or ""), row["password_hash"] if row else _DUMMY_HASH)
    if not row or not ok or not row["active"]:
        return None
    return _user(row)


def create_session(con, uid):
    token = secrets.token_urlsafe(32)
    t = now()
    con.execute("DELETE FROM sessions WHERE expires_ts < ?", (t,))  # Abgelaufene nebenbei aufräumen
    con.execute("INSERT INTO sessions(user_id, token_hash, created_ts, last_ts, expires_ts) VALUES (?, ?, ?, ?, ?)",
                (uid, token_hash(token), t, t, t + SESSION_DAYS * 86400))
    return token


def delete_session(con, hashed):
    con.execute("DELETE FROM sessions WHERE token_hash = ?", (hashed,))


def user_for_token(con, token):
    """(Benutzer, Art) zu einem Sitzungs- oder API-Token, sonst (None, None)."""
    h, t = token_hash(token), now()
    row = con.execute("""SELECT u.*, s.id AS sid, s.last_ts AS used FROM sessions s JOIN users u ON u.id = s.user_id
                         WHERE s.token_hash = ? AND s.expires_ts > ? AND u.active = 1""", (h, t)).fetchone()
    if row:
        if t - row["used"] > TOUCH_EVERY:  # Anmeldung verlängert sich, solange die App benutzt wird
            con.execute("UPDATE sessions SET last_ts = ?, expires_ts = ? WHERE id = ?",
                        (t, t + SESSION_DAYS * 86400, row["sid"]))
        return _user(row), "session"
    row = con.execute("""SELECT u.*, a.id AS tid, a.last_ts AS used FROM api_tokens a JOIN users u ON u.id = a.user_id
                         WHERE a.token_hash = ? AND u.active = 1""", (h,)).fetchone()
    if row:
        if t - (row["used"] or 0) > TOUCH_EVERY:
            con.execute("UPDATE api_tokens SET last_ts = ? WHERE id = ?", (t, row["tid"]))
        return _user(row), "api_token"
    return None, None


def first_admin(con):
    """Für die alten gemeinsamen Tokens aus ZEITAPP_TOKENS: der älteste aktive Admin."""
    row = con.execute("SELECT * FROM users WHERE is_admin = 1 AND active = 1 ORDER BY id LIMIT 1").fetchone()
    return _user(row) if row else None


def list_api_tokens(con, uid):
    return [{"id": r["id"], "name": r["name"], "hint": r["hint"], "created": r["created_ts"], "last_used": r["last_ts"]}
            for r in con.execute("SELECT * FROM api_tokens WHERE user_id = ? ORDER BY id", (uid,))]


def create_api_token(con, uid, name):
    name = " ".join(str(name or "").split())[:100] or "Token"
    token = "zt_" + secrets.token_urlsafe(24)
    cur = con.execute("INSERT INTO api_tokens(user_id, name, token_hash, hint, created_ts) VALUES (?, ?, ?, ?, ?)",
                      (uid, name, token_hash(token), token[:7] + "…", now()))
    return next(t for t in list_api_tokens(con, uid) if t["id"] == cur.lastrowid), token


def delete_api_token(con, uid, tid):
    if not con.execute("DELETE FROM api_tokens WHERE id = ? AND user_id = ?", (tid, uid)).rowcount:
        raise NotFound(f"Token {tid} nicht gefunden")
    return {"deleted": tid}


def _customer(row):
    return {"id": row["id"], "name": row["name"], "number": row["number"], "color": row["color"],
            "note": row["note"], "created": row["created_ts"]}


def _entry(row):
    e = {"id": row["id"], "user_id": row["user_id"], "customer_id": row["customer_id"], "start": row["start_ts"],
         "end": row["end_ts"], "duration_s": row["duration_s"], "note": row["note"],
         "source": row["source"], "running": row["end_ts"] is None,
         "booked": row["booked_ts"] is not None, "booked_at": row["booked_ts"]}
    keys = row.keys()
    if "customer_name" in keys:
        e["customer"] = row["customer_name"]
    if "customer_number" in keys:
        e["customer_number"] = row["customer_number"]
    if "user_name" in keys:
        e["user"] = row["user_name"]
    return e


ENTRY_SELECT = """SELECT e.*, c.name AS customer_name, c.number AS customer_number, COALESCE(NULLIF(u.display_name, ''), u.username) AS user_name
                  FROM entries e JOIN customers c ON c.id = e.customer_id JOIN users u ON u.id = e.user_id"""


def _user_filter(user_id, col="e.user_id"):
    return ("", []) if user_id is None else (f" AND {col} = ?", [user_id])


# ---------- Kunden (gemeinsam für alle Benutzer) ----------

def list_customers(con, user_id=None, me=None):
    """Alle Kunden; Summen und „zuletzt benutzt“ nur aus den Einträgen von user_id (None = alle).
    my_last_used: letzter eigener Start von me – für „Zuletzt verwendet“ auf der Startseite."""
    cond, args = _user_filter(user_id)
    rows = con.execute(f"""
        SELECT c.*, COALESCE(SUM(e.duration_s), 0) AS total_s, COUNT(e.id) AS entry_count,
               COALESCE(SUM(CASE WHEN e.booked_ts IS NULL THEN e.duration_s END), 0) AS unbooked_s,
               MAX(e.start_ts) AS last_used,
               (SELECT COUNT(*) FROM entries x WHERE x.customer_id = c.id) AS all_entry_count,
               (SELECT MAX(m.start_ts) FROM entries m WHERE m.customer_id = c.id AND m.user_id = ?) AS my_last_used
        FROM customers c LEFT JOIN entries e ON e.customer_id = c.id{cond}
        GROUP BY c.id""", [me] + args).fetchall()
    result = []
    for r in rows:
        c = _customer(r)
        c.update(total_s=r["total_s"], unbooked_s=r["unbooked_s"], entry_count=r["entry_count"],
                 last_used=r["last_used"], all_entry_count=r["all_entry_count"],
                 my_last_used=r["my_last_used"])
        result.append(c)
    return sorted(result, key=lambda c: sort_key(c["name"]))


def get_customer(con, cid):
    row = con.execute("SELECT * FROM customers WHERE id = ?", (cid,)).fetchone()
    if not row:
        raise NotFound(f"Kunde {cid} nicht gefunden")
    return _customer(row)


def find_customer_by_name(con, name):
    """Kunde nach Name – passt keiner, nach Kundennummer (Kurzbefehle dürfen auch die Nummer schicken)."""
    name = " ".join(name.split())
    row = con.execute("SELECT * FROM customers WHERE name = ? COLLATE NOCASE", (name,)).fetchone() or \
        con.execute("SELECT * FROM customers WHERE number = ? COLLATE NOCASE AND number != ''", (name,)).fetchone()
    if not row:
        raise NotFound(f"Kunde „{name}“ nicht gefunden")
    return _customer(row)


def _clean_name(name):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Name fehlt")
    name = " ".join(name.split())
    if len(name) > 100:
        raise ValueError("Name ist zu lang (max. 100 Zeichen)")
    return name


def _clean_number(number):
    """Kundennummer: frei wählbarer Text (Ziffern, Buchstaben, Bindestrich …), leer = keine."""
    if number is None:
        return ""
    if isinstance(number, (int, float)) and not isinstance(number, bool):
        number = str(int(number)) if float(number).is_integer() else str(number)
    if not isinstance(number, str):
        raise ValueError("Kundennummer muss Text sein")
    number = " ".join(number.split())
    if len(number) > 30:
        raise ValueError("Kundennummer ist zu lang (max. 30 Zeichen)")
    return number


def _check_unique(con, name, exclude_id=None):
    row = con.execute("SELECT id FROM customers WHERE name = ? COLLATE NOCASE AND id IS NOT ?",
                      (name, exclude_id)).fetchone()
    if row:
        raise Conflict(f"Kunde „{name}“ gibt es schon")


def _check_unique_number(con, number, exclude_id=None):
    if not number:
        return
    row = con.execute("SELECT name FROM customers WHERE number = ? COLLATE NOCASE AND id IS NOT ?",
                      (number, exclude_id)).fetchone()
    if row:
        raise Conflict(f"Kundennummer „{number}“ hat schon „{row['name']}“")


def create_customer(con, name, color=None, note="", number=""):
    name = _clean_name(name)
    number = _clean_number(number)
    _check_unique(con, name)
    _check_unique_number(con, number)
    if color is None:  # nächste Farbe reihum
        color = con.execute("SELECT COUNT(*) FROM customers").fetchone()[0] % COLORS
    cur = con.execute("INSERT INTO customers(name, number, color, note, created_ts) VALUES (?, ?, ?, ?, ?)",
                      (name, number, int(color) % COLORS, clean_note(note), now()))
    return get_customer(con, cur.lastrowid)


def update_customer(con, cid, name=None, color=None, note=None, number=None):
    get_customer(con, cid)
    if name is not None:
        name = _clean_name(name)
        _check_unique(con, name, cid)
        con.execute("UPDATE customers SET name = ? WHERE id = ?", (name, cid))
    if number is not None:
        number = _clean_number(number)
        _check_unique_number(con, number, cid)
        con.execute("UPDATE customers SET number = ? WHERE id = ?", (number, cid))
    if color is not None:
        con.execute("UPDATE customers SET color = ? WHERE id = ?", (int(color) % COLORS, cid))
    if note is not None:
        con.execute("UPDATE customers SET note = ? WHERE id = ?", (clean_note(note), cid))
    return get_customer(con, cid)


def delete_customer(con, cid, force=False):
    """Löscht den Kunden – mit force samt den Einträgen aller Benutzer."""
    get_customer(con, cid)
    count = con.execute("SELECT COUNT(*) FROM entries WHERE customer_id = ?", (cid,)).fetchone()[0]
    if count and not force:
        raise Conflict(f"Kunde hat {count} Einträge – zum Löschen samt Einträgen ?force=1 anhängen")
    con.execute("DELETE FROM customers WHERE id = ?", (cid,))
    return {"deleted": cid, "entries_deleted": count}


# ---------- Einträge ----------

def list_entries(con, customer_id=None, start=None, end=None, limit=None, booked=None, user_id=None):
    cond, args = _user_filter(user_id)
    sql = ENTRY_SELECT + " WHERE 1=1" + cond
    if customer_id is not None:
        sql += " AND e.customer_id = ?"
        args.append(customer_id)
    if booked is not None:
        sql += " AND e.booked_ts IS NOT NULL" if booked else " AND e.booked_ts IS NULL"
    if start is not None:
        sql += " AND e.start_ts >= ?"
        args.append(start)
    if end is not None:
        sql += " AND e.start_ts < ?"
        args.append(end)
    sql += " ORDER BY e.start_ts DESC, e.id DESC"
    if limit:
        sql += " LIMIT ?"
        args.append(int(limit))
    return [_entry(r) for r in con.execute(sql, args)]


def get_entry(con, eid):
    row = con.execute(ENTRY_SELECT + " WHERE e.id = ?", (eid,)).fetchone()
    if not row:
        raise NotFound(f"Eintrag {eid} nicht gefunden")
    return _entry(row)


def create_entry(con, user_id, customer_id, start, end, note="", source="manual"):
    """Abgeschlossenen Eintrag nachtragen."""
    get_user(con, user_id)
    get_customer(con, customer_id)
    if end < start:
        raise ValueError("Ende liegt vor dem Beginn")
    cur = con.execute("""INSERT INTO entries(user_id, customer_id, start_ts, end_ts, duration_s, note, source)
                         VALUES (?, ?, ?, ?, ?, ?, ?)""",
                      (user_id, customer_id, start, end, end - start, clean_note(note), source))
    return get_entry(con, cur.lastrowid)


def update_entry(con, eid, customer_id=None, start=None, end=None, note=None, booked=None, user_id=None):
    """Eintrag ändern. Bei einem laufenden Timer beendet ein Ende (nicht in der Zukunft) den Timer –
    praktisch, wenn das Stoppen vergessen wurde. user_id: Eintrag einem anderen Benutzer zuordnen."""
    with transaction(con):
        e = get_entry(con, eid)
        owner = e["user_id"] if user_id is None else get_user(con, user_id)["id"]
        cid = e["customer_id"] if customer_id is None else get_customer(con, customer_id)["id"]
        if e["running"] and end is None and (cid, owner) != (e["customer_id"], e["user_id"]) and \
                con.execute("SELECT 1 FROM entries WHERE customer_id = ? AND user_id = ? AND end_ts IS NULL",
                            (cid, owner)).fetchone():
            raise Conflict(f"Für „{get_customer(con, cid)['name']}“ läuft schon ein Timer")
        start = e["start"] if start is None else start
        end = e["end"] if end is None else end
        t = now()
        if e["running"]:
            if start > t + 60:
                raise ValueError("Beginn eines laufenden Timers kann nicht in der Zukunft liegen")
            if end is not None and end > t + 60:
                raise ValueError("Ende liegt in der Zukunft – zum Beenden jetzt „Stopp“ benutzen")
        if end is not None and end < start:
            raise ValueError("Ende liegt vor dem Beginn")
        booked_ts = e["booked_at"]
        if booked is True and booked_ts is None:
            if end is None:
                raise Conflict("Ein laufender Timer kann nicht gebucht werden")
            booked_ts = t
        elif booked is False:
            booked_ts = None
        con.execute("""UPDATE entries SET user_id = ?, customer_id = ?, start_ts = ?, end_ts = ?, duration_s = ?,
                       note = ?, booked_ts = ? WHERE id = ?""",
                    (owner, cid, start, end, None if end is None else end - start,
                     e["note"] if note is None else clean_note(note), booked_ts, eid))
    return get_entry(con, eid)


def book_customer(con, customer_id, user_id=None):
    """Alle abgeschlossenen, ungebuchten Einträge des Kunden (von user_id, None = alle) als gebucht markieren."""
    get_customer(con, customer_id)
    cond, args = _user_filter(user_id, "user_id")
    where = f"customer_id = ? AND booked_ts IS NULL AND end_ts IS NOT NULL{cond}"
    with transaction(con):
        rows = con.execute(f"SELECT id, duration_s FROM entries WHERE {where}", [customer_id] + args).fetchall()
        con.execute(f"UPDATE entries SET booked_ts = ? WHERE {where}", [now(), customer_id] + args)
    return [r["id"] for r in rows], sum(r["duration_s"] for r in rows)


def unbook(con, ids, user_id=None):
    """Buchung mehrerer Einträge zurücknehmen (Rückgängig nach „Alle als gebucht markieren“).
    Mit user_id nur dessen Einträge – fremde IDs werden still übergangen."""
    ids = [int(i) for i in ids][:10000]
    cond, args = _user_filter(user_id, "user_id")
    count = 0
    with transaction(con):
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            count += con.execute(f"UPDATE entries SET booked_ts = NULL WHERE id IN ({','.join('?' * len(chunk))}){cond}",
                                 chunk + args).rowcount
    return count


def delete_entry(con, eid):
    get_entry(con, eid)
    con.execute("DELETE FROM entries WHERE id = ?", (eid,))
    return {"deleted": eid}


# ---------- Timer (je Benutzer) ----------

def running(con, user_id=None):
    """Laufende Timer von user_id (None = aller Benutzer), ältester zuerst."""
    cond, args = _user_filter(user_id)
    rows = con.execute(ENTRY_SELECT + " WHERE e.end_ts IS NULL" + cond + " ORDER BY e.start_ts, e.id", args).fetchall()
    return [_entry(r) for r in rows]


def start_timer(con, user_id, customer_id, note="", source="", switch=False):
    """Startet einen Timer mit Serverzeit. Andere laufende Timer des Benutzers laufen weiter – außer mit
    switch=True: dann werden sie vorher gestoppt („wechseln“). Läuft für den Kunden schon einer,
    bleibt er einfach weiterlaufen (doppelt getippt oder Kurzbefehl zweimal ausgelöst).
    Rückgabe: (laufender Eintrag, Liste der gestoppten Einträge, neu gestartet?)"""
    get_user(con, user_id)
    get_customer(con, customer_id)
    with transaction(con):
        stopped = []
        cur = running(con, user_id)
        same = next((e for e in cur if e["customer_id"] == customer_id), None)
        if switch:
            stopped = [_stop(con, e) for e in cur if e is not same]
        if same:
            return same, stopped, False
        c = con.execute("""INSERT INTO entries(user_id, customer_id, start_ts, note, source)
                           VALUES (?, ?, ?, ?, ?)""", (user_id, customer_id, now(), clean_note(note), source))
    return get_entry(con, c.lastrowid), stopped, True


def _stop(con, entry, note=None, end=None):
    end = max(now() if end is None else end, entry["start"])
    con.execute("UPDATE entries SET end_ts = ?, duration_s = ?, note = ? WHERE id = ?",
                (end, end - entry["start"], entry["note"] if note is None else clean_note(note), entry["id"]))
    return get_entry(con, entry["id"])


def _select(cur, customer_id=None, entry_id=None):
    """Laufende Timer eingrenzen: nach Eintrag, nach Kunde oder alle."""
    if entry_id is not None:
        cur = [e for e in cur if e["id"] == entry_id]
        if not cur:
            raise Conflict("Dieser Timer läuft nicht (mehr)")
    elif customer_id is not None:
        cur = [e for e in cur if e["customer_id"] == customer_id]
        if not cur:
            raise Conflict("Für diesen Kunden läuft kein Timer")
    return cur


def stop_timer(con, user_id, note=None, end=None, customer_id=None, entry_id=None):
    """Laufende Timer des Benutzers beenden – jetzt oder zu einem früheren Zeitpunkt (Stoppen vergessen).
    Ohne Kunde/Eintrag werden alle laufenden gestoppt. Rückgabe: Liste der gestoppten Einträge."""
    with transaction(con):
        cur = _select(running(con, user_id), customer_id, entry_id)
        if not cur:
            raise Conflict("Es läuft kein Timer")
        if end is not None:
            if end > now() + 60:
                raise ValueError("Ende liegt in der Zukunft")
            if any(end < e["start"] for e in cur):
                raise ValueError("Ende liegt vor dem Beginn")
        return [_stop(con, e, note, end) for e in cur]


def discard_timer(con, user_id, customer_id=None, entry_id=None):
    """Versehentlich gestarteten Timer verwerfen. Laufen mehrere, muss gesagt werden, welcher."""
    with transaction(con):
        cur = _select(running(con, user_id), customer_id, entry_id)
        if not cur:
            raise Conflict("Es läuft kein Timer")
        if len(cur) > 1:
            raise Conflict("Es laufen mehrere Timer – bitte Kunde angeben, welcher verworfen werden soll")
        con.execute("DELETE FROM entries WHERE id = ?", (cur[0]["id"],))
    return cur[0]


# ---------- Auswertung ----------

def summary(con, start=None, end=None, user_id=None, group="customer"):
    """Summe pro Kunde (group="customer") oder pro Benutzer (group="user") für abgeschlossene Einträge
    mit Beginn in [start, end)."""
    if group == "user":
        cols = "u.id, COALESCE(NULLIF(u.display_name, ''), u.username) AS name"
        key = "u.id"
    else:
        cols = "c.id, c.name, c.color"
        key = "c.id"
    cond, args = _user_filter(user_id)
    sql = f"""SELECT {cols}, SUM(e.duration_s) AS total_s, COUNT(e.id) AS entry_count,
                     COALESCE(SUM(CASE WHEN e.booked_ts IS NULL THEN e.duration_s END), 0) AS unbooked_s
              FROM entries e JOIN customers c ON c.id = e.customer_id JOIN users u ON u.id = e.user_id
              WHERE e.end_ts IS NOT NULL{cond}"""
    if start is not None:
        sql += " AND e.start_ts >= ?"
        args.append(start)
    if end is not None:
        sql += " AND e.start_ts < ?"
        args.append(end)
    sql += f" GROUP BY {key}"
    rows = [dict(r) for r in con.execute(sql, args)]
    rows.sort(key=lambda r: sort_key(r["name"]))
    return rows
