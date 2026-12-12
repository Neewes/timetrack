"""End-to-End-Tests gegen einen echten HTTP-Server mit temporärer Datenbank.

Aufruf (im Ordner server/):  python3 -m unittest discover -s tests -v
"""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from app import api, db
from app.backup import backup
from app.config import Config
from app.server import make_handler

TOKEN = "test-token-0123456789"   # alter gemeinsamer Token → gilt als erster Admin
ADMIN_PW = "admin-passwort-123"


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.cfg = Config.from_env({"ZEITAPP_TOKENS": TOKEN + ",zweites-geraet-abcdef",
                                   "ZEITAPP_DB": str(Path(cls.tmp.name) / "t.db"),
                                   "ZEITAPP_ADMIN_PASSWORD": ADMIN_PW,
                                   "ZEITAPP_HOME": cls.tmp.name})
        db.init(cls.cfg.db_path, cls.cfg.admin_user, cls.cfg.admin_password)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.cfg))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_port}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.tmp.cleanup()

    def setUp(self):
        con = db.connect(self.cfg.db_path)
        con.execute("DELETE FROM entries")
        con.execute("DELETE FROM customers")
        con.execute("DELETE FROM sessions")
        con.execute("DELETE FROM api_tokens")
        con.execute("DELETE FROM users WHERE id != 1")
        con.execute("UPDATE users SET is_admin = 1, active = 1 WHERE id = 1")
        con.close()
        api.limiter.fails.clear()

    def call(self, method, path, body=None, token=TOKEN):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req) as r:
                raw, status, ctype = r.read(), r.status, r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            with e:
                raw, status, ctype = e.read(), e.code, e.headers.get("Content-Type", "")
        return status, json.loads(raw) if "json" in ctype else raw.decode("utf-8-sig")

    def customer(self, name):
        return self.call("POST", "/api/customers", {"name": name})[1]

    # ----- Zugriff -----
    def test_auth(self):
        self.assertEqual(self.call("GET", "/api/health", token=None)[0], 200)
        self.assertEqual(self.call("GET", "/api/customers", token=None)[0], 401)
        self.assertEqual(self.call("GET", "/api/customers", token="falsch-falsch-falsch")[0], 401)
        self.assertEqual(self.call("GET", "/api/customers", token="zweites-geraet-abcdef")[0], 200)
        # Meldungen unterscheiden „fehlt“ und „falsch“
        self.assertIn("Nicht angemeldet", self.call("GET", "/api/customers", token=None)[1]["message"])
        self.assertIn("Token ist falsch", self.call("GET", "/api/customers", token="falsch-falsch-falsch")[1]["message"])

    def test_auth_header_variants(self):
        def status(headers):
            req = urllib.request.Request(self.base + "/api/timer", headers=headers)
            try:
                with urllib.request.urlopen(req) as r:
                    return r.status
            except urllib.error.HTTPError as e:
                with e:
                    return e.code
        self.assertEqual(status({"Authorization": TOKEN}), 200)                 # „Bearer“ vergessen
        self.assertEqual(status({"Authorization": f"bearer   {TOKEN} "}), 200)  # Groß/klein, Leerzeichen
        self.assertEqual(status({"X-Token": TOKEN}), 200)
        self.assertEqual(status({"Authorization": "Bearer"}), 401)
        self.assertEqual(status({"Authorization": f"Bearer {TOKEN}x"}), 401)

    def test_static_and_traversal(self):
        status, html = self.call("GET", "/", token=None)
        self.assertEqual(status, 200)
        self.assertIn("Zeiterfassung", html)
        self.assertEqual(self.call("GET", "/../app/config.py", token=None)[0], 404)
        self.assertEqual(self.call("GET", "/%2e%2e/app/config.py", token=None)[0], 404)

    # ----- Kunden -----
    def test_customers_crud_and_sorting(self):
        for n in ["Zimmermann", "ärztehaus", "Bäcker Huber", "Albrecht"]:
            self.assertIn("id", self.customer(n))
        names = [c["name"] for c in self.call("GET", "/api/customers")[1]]
        self.assertEqual(names, ["Albrecht", "ärztehaus", "Bäcker Huber", "Zimmermann"])
        self.assertEqual(self.call("GET", "/api/customers/names")[1], names)

        self.assertEqual(self.call("POST", "/api/customers", {"name": "albrecht"})[0], 409)
        self.assertEqual(self.call("POST", "/api/customers", {"name": "  "})[0], 400)

        cid = self.call("GET", "/api/customers")[1][0]["id"]
        status, c = self.call("PATCH", f"/api/customers/{cid}", {"name": "Albrecht GmbH", "note": "Hof"})
        self.assertEqual((status, c["name"], c["note"]), (200, "Albrecht GmbH", "Hof"))
        self.assertEqual(self.call("GET", "/api/customers/9999")[0], 404)
        self.assertEqual(self.call("DELETE", f"/api/customers/{cid}")[0], 200)
        self.assertEqual(len(self.call("GET", "/api/customers")[1]), 3)

    def test_customer_number(self):
        s, c = self.call("POST", "/api/customers", {"name": "Huber", "number": "  K-1023 "})
        self.assertEqual((s, c["number"]), (201, "K-1023"))
        self.assertEqual(self.customer("Ohne Nummer")["number"], "")
        self.assertEqual(self.customer("Auch ohne")["number"], "")          # mehrere ohne Nummer sind erlaubt
        s, r = self.call("POST", "/api/customers", {"name": "Meier", "number": "k-1023"})
        self.assertEqual(s, 409)
        self.assertIn("Huber", r["message"] if isinstance(r, dict) and "message" in r else str(r))
        s, m = self.call("POST", "/api/customers", {"name": "Meier", "number": 2001})   # Zahl aus Kurzbefehlen
        self.assertEqual((s, m["number"]), (201, "2001"))
        self.assertEqual(self.call("POST", "/api/customers", {"name": "Lang", "number": "x" * 31})[0], 400)
        # ändern, leeren, Konflikt beim Ändern
        self.assertEqual(self.call("PATCH", f"/api/customers/{m['id']}", {"number": "K-1023"})[0], 409)
        self.assertEqual(self.call("PATCH", f"/api/customers/{m['id']}", {"number": "2002"})[1]["number"], "2002")
        self.assertEqual(self.call("PATCH", f"/api/customers/{m['id']}", {"note": "x"})[1]["number"], "2002")
        self.assertEqual(self.call("PATCH", f"/api/customers/{m['id']}", {"number": ""})[1]["number"], "")
        self.assertEqual({x["name"]: x["number"] for x in self.call("GET", "/api/customers")[1]}["Huber"], "K-1023")
        # Kurzbefehl: Timer per Kundennummer starten, Name hat Vorrang
        s, r = self.call("POST", "/api/timer/start", {"customer": "k-1023"})
        self.assertEqual((s, r["entry"]["customer"]), (201, "Huber"), r)
        self.assertEqual(r["entry"]["customer_number"], "K-1023")
        self.call("POST", "/api/timer/stop", {})

    def test_sorting_everywhere(self):
        """Überall dieselbe Reihenfolge: Liste, Namen für Kurzbefehle, Monatsübersicht (nicht nach Stunden)."""
        expected = ["Albrecht", "ärztehaus", "Bäcker Huber", "bauer", "Halle 2", "Halle 10", "Straße 1", "Zimmermann"]
        ids = {}
        for n in reversed(expected):
            ids[n] = self.customer(n)["id"]
        self.assertEqual([c["name"] for c in self.call("GET", "/api/customers")[1]], expected)
        self.assertEqual(self.call("GET", "/api/customers/names")[1], expected)
        for i, n in enumerate(expected):   # unterschiedliche Dauern, damit eine Sortierung nach Zeit auffiele
            self.call("POST", "/api/entries", {"customer_id": ids[n], "start": "2027-03-01T08:00",
                                               "end": f"2027-03-01T{10 + i % 3}:00"})
        self.assertEqual([r["name"] for r in self.call("GET", "/api/summary?month=2027-03")[1]["customers"]], expected)

    def test_delete_customer_with_entries_needs_force(self):
        c = self.customer("Meier")
        self.call("POST", "/api/entries", {"customer_id": c["id"], "start": "2026-12-01T08:00", "end": "2026-12-01T09:30"})
        self.assertEqual(self.call("DELETE", f"/api/customers/{c['id']}")[0], 409)
        status, r = self.call("DELETE", f"/api/customers/{c['id']}?force=1")
        self.assertEqual((status, r["entries_deleted"]), (200, 1))

    # ----- Timer -----
    def test_timer_flow(self):
        a, b = self.customer("Alpha"), self.customer("Beta")
        self.assertFalse(self.call("GET", "/api/timer")[1]["running"])
        self.assertEqual(self.call("POST", "/api/timer/stop")[0], 409)

        with mock.patch("app.db.now", return_value=1_800_000_000):
            status, r = self.call("POST", "/api/timer/start", {"customer": "alpha"})  # per Name
        self.assertEqual(status, 201)
        self.assertEqual(r["entry"]["start"], 1_800_000_000)       # Serverzeit
        self.assertIsNone(r["entry"]["duration_s"])                 # Dauer erst beim Stop

        t = self.call("GET", "/api/timer")[1]
        self.assertTrue(t["running"])
        self.assertIn("Alpha", t["message"])

        # Wechseln: mit switch wird Alpha gestoppt
        with mock.patch("app.db.now", return_value=1_800_000_000 + 600):
            status, r = self.call("POST", "/api/timer/start", {"customer_id": b["id"], "switch": True})
        self.assertEqual(status, 201)
        self.assertEqual(r["stopped"]["duration_s"], 600)

        with mock.patch("app.db.now", return_value=1_800_000_000 + 600 + 5400):
            status, r = self.call("POST", "/api/timer/stop", {"note": "Rasen"})
        self.assertEqual((status, r["entry"]["duration_s"], r["entry"]["note"]), (200, 5400, "Rasen"))
        self.assertIn("Gestoppt: Beta – 1:30 h", r["message"])

        status, r = self.call("GET", f"/api/customers/{a['id']}/entries")
        self.assertEqual((status, len(r["entries"]), r["total_s"]), (200, 1, 600))

    def test_parallel_timers(self):
        """Mehrere Timer gleichzeitig: ohne switch zusätzlich, Stopp gezielt oder alle."""
        a, b, c = self.customer("Alpha"), self.customer("Beta"), self.customer("Gamma")
        with mock.patch("app.db.now", return_value=1_800_000_000):
            self.call("POST", "/api/timer/start", {"customer_id": a["id"]})
        with mock.patch("app.db.now", return_value=1_800_000_000 + 60):
            status, r = self.call("POST", "/api/timer/start", {"customer_id": b["id"]})
        self.assertEqual(status, 201)
        self.assertEqual(r["stopped_entries"], [])
        self.assertIn("zusätzlich zu Alpha", r["message"])
        t = self.call("GET", "/api/timer")[1]
        self.assertEqual([e["customer"] for e in t["entries"]], ["Alpha", "Beta"])
        self.assertIn("Alpha", t["message"])
        self.assertIn("Beta", t["message"])

        # Verwerfen ohne Angabe ist bei mehreren Timern nicht eindeutig
        self.assertEqual(self.call("POST", "/api/timer/discard")[0], 409)
        # Laufenden Timer auf einen Kunden umbuchen, der selbst schon läuft → verständlicher Konflikt
        s, r = self.call("PATCH", f"/api/entries/{t['entries'][0]['id']}", {"customer_id": b["id"]})
        self.assertEqual(s, 409)
        self.assertIn("läuft schon", r["message"])

        # gezielt stoppen (per Name), der andere läuft weiter
        with mock.patch("app.db.now", return_value=1_800_000_000 + 3600):
            status, r = self.call("POST", "/api/timer/stop", {"customer": "Alpha"})
        self.assertEqual((status, r["entry"]["duration_s"]), (200, 3600))
        self.assertIn("Läuft noch: Beta", r["message"])
        self.assertEqual(self.call("POST", "/api/timer/stop", {"customer": "Alpha"})[0], 409)

        # zweiten dazu, dann Stopp ohne Angabe → alle
        with mock.patch("app.db.now", return_value=1_800_000_000 + 3600):
            self.call("POST", "/api/timer/start", {"customer_id": c["id"]})
        with mock.patch("app.db.now", return_value=1_800_000_000 + 7200):
            status, r = self.call("POST", "/api/timer/stop")
        self.assertEqual((status, len(r["entries"]), r["running"]), (200, 2, False))
        self.assertIn("Beta (1:59 h)", r["message"])
        self.assertIn("Gamma (1:00 h)", r["message"])

        # switch stoppt alle anderen
        self.call("POST", "/api/timer/start", {"customer_id": a["id"]})
        self.call("POST", "/api/timer/start", {"customer_id": b["id"]})
        status, r = self.call("POST", "/api/timer/start", {"customer_id": c["id"], "switch": True})
        self.assertEqual(len(r["stopped_entries"]), 2)
        self.assertEqual([e["customer"] for e in self.call("GET", "/api/timer")[1]["entries"]], ["Gamma"])
        self.assertEqual(self.call("POST", "/api/timer/discard")[0], 200)   # nur einer → eindeutig

    def test_double_start_keeps_timer(self):
        """Doppelt getippt / Kurzbefehl zweimal: derselbe Kunde läuft weiter, kein 0-Minuten-Eintrag."""
        a = self.customer("Alpha")
        with mock.patch("app.db.now", return_value=1_800_000_000):
            first = self.call("POST", "/api/timer/start", {"customer_id": a["id"], "switch": True})[1]
        with mock.patch("app.db.now", return_value=1_800_000_000 + 120):
            status, r = self.call("POST", "/api/timer/start", {"customer_id": a["id"], "switch": True})
        self.assertEqual(status, 200)
        self.assertEqual(r["entry"]["id"], first["entry"]["id"])
        self.assertIn("Läuft bereits", r["message"])
        self.assertEqual(len(self.call("GET", "/api/entries")[1]), 1)

    def test_finish_forgotten_timer(self):
        """Stoppen vergessen: Ende nachträglich setzen – per Stopp mit end oder per PATCH."""
        a = self.customer("Alpha")
        with mock.patch("app.db.now", return_value=1_800_000_000):
            self.call("POST", "/api/timer/start", {"customer_id": a["id"]})
        with mock.patch("app.db.now", return_value=1_800_000_000 + 20 * 3600):
            self.assertEqual(self.call("POST", "/api/timer/stop", {"end": 1_800_000_000 + 30 * 3600})[0], 400)
            self.assertEqual(self.call("POST", "/api/timer/stop", {"end": 1_800_000_000 - 1})[0], 400)
            status, r = self.call("POST", "/api/timer/stop", {"end": 1_800_000_000 + 4 * 3600})
        self.assertEqual((status, r["entry"]["duration_s"]), (200, 4 * 3600))

        with mock.patch("app.db.now", return_value=1_900_000_000):
            eid = self.call("POST", "/api/timer/start", {"customer_id": a["id"]})[1]["entry"]["id"]
        with mock.patch("app.db.now", return_value=1_900_000_000 + 9 * 3600):
            self.assertEqual(self.call("PATCH", f"/api/entries/{eid}", {"start": 1_900_000_000 + 10 * 3600})[0], 400)
            status, e = self.call("PATCH", f"/api/entries/{eid}", {"end": 1_900_000_000 + 3600, "booked": True})
        self.assertEqual((status, e["running"], e["duration_s"], e["booked"]), (200, False, 3600, True))
        self.assertFalse(self.call("GET", "/api/timer")[1]["running"])

    def test_note_too_long(self):
        a = self.customer("Alpha")
        s, r = self.call("POST", "/api/entries", {"customer_id": a["id"], "start": "2026-12-01T08:00",
                                                  "end": "2026-12-01T09:00", "note": "x" * 3000})
        self.assertEqual(s, 400)
        self.assertIn("zu lang", r["message"])
        self.assertEqual(self.call("PATCH", f"/api/customers/{a['id']}", {"note": "x" * 3000})[0], 400)

    def test_unbook_many(self):
        a = self.customer("Alpha")
        for h in (8, 10):
            self.call("POST", "/api/entries", {"customer_id": a["id"], "start": f"2026-12-01T{h:02d}:00",
                                               "end": f"2026-12-01T{h + 1:02d}:00"})
        ids = self.call("POST", f"/api/customers/{a['id']}/book")[1]["entry_ids"]
        self.assertEqual(len(ids), 2)
        self.assertEqual(self.call("POST", "/api/entries/unbook", {"ids": "1,2"})[0], 400)
        status, r = self.call("POST", "/api/entries/unbook", {"ids": ids})
        self.assertEqual((status, r["unbooked_count"]), (200, 2))
        self.assertEqual(self.call("GET", f"/api/customers/{a['id']}/entries")[1]["unbooked_count"], 2)

    def test_broken_requests(self):
        """Kaputte Anfragen ergeben eine verständliche 400er-Meldung statt „Interner Fehler“."""
        import http.client
        for headers, body in (({"Content-Length": "abc"}, b""), ({"Content-Type": "application/json"}, b"\xff\xfe{")):
            con = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port)
            con.putrequest("POST", "/api/customers")
            con.putheader("Authorization", f"Bearer {TOKEN}")
            for k, v in headers.items():
                con.putheader(k, v)
            if "Content-Length" not in headers:
                con.putheader("Content-Length", str(len(body)))
            con.endheaders(body)
            r = con.getresponse()
            self.assertEqual(r.status, 400, headers)
            con.close()

    def test_service_worker_served(self):
        status, js = self.call("GET", "/sw.js", token=None)
        self.assertEqual(status, 200)
        self.assertIn("/api/", js)   # API wird ausdrücklich nicht zwischengespeichert

    def test_discard(self):
        self.customer("Gamma")
        self.call("POST", "/api/timer/start", {"customer": "Gamma"})
        self.assertEqual(self.call("POST", "/api/timer/discard")[0], 200)
        self.assertEqual(self.call("GET", "/api/entries")[1], [])

    def test_start_unknown_customer(self):
        self.assertEqual(self.call("POST", "/api/timer/start", {"customer": "Gibtsnicht"})[0], 404)
        self.assertEqual(self.call("POST", "/api/timer/start", {})[0], 400)

    # ----- Einträge, Auswertung -----
    def test_entries_summary_export(self):
        c = self.customer("Huber")
        s, e = self.call("POST", "/api/entries", {"customer_id": c["id"], "start": "2026-11-30T22:00",
                                                    "end": "2026-12-01T01:15", "note": "Nacht; Einsatz"})
        self.assertEqual((s, e["duration_s"]), (201, 3 * 3600 + 900))
        self.call("POST", "/api/entries", {"customer": "Huber", "start": "2026-12-03T08:00", "end": "2026-12-03T10:00"})
        self.assertEqual(self.call("POST", "/api/entries", {"customer": "Huber", "start": "2026-12-03T10:00",
                                                            "end": "2026-12-03T09:00"})[0], 400)

        nov = self.call("GET", "/api/summary?month=2026-11")[1]
        dec = self.call("GET", "/api/summary?month=2026-12")[1]
        self.assertEqual(nov["total_s"], 3 * 3600 + 900)   # zählt zum Monat des Beginns
        self.assertEqual(dec["total_s"], 7200)
        self.assertEqual(len(self.call("GET", f"/api/customers/{c['id']}/entries?from=2026-12-01&to=2026-12-31")[1]["entries"]), 1)

        s, upd = self.call("PATCH", f"/api/entries/{e['id']}", {"end": "2026-12-01T00:00", "note": "korrigiert"})
        self.assertEqual((s, upd["duration_s"], upd["note"]), (200, 7200, "korrigiert"))

        s, csv_text = self.call("GET", "/api/export.csv?month=2026-11")
        self.assertEqual(s, 200)
        lines = csv_text.strip().splitlines()
        self.assertEqual(lines[0], "Kunde;Kundennr.;Datum;Beginn;Ende;Dauer;Stunden;Notiz;Gebucht")
        self.assertEqual(lines[1], "Huber;;30.11.2026;22:00;00:00;2:00;2,00;korrigiert;")

        self.assertEqual(self.call("DELETE", f"/api/entries/{e['id']}")[0], 200)
        self.assertEqual(self.call("GET", f"/api/entries/{e['id']}")[0], 404)
        self.assertEqual(self.call("GET", "/api/summary?month=13-2026")[0], 400)

    def test_booking(self):
        c, other = self.customer("Buchung"), self.customer("Andere")
        e1 = self.call("POST", "/api/entries", {"customer_id": c["id"], "start": "2026-12-01T08:00", "end": "2026-12-01T09:00"})[1]
        e2 = self.call("POST", "/api/entries", {"customer_id": c["id"], "start": "2026-12-02T08:00", "end": "2026-12-02T10:30"})[1]
        self.call("POST", "/api/entries", {"customer_id": other["id"], "start": "2026-12-02T08:00", "end": "2026-12-02T09:00"})
        self.assertFalse(e1["booked"])

        r = self.call("GET", f"/api/customers/{c['id']}/entries")[1]
        self.assertEqual((r["unbooked_s"], r["booked_s"], r["unbooked_count"]), (12600, 0, 2))

        # einzeln buchen und wieder zurücknehmen
        s, b = self.call("PATCH", f"/api/entries/{e1['id']}", {"booked": True})
        self.assertEqual(s, 200)
        self.assertTrue(b["booked"] and b["booked_at"])
        r = self.call("GET", f"/api/customers/{c['id']}/entries")[1]
        self.assertEqual((r["unbooked_s"], r["booked_s"]), (9000, 3600))
        self.assertEqual(len(self.call("GET", f"/api/customers/{c['id']}/entries?booked=0")[1]["entries"]), 1)
        self.assertFalse(self.call("PATCH", f"/api/entries/{e1['id']}", {"booked": False})[1]["booked"])
        self.assertEqual(self.call("PATCH", f"/api/entries/{e1['id']}", {"booked": "vielleicht"})[0], 400)

        # laufender Timer wird beim „alle buchen“ ausgelassen und kann nicht einzeln gebucht werden
        run = self.call("POST", "/api/timer/start", {"customer_id": c["id"]})[1]["entry"]
        self.assertEqual(self.call("PATCH", f"/api/entries/{run['id']}", {"booked": True})[0], 409)
        s, r = self.call("POST", f"/api/customers/{c['id']}/book")
        self.assertEqual((s, r["booked_count"], r["booked_s"]), (200, 2, 12600))
        self.assertEqual(sorted(r["entry_ids"]), sorted([e1["id"], e2["id"]]))   # für „Rückgängig“
        self.assertIn("2 Einträge", r["message"])
        self.assertEqual(self.call("POST", f"/api/customers/{c['id']}/book")[1]["booked_count"], 0)
        self.call("POST", "/api/timer/stop")

        lst = {x["name"]: x for x in self.call("GET", "/api/customers")[1]}
        self.assertEqual(lst["Andere"]["unbooked_s"], 3600)          # anderer Kunde unberührt
        self.assertEqual(lst["Buchung"]["unbooked_s"], lst["Buchung"]["total_s"] - 12600)  # nur der gestoppte Timer
        self.assertEqual(self.call("GET", "/api/customers/9999/entries")[0], 404)
        csv_text = self.call("GET", f"/api/export.csv?customer_id={c['id']}&booked=1")[1]
        self.assertEqual(len(csv_text.strip().splitlines()), 3)      # Kopf + 2 gebuchte

        # direkt als gebucht nachtragen; ungültiger Wert legt nichts an
        s, e3 = self.call("POST", "/api/entries", {"customer_id": other["id"], "start": "2026-12-03T08:00",
                                                   "end": "2026-12-03T09:00", "booked": True})
        self.assertEqual(s, 201)
        self.assertTrue(e3["booked"] and e3["booked_at"])
        n = len(self.call("GET", f"/api/entries?customer_id={other['id']}")[1])
        self.assertEqual(self.call("POST", "/api/entries", {"customer_id": other["id"], "start": "2026-12-04T08:00",
                                                            "end": "2026-12-04T09:00", "booked": "kaputt"})[0], 400)
        self.assertEqual(len(self.call("GET", f"/api/entries?customer_id={other['id']}")[1]), n)

    def test_migration_old_database(self):
        import sqlite3
        path = Path(self.tmp.name) / "alt.db"
        con = sqlite3.connect(path)  # Schema vor dem Buchungsstatus
        con.executescript("""
            CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, color INTEGER NOT NULL DEFAULT 0,
                                    note TEXT NOT NULL DEFAULT '', created_ts INTEGER NOT NULL);
            CREATE TABLE entries (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id),
                                  start_ts INTEGER NOT NULL, end_ts INTEGER, duration_s INTEGER,
                                  note TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '');
            INSERT INTO customers VALUES (1, 'Alt', 0, '', 0);
            INSERT INTO entries VALUES (1, 1, 100, 200, 100, 'alt', '');""")
        con.commit()
        con.close()
        db.init(path)
        db.init(path)  # zweimal: idempotent
        con = db.connect(path)
        e = db.get_entry(con, 1)
        self.assertEqual((e["note"], e["duration_s"], e["booked"]), ("alt", 100, False))
        self.assertEqual(db.list_customers(con)[0]["unbooked_s"], 100)
        # Benutzer: ein Admin wurde angelegt, die alten Einträge gehören ihm, user_id ist NOT NULL
        users = db.list_users(con)
        self.assertEqual([(u["username"], u["is_admin"]) for u in users], [("admin", True)])
        self.assertEqual(e["user_id"], users[0]["id"])
        col = next(r for r in con.execute("PRAGMA table_info(entries)") if r["name"] == "user_id")
        self.assertEqual(col["notnull"], 1)
        with self.assertRaises(Exception):
            con.execute("INSERT INTO entries(customer_id, start_ts) VALUES (1, 5)")
        con.close()

    def test_migration_allows_parallel_timers(self):
        """Alte Datenbank mit „nur ein Timer“-Index: nach der Migration dürfen mehrere laufen."""
        import sqlite3
        path = Path(self.tmp.name) / "alt2.db"
        db.init(path)
        con = sqlite3.connect(path)
        con.execute("DROP INDEX entries_running_user_customer")
        con.execute("CREATE UNIQUE INDEX entries_one_running ON entries((1)) WHERE end_ts IS NULL")
        con.executescript("INSERT INTO customers(id, name, color, note, created_ts) VALUES (1, 'A', 0, '', 0), (2, 'B', 0, '', 0);")
        con.commit()
        con.close()
        db.init(path)
        con = db.connect(path)
        db.start_timer(con, 1, 1)
        db.start_timer(con, 1, 2)
        self.assertEqual(len(db.running(con, 1)), 2)
        con.close()

    # ----- Mehrere Benutzer -----
    def login(self, username, password):
        s, r = self.call("POST", "/api/login", {"username": username, "password": password}, token=None)
        self.assertEqual(s, 200, r)
        return r["token"]

    def make_user(self, username, admin=False, password="geheim-123456"):
        s, u = self.call("POST", "/api/users", {"username": username, "password": password, "is_admin": admin,
                                                "display_name": username.title()})
        self.assertEqual(s, 201, u)
        return u, self.login(username, password)

    def test_login_logout(self):
        s, r = self.call("POST", "/api/login", {"username": "admin", "password": "falsch-falsch"}, token=None)
        self.assertEqual((s, r["message"]), (401, "Benutzername oder Passwort falsch"))
        self.assertEqual(self.call("POST", "/api/login", {"username": "niemand", "password": "x" * 10}, token=None)[0], 401)
        tok = self.login("ADMIN", ADMIN_PW)  # Groß/klein egal
        s, me = self.call("GET", "/api/me", token=tok)
        self.assertEqual((s, me["username"], me["is_admin"], me["auth"]), (200, "admin", True, "session"))
        self.assertEqual(self.call("POST", "/api/logout", token=tok)[0], 200)
        self.assertEqual(self.call("GET", "/api/me", token=tok)[0], 401)

    def test_login_rate_limit(self):
        for _ in range(5):
            self.assertEqual(self.call("POST", "/api/login", {"username": "admin", "password": "falsch-falsch"},
                                       token=None)[0], 401)
        s, r = self.call("POST", "/api/login", {"username": "admin", "password": ADMIN_PW}, token=None)
        self.assertEqual(s, 429)
        self.assertIn("Fehlversuche", r["message"])

    def test_users_see_only_own_entries(self):
        c = self.customer("Gemeinsam")
        _, anna = self.make_user("anna")
        _, ben = self.make_user("ben")
        # Kunden sind gemeinsam
        self.assertEqual([x["name"] for x in self.call("GET", "/api/customers", token=ben)[1]], ["Gemeinsam"])
        s, ea = self.call("POST", "/api/entries", {"customer_id": c["id"], "start": "2026-12-01T08:00",
                                                    "end": "2026-12-01T10:00"}, token=anna)
        self.assertEqual(s, 201)
        self.assertEqual(ea["user"], "Anna")
        self.call("POST", "/api/entries", {"customer_id": c["id"], "start": "2026-12-01T09:00",
                                           "end": "2026-12-01T10:00"}, token=ben)
        self.assertEqual([e["id"] for e in self.call("GET", "/api/entries", token=anna)[1]], [ea["id"]])
        self.assertEqual(len(self.call("GET", "/api/entries", token=ben)[1]), 1)
        self.assertEqual(self.call("GET", "/api/summary?month=2026-12", token=anna)[1]["total_s"], 7200)
        self.assertEqual(self.call("GET", "/api/customers", token=ben)[1][0]["total_s"], 3600)
        # fremden Eintrag sehen ja, ändern/löschen nein
        self.assertEqual(self.call("GET", f"/api/entries/{ea['id']}", token=ben)[0], 200)
        for method, body in (("PATCH", {"note": "x"}), ("PATCH", {"booked": True, "note": "x"}), ("DELETE", None)):
            self.assertEqual(self.call(method, f"/api/entries/{ea['id']}", body, token=ben)[0], 403, method)
        # „Alle als gebucht“ ohne Angabe betrifft nur eigene Einträge
        self.call("POST", f"/api/customers/{c['id']}/book", token=ben)
        self.assertFalse(self.call("GET", f"/api/entries/{ea['id']}", token=anna)[1]["booked"])
        # Export ohne Benutzer-Spalte
        csv = self.call("GET", "/api/export.csv?month=2026-12", token=anna)[1]
        self.assertTrue(csv.startswith("Kunde;"))
        self.assertEqual(len(csv.strip().splitlines()), 2)

    def test_everyone_sees_and_books_all(self):
        c = self.customer("Gemeinsam")
        anna_u, anna = self.make_user("anna")
        _, ben = self.make_user("ben")
        s, ea = self.call("POST", "/api/entries", {"customer_id": c["id"], "start": "2026-12-01T08:00",
                                                    "end": "2026-12-01T10:00"}, token=anna)
        self.call("POST", "/api/entries", {"customer_id": c["id"], "start": "2026-12-01T11:00",
                                           "end": "2026-12-01T12:00"}, token=ben)
        # Ben sieht Annas und alle Zeiten
        self.assertEqual([e["id"] for e in self.call("GET", f"/api/entries?user_id={anna_u['id']}", token=ben)[1]], [ea["id"]])
        self.assertEqual(len(self.call("GET", "/api/entries?user_id=all", token=ben)[1]), 2)
        summ = self.call("GET", "/api/summary?month=2026-12&user_id=all", token=ben)[1]
        self.assertEqual({u["name"]: u["total_s"] for u in summ["users"]}, {"Anna": 7200, "Ben": 3600})
        self.assertTrue(self.call("GET", "/api/export.csv?month=2026-12&user_id=all", token=ben)[1].startswith("Benutzer;"))
        # Namensliste für die Auswahl – ohne Zahlen
        names = self.call("GET", "/api/users", token=ben)[1]
        self.assertEqual([u["display_name"] for u in names], ["Admin", "Anna", "Ben"])
        self.assertNotIn("entry_count", names[0])
        # Ben bucht Annas Eintrag und nimmt es wieder zurück
        s, e = self.call("PATCH", f"/api/entries/{ea['id']}", {"booked": True}, token=ben)
        self.assertEqual((s, e["booked"]), (200, True))
        self.assertEqual(self.call("POST", "/api/entries/unbook", {"ids": [ea["id"]]}, token=ben)[1]["unbooked_count"], 1)
        # „Alle als gebucht“ für alle Benutzer
        r = self.call("POST", f"/api/customers/{c['id']}/book?user_id=all", token=ben)[1]
        self.assertEqual(r["booked_count"], 2)
        self.assertTrue(self.call("GET", f"/api/entries/{ea['id']}", token=anna)[1]["booked"])

    def test_non_admin_forbidden(self):
        c = self.customer("Verboten")
        u, anna = self.make_user("anna")
        self.assertEqual(self.call("POST", "/api/users", {"username": "x1", "password": "geheim-123456"}, token=anna)[0], 403)
        self.assertEqual(self.call("PATCH", f"/api/users/{u['id']}", {"is_admin": True}, token=anna)[0], 403)
        self.assertEqual(self.call("POST", "/api/users/1/password", {"password": "neu-neu-neu"}, token=anna)[0], 403)
        self.assertEqual(self.call("GET", "/api/timer?user_id=1", token=anna)[0], 403)
        self.assertEqual(self.call("POST", "/api/timer/stop", {"user_id": 1}, token=anna)[0], 403)
        self.assertEqual(self.call("POST", "/api/entries", {"customer_id": c["id"], "user_id": 1,
                                                            "start": "2026-12-01T08:00", "end": "2026-12-01T09:00"},
                                   token=anna)[0], 403)
        self.assertEqual(self.call("DELETE", f"/api/customers/{c['id']}", token=anna)[0], 403)
        self.assertEqual(self.call("PATCH", f"/api/customers/{c['id']}", {"note": "darf ich"}, token=anna)[0], 200)

    def test_admin_sees_and_edits_all(self):
        c = self.customer("Admin-Kunde")
        anna_u, anna = self.make_user("anna")
        s, e = self.call("POST", "/api/entries", {"customer_id": c["id"], "start": "2026-12-02T08:00",
                                                  "end": "2026-12-02T09:30"}, token=anna)
        self.call("POST", "/api/entries", {"customer_id": c["id"], "start": "2026-12-02T10:00", "end": "2026-12-02T11:00"})
        # ohne Angabe: nur eigene; mit user_id: fremde; all: alle
        self.assertEqual(len(self.call("GET", "/api/entries")[1]), 1)
        self.assertEqual([x["id"] for x in self.call("GET", f"/api/entries?user_id={anna_u['id']}")[1]], [e["id"]])
        self.assertEqual(len(self.call("GET", "/api/entries?user_id=all")[1]), 2)
        s, summ = self.call("GET", "/api/summary?month=2026-12&user_id=all")
        self.assertEqual(summ["total_s"], 9000)
        self.assertEqual({u["name"]: u["total_s"] for u in summ["users"]}, {"Admin": 3600, "Anna": 5400})
        csv = self.call("GET", "/api/export.csv?month=2026-12&user_id=all")[1]
        self.assertTrue(csv.startswith("Benutzer;Kunde;"))
        self.assertIn("Anna;Admin-Kunde", csv)
        # bearbeiten, buchen, nachtragen für andere, löschen
        s, e2 = self.call("PATCH", f"/api/entries/{e['id']}", {"note": "vom Admin", "booked": True})
        self.assertEqual((s, e2["note"], e2["booked"], e2["user_id"]), (200, "vom Admin", True, anna_u["id"]))
        s, n = self.call("POST", "/api/entries", {"customer_id": c["id"], "user_id": anna_u["id"],
                                                  "start": "2026-12-03T08:00", "end": "2026-12-03T09:00"})
        self.assertEqual((s, n["user_id"]), (201, anna_u["id"]))
        self.assertEqual(len(self.call("GET", "/api/entries", token=anna)[1]), 2)
        self.assertEqual(self.call("POST", "/api/entries", {"customer_id": c["id"], "user_id": 999,
                                                            "start": "2026-12-03T08:00", "end": "2026-12-03T09:00"})[0], 404)
        self.assertEqual(self.call("DELETE", f"/api/entries/{n['id']}")[0], 200)
        # Timer eines anderen stoppen
        self.call("POST", "/api/timer/start", {"customer_id": c["id"]}, token=anna)
        self.assertFalse(self.call("GET", "/api/timer")[1]["running"])
        self.assertTrue(self.call("GET", f"/api/timer?user_id={anna_u['id']}")[1]["running"])
        s, r = self.call("POST", "/api/timer/stop", {"user_id": anna_u["id"]})
        self.assertEqual(s, 200)
        self.assertFalse(self.call("GET", "/api/timer", token=anna)[1]["running"])

    def test_timers_per_user_same_customer(self):
        c = self.customer("Baustelle")
        _, anna = self.make_user("anna")
        _, ben = self.make_user("ben")
        self.assertEqual(self.call("POST", "/api/timer/start", {"customer": "Baustelle"}, token=anna)[0], 201)
        self.assertEqual(self.call("POST", "/api/timer/start", {"customer": "Baustelle"}, token=ben)[0], 201)
        self.assertEqual(len(self.call("GET", "/api/timer", token=anna)[1]["entries"]), 1)
        # Stopp ohne Angabe stoppt nur die eigenen
        self.call("POST", "/api/timer/stop", token=anna)
        self.assertFalse(self.call("GET", "/api/timer", token=anna)[1]["running"])
        self.assertTrue(self.call("GET", "/api/timer", token=ben)[1]["running"])
        self.assertEqual(len(self.call("GET", f"/api/entries?user_id=all&customer_id={c['id']}")[1]), 2)

    def test_last_admin_protected(self):
        self.assertEqual(self.call("PATCH", "/api/users/1", {"is_admin": False})[0], 409)
        self.assertEqual(self.call("PATCH", "/api/users/1", {"active": False})[0], 409)
        u, _ = self.make_user("chefin", admin=True)
        s, me = self.call("PATCH", "/api/users/1", {"is_admin": False})
        self.assertEqual((s, me["is_admin"]), (200, False))
        self.assertEqual(self.call("PATCH", f"/api/users/{u['id']}", {"active": False})[0], 409)

    def test_user_management(self):
        u, anna = self.make_user("anna")
        self.assertEqual(self.call("POST", "/api/users", {"username": "ANNA", "password": "geheim-123456"})[0], 409)
        self.assertEqual(self.call("POST", "/api/users", {"username": "kurz", "password": "123"})[0], 400)
        self.assertEqual(self.call("POST", "/api/users", {"username": "mit leer", "password": "geheim-123456"})[0], 400)
        names = [x["username"] for x in self.call("GET", "/api/users")[1]]
        self.assertEqual(names, ["admin", "anna"])
        # Passwort zurücksetzen meldet ab
        self.assertEqual(self.call("POST", f"/api/users/{u['id']}/password", {"password": "neues-passwort"})[0], 200)
        self.assertEqual(self.call("GET", "/api/me", token=anna)[0], 401)
        anna = self.login("anna", "neues-passwort")
        # eigenes Passwort ändern: altes muss stimmen, Sitzung bleibt
        self.assertEqual(self.call("POST", "/api/me/password", {"current": "falsch-falsch", "new": "x" * 10}, token=anna)[0], 400)
        self.assertEqual(self.call("POST", "/api/me/password", {"current": "neues-passwort", "new": "noch-neuer-1"},
                                   token=anna)[0], 200)
        self.assertEqual(self.call("GET", "/api/me", token=anna)[0], 200)
        # deaktivieren: Sitzung und Login ungültig
        s, x = self.call("PATCH", f"/api/users/{u['id']}", {"active": False, "display_name": "Anna B."})
        self.assertEqual((s, x["active"], x["display_name"]), (200, False, "Anna B."))
        self.assertEqual(self.call("GET", "/api/me", token=anna)[0], 401)
        self.assertEqual(self.call("POST", "/api/login", {"username": "anna", "password": "noch-neuer-1"}, token=None)[0], 401)

    def test_api_tokens(self):
        _, anna = self.make_user("anna")
        s, t = self.call("POST", "/api/me/tokens", {"name": "Apple Watch"}, token=anna)
        self.assertEqual(s, 201)
        self.assertTrue(t["token"].startswith("zt_"))
        self.assertEqual(t["header"], "Bearer " + t["token"])
        listed = self.call("GET", "/api/me/tokens", token=anna)[1]
        self.assertEqual([(x["name"], "token" in x) for x in listed], [("Apple Watch", False)])
        s, me = self.call("GET", "/api/me", token=t["token"])
        self.assertEqual((s, me["username"], me["auth"]), (200, "anna", "api_token"))
        self.assertEqual(self.call("GET", "/api/me/tokens")[1], [])  # Admin sieht fremde Tokens nicht
        self.assertEqual(self.call("DELETE", f"/api/me/tokens/{t['id']}")[0], 404)
        self.assertEqual(self.call("DELETE", f"/api/me/tokens/{t['id']}", token=anna)[0], 200)
        self.assertEqual(self.call("GET", "/api/me", token=t["token"])[0], 401)

    def test_legacy_token_is_first_admin(self):
        s, me = self.call("GET", "/api/me")
        self.assertEqual((s, me["id"], me["is_admin"], me["auth"]), (200, 1, True, "legacy"))

    def test_asset_version_in_index(self):
        import re
        with urllib.request.urlopen(self.base + "/") as r:
            html, cache = r.read().decode(), r.headers["Cache-Control"]
        self.assertNotIn("__V__", html)
        self.assertEqual(cache, "no-store")
        v = re.search(r'app\.js\?v=([0-9a-f]{10})"', html).group(1)
        self.assertIn(f'style.css?v={v}"', html)
        with urllib.request.urlopen(self.base + f"/app.js?v={v}") as r:
            self.assertIn("immutable", r.headers["Cache-Control"])
        # Der erste Knopf eines Dialogs ist nie „Abbrechen“, damit Enter speichert bzw. bestätigt
        for dialog in re.findall(r"<dialog.*?</dialog>", html, re.S):
            first = re.search(r'<button value="(\w+)"', dialog).group(1)
            self.assertNotEqual(first, "cancel", dialog[:60])
            if 'value="save"' in dialog and 'value="cancel"' in dialog:
                self.assertLess(dialog.index('value="save"'), dialog.index('value="cancel"'))

    def test_keepalive_after_error_with_body(self):
        """Fehlerantwort (401/404) vor dem Lesen des Anfragetexts: Die nächste Anfrage auf derselben
        Verbindung (Keep-Alive, wie Caddy sie nutzt) darf nicht mit dem Rest davon beginnen."""
        import http.client
        con = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        body = json.dumps({"choice": "Alle stoppen"})
        cases = [("POST", "/api/timer/stop", {"Authorization": ""}, 401),            # leerer Header
                 ("POST", "/api/timer/stop", {"Authorization": "Bearer falsch"}, 401),
                 ("POST", "/api/gibts-nicht", {"Authorization": f"Bearer {TOKEN}"}, 404),
                 ("PATCH", "/api/timer", {"Authorization": f"Bearer {TOKEN}"}, 405)]
        for method, path, headers, status in cases:
            con.request(method, path, body=body, headers={"Content-Type": "application/json", **headers})
            r = con.getresponse(); r.read()
            self.assertEqual(r.status, status, path)
            con.request("GET", "/api/timer/choices", headers={"Authorization": f"Bearer {TOKEN}"})
            r = con.getresponse()
            self.assertEqual((r.status, json.loads(r.read())), (200, ["Kein Timer läuft"]), f"nach {method} {path}")
        con.close()

    def test_news_seen_per_user(self):
        self.make_user("anna", password="anna-passwort-1")
        anna = self.login("anna", "anna-passwort-1")
        self.assertEqual(self.call("GET", "/api/me", token=anna)[1]["news_seen"], "")
        self.assertEqual(self.call("POST", "/api/me/news", {"id": "2026-12-x"}, token=anna)[0], 200)
        self.assertEqual(self.call("GET", "/api/me", token=anna)[1]["news_seen"], "2026-12-x")
        self.assertEqual(self.call("GET", "/api/me")[1]["news_seen"], "")          # andere Benutzer unberührt
        self.assertEqual(self.call("POST", "/api/me/news", {"id": ""}, token=anna)[0], 400)
        self.assertEqual(self.call("POST", "/api/me/news", {"id": "x" * 41}, token=anna)[0], 400)

    # ----- Server-Einstellungen -----
    def test_settings_admin_only_and_secrets_hidden(self):
        self.make_user("anna", password="anna-passwort-1")
        anna = self.login("anna", "anna-passwort-1")
        self.assertEqual(self.call("GET", "/api/settings", token=anna)[0], 403)
        self.assertEqual(self.call("PUT", "/api/settings/domain", {"domain": "x.example.de"}, token=anna)[0], 403)
        self.assertEqual(self.call("POST", "/api/settings/backup", token=anna)[0], 403)

        s, r = self.call("PUT", "/api/settings/domain", {"domain": "  Zeiten.Example.de. "})
        self.assertEqual((s, r["settings"]["domain"]), (200, "zeiten.example.de"), r)
        for bad in ["https://zeiten.example.de", "zeiten", "a b.de", "$(reboot).de", "x.de;reboot"]:
            self.assertEqual(self.call("PUT", "/api/settings/domain", {"domain": bad})[0], 400, bad)

        token = "AbCdEf0123456789_secret-TOKEN-xyz"
        s, r = self.call("PUT", "/api/settings/dyndns", {"name": "zeiten.example.de", "token": f"Bearer {token}",
                                                         "proxied": False})
        self.assertEqual((s, r["settings"]["dyndns"]), (200, {"name": "zeiten.example.de", "proxied": False,
                                                              "token_set": True}), r)
        self.assertNotIn(token, json.dumps(self.call("GET", "/api/settings")[1]))
        home = Path(self.tmp.name)
        self.assertEqual((home / "cloudflare.token").read_text().strip(), token)
        self.assertEqual((home / "cloudflare.token").stat().st_mode & 0o777, 0o600)
        # leerer Token behält den alten, falscher wird abgelehnt
        self.call("PUT", "/api/settings/dyndns", {"name": "zeiten.example.de", "token": ""})
        self.assertEqual((home / "cloudflare.token").read_text().strip(), token)
        self.assertEqual(self.call("PUT", "/api/settings/dyndns", {"name": "x.de", "token": "zu kurz"})[0], 400)

        pw = "Sm'b \"Pass$(x)"   # Sonderzeichen landen nur in der Anmeldedatei
        s, r = self.call("PUT", "/api/settings/smb", {"share": r"\\nas\Backup Ordner", "dir": "zeitapp/server",
                                                      "user": "backup", "password": pw, "days": 60})
        self.assertEqual(s, 200, r)
        smb_set = r["settings"]["smb"]
        self.assertEqual((smb_set["share"], smb_set["dir"], smb_set["user"], smb_set["days"], smb_set["password_set"]),
                         ("//nas/Backup Ordner", "zeitapp/server", "backup", 60, True))
        self.assertNotIn("Pass", json.dumps(self.call("GET", "/api/settings")[1]))
        self.assertIn(f"password = {pw}", (home / "smb.credentials").read_text())
        self.assertEqual((home / "smb.credentials").stat().st_mode & 0o777, 0o600)
        # ohne Passwort speichern behält das alte
        self.call("PUT", "/api/settings/smb", {"share": "//nas/Backup Ordner", "user": "backup2"})
        self.assertIn(f"password = {pw}", (home / "smb.credentials").read_text())
        for bad in [{"share": "nas", "user": "u"}, {"share": "//nas/x;rm", "user": "u"},
                    {"share": "//nas/x", "user": "u", "dir": "../etc"}, {"share": "//nas/x", "user": ""},
                    {"share": "//nas/x", "user": "u", "days": -1}]:
            self.assertEqual(self.call("PUT", "/api/settings/smb", bad)[0], 400, bad)

        # config.env bleibt für die Shell harmlos: einlesen führt nichts aus und liefert die Werte
        import subprocess
        out = subprocess.run(["sh", "-c", f'set -a; . "{home}/config.env"; echo "$ZEITAPP_DOMAIN|$ZEITAPP_BACKUP_SMB_SHARE"'],
                             capture_output=True, text=True)
        self.assertEqual((out.returncode, out.stdout.strip()), (0, "zeiten.example.de|//nas/Backup Ordner"), out.stderr)

        # abschalten
        r = self.call("PUT", "/api/settings/smb", {"share": ""})[1]
        self.assertEqual((r["settings"]["smb"]["share"], (home / "smb.credentials").exists()), ("", False))
        r = self.call("PUT", "/api/settings/dyndns", {"name": "", "remove_token": True})[1]
        self.assertEqual(r["settings"]["dyndns"]["token_set"], False)

    def test_settings_backup_now_local(self):
        s, r = self.call("POST", "/api/settings/backup")
        self.assertEqual(s, 200, r)
        self.assertTrue(r["message"].startswith("Lokal gesichert: zeitapp-"), r)
        self.assertGreaterEqual(r["settings"]["backup"]["local_count"], 1)

    def test_settings_system_image(self):
        """Wöchentliches SD-Karten-Image: Einstellung in config.env, „Jetzt erstellen“ legt nur die Auslöser-Datei an."""
        from app import settings
        home = Path(self.tmp.name)
        self.make_user("anna", password="anna-passwort-1")
        anna = self.login("anna", "anna-passwort-1")
        self.assertEqual(self.call("PUT", "/api/settings/image", {"enabled": True}, token=anna)[0], 403)
        self.assertEqual(self.call("POST", "/api/settings/image/now", token=anna)[0], 403)
        root = home / "fake-root"
        root.mkdir(exist_ok=True)
        with mock.patch.object(settings, "IMAGE_SCRIPT", root / "zeitapp-system-image"), \
             mock.patch.object(settings, "IMAGE_PATH_UNIT", root / "zeitapp-image.path"), \
             mock.patch.object(settings, "IMAGE_STATUS", root / "status.json"):
            self.call("PUT", "/api/settings/smb", {"share": ""})
            s, r = self.call("PUT", "/api/settings/image", {"enabled": True, "keep": 4})
            self.assertEqual(s, 400, r)                                  # ohne Netzlaufwerk nicht einschaltbar
            s, r = self.call("PUT", "/api/settings/image", {"enabled": False, "keep": 3})
            self.assertEqual((s, r["settings"]["image"]["enabled"], r["settings"]["image"]["keep"]), (200, False, 3))
            for bad in (0, 53, "x"):
                self.assertEqual(self.call("PUT", "/api/settings/image", {"enabled": False, "keep": bad})[0], 400, bad)

            self.call("PUT", "/api/settings/smb", {"share": "//nas/backup", "user": "b", "password": "p"})
            s, r = self.call("PUT", "/api/settings/image", {"enabled": True, "keep": 6})
            img = r["settings"]["image"]
            self.assertEqual((s, img["enabled"], img["keep"], img["installed"]), (200, True, 6, False))
            self.assertIn("pi-image-setup.sh", r["message"])
            self.assertIn("ZEITAPP_IMAGE_WEEKLY=true", (home / "config.env").read_text())
            self.assertEqual(self.call("POST", "/api/settings/image/now")[0], 400)   # nicht eingerichtet

            (root / "zeitapp-system-image").touch()
            (root / "zeitapp-image.path").touch()
            s, r = self.call("POST", "/api/settings/image/now")
            self.assertEqual((s, r["settings"]["image"]["requested"]), (200, True), r)
            self.assertTrue((home / "backups" / ".image-request").exists())
            (home / "backups" / ".image-request").unlink()

            import time
            (root / "status.json").write_text(json.dumps({"ts": int(time.time()), "state": "running", "ok": False,
                                                          "message": "Image wird erstellt …"}))
            self.assertEqual(self.call("POST", "/api/settings/image/now")[0], 400)   # läuft schon
            (root / "status.json").write_text(json.dumps({"ts": 1, "state": "running", "ok": False, "message": ""}))
            st = self.call("GET", "/api/settings")[1]["image"]["status"]
            self.assertEqual((st["state"], st["ok"]), ("error", False))             # hängengeblieben
        self.call("PUT", "/api/settings/image", {"enabled": False})
        self.call("PUT", "/api/settings/smb", {"share": ""})

    def test_stop_choice_for_shortcut(self):
        """Kurzbefehl „Zeit stoppen“ mit Auswahl: /api/timer/choices → „Aus Liste auswählen“ → stop mit choice."""
        self.assertEqual(self.call("GET", "/api/timer/choices")[1], ["Kein Timer läuft"])
        s, r = self.call("POST", "/api/timer/stop", {"choice": "Kein Timer läuft"})
        self.assertEqual((s, r["message"]), (409, "Es läuft kein Timer"))

        for n in ["Huber", "Meier", "Alle stoppen"]:   # Kunde darf so heißen wie die Auswahl
            self.customer(n)
        self.call("POST", "/api/timer/start", {"customer": "Huber"})
        self.assertEqual(self.call("GET", "/api/timer/choices")[1], ["Huber"])   # einer: keine „Alle“-Zeile
        self.call("POST", "/api/timer/start", {"customer": "Meier"})
        self.assertEqual(self.call("GET", "/api/timer/choices")[1], ["Huber", "Meier", "Alle stoppen"])

        s, r = self.call("POST", "/api/timer/stop", {"choice": ["meier"]})   # Liste und Groß/Klein egal
        self.assertEqual((s, r["entry"]["customer"], r["running"]), (200, "Meier", True), r)
        self.assertIn("Läuft noch: Huber", r["message"])
        s, r = self.call("POST", "/api/timer/stop", {"choice": "Meier"})
        self.assertEqual((s, r["message"]), (409, "Für „Meier“ läuft kein Timer (mehr)"))
        s, r = self.call("POST", "/api/timer/stop", {"choice": "Kein Timer läuft"})   # veraltete Auswahl
        self.assertEqual(s, 409)
        self.assertTrue(self.call("GET", "/api/timer")[1]["running"])            # Huber läuft weiter

        self.call("POST", "/api/timer/start", {"customer": "Meier"})
        s, r = self.call("POST", "/api/timer/stop", {"choice": "Alle stoppen", "note": "fertig"})
        self.assertEqual((s, len(r["entries"]), r["running"]), (200, 2, False), r)
        self.assertEqual({e["note"] for e in r["entries"]}, {"fertig"})

    def test_recent_customers_for_shortcut(self):
        """Kurzbefehl „Zeit starten“: zuerst die 3 zuletzt verwendeten Kunden, darunter „Alle anzeigen“."""
        ids = {n: self.customer(n)["id"] for n in ["Albrecht", "Huber", "Meier", "Schulz", "Zimmermann"]}
        self.assertEqual(self.call("GET", "/api/customers/recent")[1], sorted(ids))   # noch nichts verwendet: alle
        for day, n in enumerate(["Zimmermann", "Huber", "Meier", "Albrecht", "Huber"], start=1):
            self.call("POST", "/api/entries", {"customer_id": ids[n], "start": f"2026-11-{day:02d}T08:00",
                                               "end": f"2026-11-{day:02d}T09:00"})
        self.assertEqual(self.call("GET", "/api/customers/recent")[1], ["Huber", "Albrecht", "Meier", "Alle anzeigen"])
        self.assertEqual(self.call("GET", "/api/customers/recent?n=1")[1], ["Huber", "Alle anzeigen"])
        self.assertEqual(self.call("GET", "/api/customers/recent?n=9")[1][-2:], ["Zimmermann", "Alle anzeigen"])
        self.call("POST", "/api/timer/start", {"customer": "Schulz"})   # laufender Timer zählt auch
        self.assertEqual(self.call("GET", "/api/customers/recent")[1][0], "Schulz")
        self.assertEqual(self.call("GET", "/api/customers/recent?n=9")[1], sorted(ids))   # alle schon drin: kein Knopf
        s, r = self.call("POST", "/api/timer/start", {"customer": "Alle anzeigen"})   # Kurzbefehl ohne „Wenn“
        self.assertEqual(s, 400)
        self.assertIn("kein Kunde", r["message"])

    def test_start_customer_variants(self):
        self.customer("Variante")
        for body in ({"customer": ["Variante"]}, {"kunde": "Variante"}, {"customer": {"name": "Variante"}}):
            s, r = self.call("POST", "/api/timer/start", dict(body, switch=True))
            self.assertIn(s, (200, 201), body)
            self.assertEqual(r["entry"]["customer"], "Variante")
            self.call("POST", "/api/timer/discard")
        s, r = self.call("POST", "/api/timer/start", {"customer": "  "})
        self.assertEqual(s, 400)
        self.assertIn("ist leer", r["message"])
        s, r = self.call("POST", "/api/timer/start", {"irgendwas": "Variante"})
        self.assertEqual(s, 400)
        self.assertIn("Schlüssel „customer“", r["message"])
        self.call("POST", "/api/timer/discard")

    def test_bad_json(self):
        req = urllib.request.Request(self.base + "/api/customers", data=b"{kaputt", method="POST",
                                     headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req)
        self.assertEqual(cm.exception.code, 400)
        cm.exception.close()

    def test_backup(self):
        self.customer("Backup-Test")
        out = backup(self.cfg.db_path, Path(self.tmp.name) / "bk", keep_days=30)
        self.assertTrue(out.exists() and out.stat().st_size > 0)


if __name__ == "__main__":
    unittest.main()
