"""REST-API: Routen und Handler. Unabhängig vom HTTP-Server testbar.

Jeder Handler bekommt ein Request-Objekt (Verbindung, Pfadparameter, Query, Body, angemeldeter
Benutzer) und gibt ein JSON-fähiges Objekt oder (Status, Objekt) zurück.

Rechte: Jeder darf die Zeiten aller sehen (?user_id=<id> bzw. ?user_id=all; ohne Angabe die eigenen)
und auch fremde Einträge als gebucht/ungebucht markieren. Fremde Einträge sonst ändern oder löschen,
für andere nachtragen oder deren Timer bedienen ("user_id" im Body) dürfen nur Admins – sonst 403.
Ebenso nur für Admins: Benutzerverwaltung und Kunden löschen.
"""
import csv
import io
import re
import threading
import time
from datetime import date, datetime, timedelta

from . import db, settings, smb

ROUTES = []


def route(method, pattern, public=False):
    """public=True: ohne Anmeldung erreichbar (nur /api/login)."""
    regex = re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>\\d+)", pattern) + "$")

    def deco(fn):
        ROUTES.append((method, regex, fn))
        if public:
            fn.public = True
        return fn
    return deco


class Unauthorized(Exception):
    """Anmeldung fehlgeschlagen (HTTP 401)."""


class TooManyAttempts(Exception):
    """Zu viele Fehlversuche (HTTP 429)."""


def match(method, path):
    """Liefert (handler, params) oder (None, erlaubte Methoden)."""
    allowed = []
    for m, regex, fn in ROUTES:
        hit = regex.match(path)
        if hit:
            if m == method:
                return fn, {k: int(v) for k, v in hit.groupdict().items()}
            allowed.append(m)
    return None, allowed


class Request:
    def __init__(self, con, cfg, params, query, body, user=None, auth=None, token_hash=None, ip=""):
        self.con, self.cfg, self.params, self.query, self.body = con, cfg, params, query, body
        self.user, self.auth, self.token_hash, self.ip = user, auth, token_hash, ip

    @property
    def uid(self):
        return self.user["id"]

    @property
    def admin(self):
        return bool(self.user and self.user["is_admin"])

    def q(self, name, default=None):
        return self.query.get(name, [default])[0]

    def b(self, name, default=None):
        return self.body.get(name, default) if isinstance(self.body, dict) else default


class CsvResponse:
    def __init__(self, text, filename):
        self.text, self.filename = text, filename


# ---------- Hilfen für Zeiten ----------

def fmt_duration(seconds):
    m = int(seconds) // 60
    return f"{m // 60}:{m % 60:02d} h"


def local(cfg, ts):
    return datetime.fromtimestamp(ts, cfg.tz)


def parse_ts(cfg, value, name):
    """Unix-Sekunden oder ISO-8601 (ohne Zone = lokale Zeit)."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    if isinstance(value, str):
        if value.isdigit():
            return int(value)
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            pass
        else:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=cfg.tz)
            return int(dt.timestamp())
    raise ValueError(f"{name}: ungültige Zeitangabe „{value}“ (ISO 8601 oder Unix-Sekunden)")


def day_start(cfg, d):
    return int(datetime(d.year, d.month, d.day, tzinfo=cfg.tz).timestamp())


def parse_range(req):
    """Zeitraum aus ?month=YYYY-MM oder ?from=YYYY-MM-DD&to=YYYY-MM-DD (to inklusive)."""
    month, frm, to = req.q("month"), req.q("from"), req.q("to")
    try:
        if month:
            y, m = map(int, month.split("-"))
            first = date(y, m, 1)
            nxt = date(y + (m == 12), m % 12 + 1, 1)
            return day_start(req.cfg, first), day_start(req.cfg, nxt)
        start = day_start(req.cfg, date.fromisoformat(frm)) if frm else None
        end = day_start(req.cfg, date.fromisoformat(to) + timedelta(days=1)) if to else None
        return start, end
    except ValueError:
        raise ValueError("Zeitraum: month=YYYY-MM oder from/to=YYYY-MM-DD erwartet")


def customer_from_body(req):
    """Kunde per customer_id oder per Name (für Kurzbefehle)."""
    cid, name = req.b("customer_id"), req.b("customer")
    if name is None:  # gängige Vertipper im Kurzbefehl
        name = req.b("Customer", req.b("kunde", req.b("Kunde", req.b("name"))))
    if isinstance(name, list):  # „Aus Liste auswählen“ liefert manchmal eine Liste
        name = name[0] if name else None
    if isinstance(name, dict):
        name = name.get("name") or name.get("customer")
    if cid not in (None, ""):
        try:
            return db.get_customer(req.con, int(cid))
        except (TypeError, ValueError):
            raise ValueError("customer_id muss eine Zahl sein")
    if isinstance(name, (int, float)) and not isinstance(name, bool):
        name = str(name)
    if isinstance(name, str) and name.strip():
        try:
            return db.find_customer_by_name(req.con, name)
        except db.NotFound:
            if " ".join(name.split()).casefold() == CHOICE_SHOW_ALL.casefold():
                raise ValueError("„Alle anzeigen“ ist kein Kunde – im Kurzbefehl nach der ersten Auswahl mit "
                                 "„Wenn“ die ganze Liste (/api/customers/names) holen und noch einmal auswählen")
            raise
    if isinstance(name, str):
        raise ValueError("Kein Kunde ausgewählt – das Feld „customer“ ist leer. Im Kurzbefehl als Wert die "
                         "Variable „Ausgewähltes Objekt“ aus „Aus Liste auswählen“ einsetzen")
    raise ValueError("customer_id oder customer (Name) fehlt – im Kurzbefehl unter „Anfragetext: JSON“ "
                     "ein Feld mit Schlüssel „customer“ und dem ausgewählten Kunden als Wert anlegen")


def bool_or_none(value, name):
    if value is None or value == "":
        return None
    if value in (True, 1, "1", "true", "ja", "yes"):
        return True
    if value in (False, 0, "0", "false", "nein", "no"):
        return False
    raise ValueError(f"{name} muss true oder false sein")


def int_or_none(value, name):
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} muss eine Zahl sein")


# ---------- Rechte ----------

def require_admin(req):
    if not req.admin:
        raise db.Forbidden("Nur für Admins")


def _user_param(req, value, allow_all, write):
    """user_id-Angabe auswerten: leer/„me“ = ich, „all“ = alle (None), sonst Benutzer-ID.
    Lesen (und buchen) darf jeder für alle; schreibend für andere nur Admins."""
    if value in (None, "", "me"):
        return req.uid
    if value == "all":
        if not allow_all:
            raise ValueError("user_id=all ist hier nicht möglich – bitte einen Benutzer angeben")
        return None
    uid = int_or_none(value, "user_id")
    if uid != req.uid:
        if write:
            require_admin(req)
        db.get_user(req.con, uid)
    return uid


def scope(req):
    """Wessen Zeiten eine lesende Anfrage (oder „alle buchen“) betrifft (?user_id=…): Benutzer-ID oder None für alle."""
    return _user_param(req, req.q("user_id"), allow_all=True, write=False)


def acting_user(req):
    """Für wen eine schreibende Anfrage gilt („user_id“ im Body oder in der Query) – immer genau einer."""
    value = req.b("user_id")
    return _user_param(req, req.q("user_id") if value is None else value, allow_all=False, write=True)


def own_entry(req, eid, only_booking=False):
    """Eintrag zum Ändern laden. Fremde Einträge ändern nur Admins – außer dem Buchungsstatus (only_booking)."""
    e = db.get_entry(req.con, eid)
    if e["user_id"] != req.uid and not req.admin and not only_booking:
        raise db.Forbidden(f"Den Eintrag von {e['user']} kann nur ein Admin ändern – buchen geht")
    return e


# ---------- Anmeldung ----------

class Limiter:
    """Fehlversuche im Speicher zählen: pro IP+Benutzername und pro IP. Nach dem Neustart vergessen –
    reicht gegen Durchprobieren, ohne die Datenbank zu belasten."""
    WINDOW = 15 * 60
    LIMITS = {"user": 5, "ip": 30}

    def __init__(self):
        self.fails, self.lock = {}, threading.Lock()

    def _recent(self, key, t):
        hits = [x for x in self.fails.get(key, []) if t - x < self.WINDOW]
        if hits:
            self.fails[key] = hits
        else:
            self.fails.pop(key, None)
        return hits

    def check(self, ip, name):
        t = time.monotonic()
        with self.lock:
            for kind, key in (("user", ("user", ip, name)), ("ip", ("ip", ip))):
                hits = self._recent(key, t)
                if len(hits) >= self.LIMITS[kind]:
                    wait = int(self.WINDOW - (t - hits[0])) // 60 + 1
                    raise TooManyAttempts(f"Zu viele Fehlversuche – bitte in {wait} Minuten nochmal versuchen")

    def fail(self, ip, name):
        t = time.monotonic()
        with self.lock:
            for key in (("user", ip, name), ("ip", ip)):
                self.fails.setdefault(key, []).append(t)
            if len(self.fails) > 10000:  # Speicher begrenzen
                self.fails = {k: v for k, v in self.fails.items() if t - v[-1] < self.WINDOW}

    def ok(self, ip, name):
        with self.lock:
            self.fails.pop(("user", ip, name), None)


limiter = Limiter()


def me_json(req, user=None):
    u = dict(user or req.user)
    u["auth"] = req.auth
    return u


@route("POST", "/api/login", public=True)
def login(req):
    """{"username", "password"} → {"token", "user"}. Der Token gilt als Sitzung der Web-App."""
    name = str(req.b("username") or "").strip()
    password = req.b("password")
    if not name or not isinstance(password, str) or not password:
        raise ValueError("Benutzername und Passwort eingeben")
    key = name.casefold()
    limiter.check(req.ip, key)
    user = db.authenticate(req.con, name, password)
    if not user:
        limiter.fail(req.ip, key)
        raise Unauthorized("Benutzername oder Passwort falsch")
    limiter.ok(req.ip, key)
    req.auth = "session"
    return {"token": db.create_session(req.con, user["id"]), "user": me_json(req, user)}


@route("POST", "/api/logout")
def logout(req):
    if req.auth == "session":
        db.delete_session(req.con, req.token_hash)
    return {"ok": True}


@route("GET", "/api/me")
def me(req):
    return me_json(req)


@route("POST", "/api/me/news")
def me_news(req):
    """„Neu in dieser Version“ gelesen – das Fenster erscheint für diese Kennung nicht wieder."""
    db.set_news_seen(req.con, req.uid, req.b("id"))
    return {"ok": True}


@route("POST", "/api/me/password")
def me_password(req):
    """{"current", "new"} – andere Sitzungen werden abgemeldet, diese bleibt."""
    key = f"#pw{req.uid}"
    limiter.check(req.ip, key)
    if not db.verify_user_password(req.con, req.uid, req.b("current")):
        limiter.fail(req.ip, key)
        raise ValueError("Aktuelles Passwort ist falsch")
    db.set_password(req.con, req.uid, req.b("new"), keep_session=req.token_hash if req.auth == "session" else None)
    return {"ok": True, "message": "Passwort geändert"}


@route("GET", "/api/me/tokens")
def me_tokens(req):
    return db.list_api_tokens(req.con, req.uid)


@route("POST", "/api/me/tokens")
def me_tokens_create(req):
    """Persönlicher API-Token für Kurzbefehle. Der Klartext steht nur in dieser Antwort."""
    t, token = db.create_api_token(req.con, req.uid, req.b("name"))
    t["token"] = token
    t["header"] = f"Bearer {token}"   # genau so als Wert des Headers „Authorization“ in den Kurzbefehl
    return 201, t


@route("DELETE", "/api/me/tokens/{tid}")
def me_tokens_delete(req):
    return db.delete_api_token(req.con, req.uid, req.params["tid"])


# ---------- Benutzerverwaltung (nur Admins) ----------

@route("GET", "/api/users")
def users_list(req):
    """Admins: alles mit Zahlen. Alle anderen: nur Namen – für die Auswahl „wessen Zeiten“."""
    users = db.list_users(req.con)
    if req.admin:
        return users
    return [{k: u[k] for k in ("id", "username", "display_name", "is_admin", "active")} for u in users]


@route("POST", "/api/users")
def users_create(req):
    require_admin(req)
    is_admin = bool_or_none(req.b("is_admin"), "is_admin")
    return 201, db.create_user(req.con, req.b("username"), req.b("password"), bool(is_admin),
                               req.b("display_name", ""))


@route("PATCH", "/api/users/{uid}")
@route("PUT", "/api/users/{uid}")
def users_update(req):
    require_admin(req)
    return db.update_user(req.con, req.params["uid"], req.b("username"), req.b("display_name"),
                          bool_or_none(req.b("is_admin"), "is_admin"), bool_or_none(req.b("active"), "active"))


@route("POST", "/api/users/{uid}/password")
def users_password(req):
    """Passwort zurücksetzen – der Benutzer wird überall abgemeldet (API-Tokens bleiben)."""
    require_admin(req)
    uid = req.params["uid"]
    db.set_password(req.con, uid, req.b("password"),
                    keep_session=req.token_hash if uid == req.uid and req.auth == "session" else None)
    return {"ok": True, "message": "Passwort gesetzt"}


# ---------- Server-Einstellungen (nur Admins) ----------

@route("GET", "/api/settings")
def settings_get(req):
    require_admin(req)
    return settings.get(req.cfg)


def _settings_result(req, message):
    return {"ok": True, "message": message, "settings": settings.get(req.cfg)}


@route("PUT", "/api/settings/domain")
def settings_domain(req):
    require_admin(req)
    return _settings_result(req, settings.save_domain(req.cfg, req.b("domain", "")))


@route("PUT", "/api/settings/dyndns")
def settings_dyndns(req):
    require_admin(req)
    msg = settings.save_dyndns(req.cfg, req.b("name", ""), req.b("token"),
                               bool_or_none(req.b("proxied", True), "proxied") is not False,
                               bool_or_none(req.b("remove_token", False), "remove_token") is True)
    return _settings_result(req, msg)


@route("POST", "/api/settings/dyndns/check")
def settings_dyndns_check(req):
    require_admin(req)
    return {"ok": True, "message": settings.check_dyndns(req.cfg)}


@route("PUT", "/api/settings/smb")
def settings_smb(req):
    require_admin(req)
    msg = settings.save_smb(req.cfg, req.b("share", ""), req.b("dir", ""), req.b("user", ""), req.b("password"),
                            req.b("workgroup", ""), req.b("days", 90))
    return _settings_result(req, msg)


@route("POST", "/api/settings/smb/test")
def settings_smb_test(req):
    require_admin(req)
    try:
        return {"ok": True, "message": settings.test_smb(req.cfg)}
    except smb.SmbError as e:
        raise ValueError(str(e))


@route("PUT", "/api/settings/image")
def settings_image(req):
    require_admin(req)
    msg = settings.save_image(req.cfg, bool_or_none(req.b("enabled", False), "enabled") is True, req.b("keep", 4))
    return _settings_result(req, msg)


@route("POST", "/api/settings/image/now")
def settings_image_now(req):
    require_admin(req)
    return _settings_result(req, settings.image_now(req.cfg))


@route("POST", "/api/settings/backup")
def settings_backup(req):
    require_admin(req)
    return _settings_result(req, settings.backup_now(req.cfg))


# ---------- Kunden ----------

@route("GET", "/api/customers")
def customers_list(req):
    return db.list_customers(req.con, scope(req), req.user["id"])


@route("GET", "/api/customers/names")
def customers_names(req):
    """Nur die Namen als Liste – für „Aus Liste auswählen“ im Kurzbefehl."""
    return [c["name"] for c in db.list_customers(req.con)]


# Kurzauswahl für „Zeit starten“ auf der Uhr: die zuletzt verwendeten Kunden und darunter „Alle anzeigen“.
# Wählt man „Alle anzeigen“, holt der Kurzbefehl /api/customers/names und fragt ein zweites Mal.
CHOICE_SHOW_ALL = "Alle anzeigen"


@route("GET", "/api/customers/recent")
def customers_recent(req):
    """Die n (Standard 3) zuletzt vom Benutzer verwendeten Kunden, neueste zuerst, plus „Alle anzeigen“.
    Ohne eigene Einträge – oder wenn damit schon alle Kunden in der Liste stehen – gleich alle Namen."""
    n = int_or_none(req.q("n"), "n") or 3
    customers = db.list_customers(req.con, me=acting_user(req))
    used = sorted((c for c in customers if c["my_last_used"]), key=lambda c: -c["my_last_used"])[:max(1, n)]
    if not used or len(used) >= len(customers):
        return [c["name"] for c in customers]
    return [c["name"] for c in used] + [CHOICE_SHOW_ALL]


@route("POST", "/api/customers")
def customers_create(req):
    c = db.create_customer(req.con, req.b("name"), int_or_none(req.b("color"), "color"), req.b("note", ""),
                           req.b("number", ""))
    return 201, c


@route("GET", "/api/customers/{cid}")
def customers_get(req):
    return db.get_customer(req.con, req.params["cid"])


@route("PATCH", "/api/customers/{cid}")
@route("PUT", "/api/customers/{cid}")
def customers_update(req):
    return db.update_customer(req.con, req.params["cid"], req.b("name"),
                              int_or_none(req.b("color"), "color"), req.b("note"), req.b("number"))


@route("DELETE", "/api/customers/{cid}")
def customers_delete(req):
    require_admin(req)  # löscht auch die Zeiten aller anderen Benutzer
    return db.delete_customer(req.con, req.params["cid"], force=req.q("force") in ("1", "true"))


@route("GET", "/api/customers/{cid}/entries")
def customers_entries(req):
    """Zeiten eines Kunden mit Summen; ?booked=0 nur ungebuchte, ?booked=1 nur gebuchte."""
    c = db.get_customer(req.con, req.params["cid"])
    start, end = parse_range(req)
    entries = db.list_entries(req.con, c["id"], start, end, int_or_none(req.q("limit"), "limit"),
                              bool_or_none(req.q("booked"), "booked"), scope(req))
    unbooked = sum(e["duration_s"] or 0 for e in entries if not e["booked"])
    total = sum(e["duration_s"] or 0 for e in entries)
    return {"customer": c, "entries": entries, "total_s": total, "unbooked_s": unbooked,
            "booked_s": total - unbooked,
            "unbooked_count": sum(1 for e in entries if not e["booked"] and not e["running"])}


@route("POST", "/api/customers/{cid}/book")
def customers_book(req):
    """Alle abgeschlossenen, ungebuchten Zeiten des Kunden als gebucht markieren."""
    c = db.get_customer(req.con, req.params["cid"])
    ids, seconds = db.book_customer(req.con, c["id"], scope(req))
    count = len(ids)
    msg = (f"{count} {'Eintrag' if count == 1 else 'Einträge'} für {c['name']} gebucht ({fmt_duration(seconds)})" if count
           else f"Keine ungebuchten Zeiten für {c['name']}")
    return {"booked_count": count, "booked_s": seconds, "entry_ids": ids, "message": msg}


# ---------- Einträge ----------

@route("GET", "/api/entries")
def entries_list(req):
    start, end = parse_range(req)
    return db.list_entries(req.con, int_or_none(req.q("customer_id"), "customer_id"), start, end,
                           int_or_none(req.q("limit"), "limit"), bool_or_none(req.q("booked"), "booked"), scope(req))


@route("POST", "/api/entries")
def entries_create(req):
    c = customer_from_body(req)
    start, end = parse_ts(req.cfg, req.b("start"), "start"), parse_ts(req.cfg, req.b("end"), "end")
    if start is None or end is None:
        raise ValueError("start und end sind erforderlich")
    booked = bool_or_none(req.b("booked"), "booked")
    e = db.create_entry(req.con, acting_user(req), c["id"], start, end, req.b("note", ""), "manual")
    if booked:
        e = db.update_entry(req.con, e["id"], booked=True)
    return 201, e


@route("POST", "/api/entries/unbook")
def entries_unbook(req):
    """Buchung für mehrere Einträge zurücknehmen: {"ids": [1, 2, 3]}."""
    ids = req.b("ids")
    if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise ValueError("ids muss eine Liste von Eintragsnummern sein")
    return {"unbooked_count": db.unbook(req.con, ids)}


@route("GET", "/api/entries/{eid}")
def entries_get(req):
    return db.get_entry(req.con, req.params["eid"])


@route("PATCH", "/api/entries/{eid}")
@route("PUT", "/api/entries/{eid}")
def entries_update(req):
    body = req.body if isinstance(req.body, dict) else {}
    e = own_entry(req, req.params["eid"], only_booking=set(body) <= {"booked"})
    cid = None
    if req.b("customer_id") is not None or req.b("customer") is not None:
        cid = customer_from_body(req)["id"]
    owner = None
    if req.b("user_id") not in (None, ""):  # anderem Benutzer zuordnen – nur Admins
        owner = acting_user(req)
    return db.update_entry(req.con, e["id"], cid, parse_ts(req.cfg, req.b("start"), "start"),
                           parse_ts(req.cfg, req.b("end"), "end"), req.b("note"),
                           bool_or_none(req.b("booked"), "booked"), owner)


@route("DELETE", "/api/entries/{eid}")
def entries_delete(req):
    return db.delete_entry(req.con, own_entry(req, req.params["eid"])["id"])


# ---------- Timer ----------

def optional_customer(req):
    """Kunde nur, wenn einer angegeben ist (Stopp/Verwerfen ohne Angabe betrifft alle bzw. den einzigen)."""
    keys = ("customer_id", "customer", "Customer", "kunde", "Kunde", "name")
    if not any(req.b(k) not in (None, "", []) for k in keys):
        return None
    return customer_from_body(req)


def fmt_running(req, e):
    elapsed = max(0, db.now() - e["start"])
    return f"{e['customer']} seit {local(req.cfg, e['start']).strftime('%H:%M')} ({fmt_duration(elapsed)})"


def timer_state(req, uid):
    cur = db.running(req.con, uid)
    t = db.now()
    if not cur:
        return {"running": False, "entry": None, "entries": [], "elapsed_s": 0, "now": t,
                "message": "Kein Timer läuft"}
    newest = cur[-1]
    return {"running": True, "entry": newest, "entries": cur, "elapsed_s": max(0, t - newest["start"]), "now": t,
            "message": "Läuft: " + ", ".join(fmt_running(req, e) for e in cur)}


def today_total(req, customer_id, uid):
    start = day_start(req.cfg, datetime.now(req.cfg.tz).date())
    return sum(e["duration_s"] or 0 for e in db.list_entries(req.con, customer_id, start, user_id=uid))


def stopped_text(entries):
    return ", ".join(f"{e['customer']} ({fmt_duration(e['duration_s'])})" for e in entries)


@route("GET", "/api/timer")
def timer_get(req):
    return timer_state(req, acting_user(req))


@route("POST", "/api/timer/start")
def timer_start(req):
    """Startet einen Timer. Andere laufen weiter; mit "switch": true werden sie vorher gestoppt."""
    uid = acting_user(req)
    c = customer_from_body(req)
    switch = req.b("switch") in (True, 1, "1", "true", "ja")
    entry, stopped, started = db.start_timer(req.con, uid, c["id"], req.b("note", ""), str(req.b("source", "") or ""),
                                             switch)
    prefix = f"Gestoppt: {stopped_text(stopped)}. " if stopped else ""
    first = stopped[0] if stopped else None
    if not started:
        elapsed = max(0, db.now() - entry["start"])
        return 200, {"running": True, "entry": entry, "stopped": first, "stopped_entries": stopped,
                     "elapsed_s": elapsed, "message": prefix + f"Läuft bereits: {fmt_running(req, entry)}"}
    others = [e for e in db.running(req.con, uid) if e["id"] != entry["id"]]
    msg = prefix + f"Gestartet: {c['name']} um {local(req.cfg, entry['start']).strftime('%H:%M')}"
    if others:
        msg += f" (läuft zusätzlich zu {', '.join(e['customer'] for e in others)})"
    return 201, {"running": True, "entry": entry, "stopped": first, "stopped_entries": stopped, "elapsed_s": 0,
                 "message": msg}


# Auswahl für den Kurzbefehl „Zeit stoppen“: „Aus Liste auswählen“ zeigt diese Texte, der gewählte kommt als
# "choice" an /api/timer/stop zurück. Eigenes Feld statt "customer", damit ein Kunde „Alle stoppen“ heißen dürfte.
CHOICE_ALL = "Alle stoppen"
CHOICE_NONE = "Kein Timer läuft"


@route("GET", "/api/timer/choices")
def timer_choices(req):
    """Namen der laufenden Timer; bei mehreren zusätzlich „Alle stoppen“, bei keinem „Kein Timer läuft“
    (eine leere Liste ließe „Aus Liste auswählen“ mit einer Fehlermeldung abbrechen)."""
    names = [e["customer"] for e in db.running(req.con, acting_user(req))]
    if not names:
        return [CHOICE_NONE]
    return names + [CHOICE_ALL] if len(names) > 1 else names


def stop_choice(req, uid, choice):
    """Gewählten Eintrag aus /api/timer/choices auflösen: None = alle, sonst Eintrags-ID."""
    choice = " ".join(str(choice).split())
    if choice.casefold() == CHOICE_ALL.casefold():
        return None
    cur = db.running(req.con, uid)
    if choice.casefold() == CHOICE_NONE.casefold() and not cur:
        raise db.Conflict("Es läuft kein Timer")
    hit = next((e for e in cur if e["customer"].casefold() == choice.casefold()), None)
    if not hit:
        raise db.Conflict(f"Für „{choice}“ läuft kein Timer (mehr)" if choice.casefold() != CHOICE_NONE.casefold()
                          else "Inzwischen läuft ein Timer – Kurzbefehl bitte noch einmal starten")
    return hit["id"]


@route("POST", "/api/timer/stop")
def timer_stop(req):
    """Stoppt den Timer eines Kunden ("customer"/"customer_id") bzw. Eintrags ("entry_id") – ohne Angabe alle.
    "choice": ein Text aus /api/timer/choices (Kurzbefehl mit Auswahl)."""
    uid = acting_user(req)
    choice = req.b("choice")
    if isinstance(choice, list):  # „Aus Liste auswählen“ liefert manchmal eine Liste
        choice = choice[0] if choice else None
    if choice not in (None, ""):
        cid, eid = None, stop_choice(req, uid, choice)
    else:
        c = optional_customer(req)
        cid, eid = (c["id"] if c else None), int_or_none(req.b("entry_id"), "entry_id")
    stopped = db.stop_timer(req.con, uid, req.b("note"), parse_ts(req.cfg, req.b("end"), "end"), cid, eid)
    e = stopped[0]
    if len(stopped) == 1:
        msg = (f"Gestoppt: {e['customer']} – {fmt_duration(e['duration_s'])} "
               f"(heute gesamt {fmt_duration(today_total(req, e['customer_id'], uid))})")
    else:
        msg = f"Gestoppt: {stopped_text(stopped)}"
    still = db.running(req.con, uid)
    if still:
        msg += ". Läuft noch: " + ", ".join(x["customer"] for x in still)
    return {"running": bool(still), "entry": e, "entries": stopped, "elapsed_s": e["duration_s"], "message": msg}


@route("POST", "/api/timer/discard")
def timer_discard(req):
    uid = acting_user(req)
    c = optional_customer(req)
    e = db.discard_timer(req.con, uid, c["id"] if c else None, int_or_none(req.b("entry_id"), "entry_id"))
    return {"running": bool(db.running(req.con, uid)), "entry": e, "message": f"Verworfen: {e['customer']}"}


# ---------- Auswertung ----------

@route("GET", "/api/summary")
def summary(req):
    start, end = parse_range(req)
    uid = scope(req)
    rows = db.summary(req.con, start, end, uid)
    result = {"from": start, "to": end, "customers": rows, "total_s": sum(r["total_s"] for r in rows),
              "unbooked_s": sum(r["unbooked_s"] for r in rows)}
    if uid is None:  # alle Benutzer: zusätzlich Summe pro Benutzer
        result["users"] = db.summary(req.con, start, end, None, group="user")
    return result


@route("GET", "/api/export.csv")
def export_csv(req):
    """CSV für Excel (Semikolon, Dezimalkomma, UTF-8 mit BOM)."""
    start, end = parse_range(req)
    uid = scope(req)
    entries = [e for e in db.list_entries(req.con, int_or_none(req.q("customer_id"), "customer_id"), start, end,
                                          booked=bool_or_none(req.q("booked"), "booked"), user_id=uid)
               if not e["running"]]
    entries.reverse()
    out = io.StringIO()
    w = csv.writer(out, delimiter=";", lineterminator="\r\n")
    many = uid is None  # mehrere Benutzer → Spalte „Benutzer“
    w.writerow((["Benutzer"] if many else []) + ["Kunde", "Kundennr.", "Datum", "Beginn", "Ende", "Dauer", "Stunden", "Notiz", "Gebucht"])
    for e in entries:
        s, t = local(req.cfg, e["start"]), local(req.cfg, e["end"])
        w.writerow(([e["user"]] if many else []) +
                   [e["customer"], e["customer_number"], s.strftime("%d.%m.%Y"), s.strftime("%H:%M"), t.strftime("%H:%M"),
                    fmt_duration(e["duration_s"])[:-2], f"{e['duration_s'] / 3600:.2f}".replace(".", ","),
                    e["note"], local(req.cfg, e["booked_at"]).strftime("%d.%m.%Y") if e["booked"] else ""])
    name = f"zeiten-{req.q('month') or 'export'}.csv"
    return CsvResponse("﻿" + out.getvalue(), name)
