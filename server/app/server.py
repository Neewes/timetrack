"""HTTP-Server: Anmeldung prüfen, JSON, statische PWA-Dateien."""
import hashlib
import hmac
import json
import logging
import mimetypes
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import api, db

log = logging.getLogger("zeitapp")
MAX_BODY = 64 * 1024
mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("text/javascript", ".js")


def make_handler(cfg):
    web_root = Path(cfg.web_dir).resolve()
    # Versionskennung für app.js/style.css: index.html lädt sie als „app.js?v=…“. So holt jedes Gerät
    # nach einem Deploy die neue Fassung, auch wenn Cloudflare/Browser die alte noch zwischenspeichern.
    digest = hashlib.sha256()
    for name in ("app.js", "style.css"):
        f = web_root / name
        if f.is_file():
            digest.update(f.read_bytes())
    asset_version = digest.hexdigest()[:10].encode()

    class Handler(BaseHTTPRequestHandler):
        server_version = "Zeitapp"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # ins Journal, ohne Header/Token
            log.info("%s %s", self.address_string(), fmt % args)

        def parse_request(self):
            self.body_read = 0   # pro Anfrage: wie viel vom Anfragetext schon gelesen ist
            return super().parse_request()

        def discard_body(self):
            """Ungelesenen Anfragetext verwerfen, bevor geantwortet wird. Sonst bleibt er bei Keep-Alive
            (Caddy hält die Verbindung offen) in der Leitung und wird als Anfang der NÄCHSTEN Anfrage gelesen –
            z. B. nach einem 401 kommt dann „{"choice":…}POST /api/timer/stop“ an und scheitert mit 400."""
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except (ValueError, AttributeError):
                length = 0
            rest = length - getattr(self, "body_read", 0)
            if rest <= 0:
                return
            if rest > MAX_BODY:
                self.close_connection = True   # zu groß zum Verwerfen: Verbindung danach schließen
                return
            self.rfile.read(rest)
            self.body_read = length

        # ----- Antworten -----
        def send(self, status, body, ctype, extra=None):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.discard_body()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def send_json(self, status, obj):
            self.send(status, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8",
                      {"Cache-Control": "no-store"})

        def error(self, status, message, code=None):
            self.send_json(status, {"error": code or str(status), "message": message})

        # ----- Methoden -----
        def do_GET(self):
            self.dispatch("GET")

        def do_HEAD(self):
            self.dispatch("GET")

        def do_POST(self):
            self.dispatch("POST")

        def do_PUT(self):
            self.dispatch("PUT")

        def do_PATCH(self):
            self.dispatch("PATCH")

        def do_DELETE(self):
            self.dispatch("DELETE")

        def sent_token(self):
            """Token aus „Authorization: Bearer <T>“, „Authorization: <T>“ (Bearer vergessen) oder „X-Token: <T>“."""
            auth = (self.headers.get("Authorization") or "").strip()
            if auth.lower().startswith("bearer"):
                auth = auth[6:]
            return (auth.strip() or (self.headers.get("X-Token") or "")).strip().strip('"\'')

        def authenticate(self, con):
            """(Benutzer, Art, Token-Hash, None) oder (None, None, None, Meldung) – die Meldung enthält nie den Tokenwert.
            Reihenfolge: Sitzung der Web-App, persönlicher API-Token, alter gemeinsamer Token (= erster Admin)."""
            token = self.sent_token()
            if not token:
                return None, None, None, "Nicht angemeldet – Header „Authorization“ mit Wert „Bearer <Token>“ fehlt"
            user, kind = db.user_for_token(con, token)
            if user:
                return user, kind, db.token_hash(token), None
            if any(hmac.compare_digest(token.encode(), t.encode()) for t in cfg.tokens):
                admin = db.first_admin(con)
                if admin:
                    return admin, "legacy", None, None
            return None, None, None, "Token ist falsch oder abgelaufen – bitte neu anmelden"

        def client_ip(self):
            """Absender-IP. Hinter Caddy (Verbindung von localhost) steht sie in X-Forwarded-For; Caddy
            überschreibt den Header selbst, ein vom Client gefälschter Wert kommt also nicht durch."""
            ip = self.client_address[0]
            fwd = self.headers.get("X-Forwarded-For")
            if fwd and ip in ("127.0.0.1", "::1"):
                ip = fwd.split(",")[-1].strip()
            return ip

        def log_auth_failure(self, problem):
            names = ", ".join(sorted(self.headers.keys()))
            auth = (self.headers.get("Authorization") or self.headers.get("X-Token") or "").strip()
            shape = f"{len(auth)} Zeichen, beginnt mit „Bearer “: {auth.lower().startswith('bearer ')}" if auth else "leer"
            log.warning("401 %s %s – %s (Token-Header: %s; Client: %s; Header: %s)",
                        self.command, urlsplit(self.path).path, problem, shape,
                        (self.headers.get("User-Agent") or "?")[:80], names)

        def read_body(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ValueError("Content-Length ist ungültig")
            if length < 0 or length > MAX_BODY:
                raise ValueError("Anfrage zu groß")
            raw = self.rfile.read(length) if length else b""
            self.body_read = length
            if not raw.strip():
                return {}
            ctype = self.headers.get("Content-Type", "")
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                raise ValueError("Body ist kein gültiges UTF-8")
            if "application/x-www-form-urlencoded" in ctype:
                return {k: v[0] for k, v in parse_qs(text).items()}
            try:
                body = json.loads(text)
            except json.JSONDecodeError:
                raise ValueError("Body ist kein gültiges JSON")
            if not isinstance(body, dict):
                raise ValueError("Body muss ein JSON-Objekt sein")
            return body

        def dispatch(self, method):
            url = urlsplit(self.path)
            path = url.path.rstrip("/") or "/"
            if not path.startswith("/api"):
                if method != "GET":
                    return self.error(405, "Methode nicht erlaubt")
                return self.static(path)
            if path == "/api/health":
                return self.send_json(200, {"ok": True})
            handler, params = api.match(method, path)
            if handler is None:
                if params:
                    return self.error(405, f"Erlaubt: {', '.join(sorted(set(params)))}")
                return self.error(404, "Unbekannter Pfad", "not_found")
            con = None
            body = {}
            try:
                con = db.connect(cfg.db_path)
                user = kind = hashed = None
                if not getattr(handler, "public", False):
                    user, kind, hashed, problem = self.authenticate(con)
                    if problem:
                        self.log_auth_failure(problem)
                        return self.error(401, problem, "unauthorized")
                body = self.read_body() if method in ("POST", "PUT", "PATCH") else {}
                result = handler(api.Request(con, cfg, params, parse_qs(url.query), body,
                                             user=user, auth=kind, token_hash=hashed, ip=self.client_ip()))
            except api.Unauthorized as e:
                return self.error(401, str(e), "unauthorized")
            except api.TooManyAttempts as e:
                return self.error(429, str(e), "too_many_attempts")
            except db.Forbidden as e:
                return self.error(403, str(e), "forbidden")
            except db.NotFound as e:
                return self.error(404, str(e), "not_found")
            except db.Conflict as e:
                return self.error(409, str(e), "conflict")
            except sqlite3.IntegrityError:
                return self.error(409, "Konflikt mit vorhandenen Daten", "conflict")
            except ValueError as e:
                shape = {k: type(v).__name__ for k, v in body.items()} if isinstance(body, dict) else type(body).__name__
                log.warning("400 %s %s – %s (Content-Type: %s; Felder: %s; Client: %s)", method, path, e,
                            self.headers.get("Content-Type", "-"), shape, (self.headers.get("User-Agent") or "?")[:60])
                return self.error(400, str(e), "bad_request")
            except Exception:
                log.exception("Fehler bei %s %s", method, path)
                return self.error(500, "Interner Fehler", "internal")
            finally:
                if con is not None:
                    con.close()
            if isinstance(result, api.CsvResponse):
                return self.send(200, result.text, "text/csv; charset=utf-8",
                                 {"Content-Disposition": f'attachment; filename="{result.filename}"',
                                  "Cache-Control": "no-store"})
            status, obj = result if isinstance(result, tuple) else (200, result)
            self.send_json(status, obj)

        def static(self, path):
            rel = "index.html" if path == "/" else path.lstrip("/")
            target = (web_root / rel).resolve()
            if web_root not in target.parents or not target.is_file():
                return self.error(404, "Nicht gefunden", "not_found")
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith(("json", "javascript")):
                ctype += "; charset=utf-8"
            data = target.read_bytes()
            if target.name == "index.html":
                data = data.replace(b"__V__", asset_version)
                cache = "no-store"
            elif "/icons/" in str(target) or "v=" in urlsplit(self.path).query:
                cache = "public, max-age=31536000, immutable"   # versionierte URL ändert sich mit dem Inhalt
            else:
                cache = "no-cache"
            self.send(200, data, ctype, {"Cache-Control": cache})

    return Handler


def serve(cfg):
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(message)s")
    db.init(cfg.db_path, cfg.admin_user, cfg.admin_password)
    httpd = ThreadingHTTPServer((cfg.host, cfg.port), make_handler(cfg))
    httpd.daemon_threads = True
    log.info("Zeitapp läuft auf http://%s:%d (DB %s)", cfg.host, cfg.port, cfg.db_path)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
