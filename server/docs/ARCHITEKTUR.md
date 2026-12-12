# Zeitapp-Server – Architektur und API

Kunden anlegen und Arbeitszeiten pro Kunde erfassen – für mehrere Benutzer, mit Admin-Rolle. Das iPhone bedient den Server über
eine PWA im Browser, die Apple Watch über Kurzbefehle per REST-API. Alles läuft selbst gehostet
auf einem eigenen Linux-Server oder -Container (z. B. Proxmox-LXC, Debian 13, `<server-ip>`). Im Heimnetz geht es per HTTP, öffentlich nur
per HTTPS. Es gibt keine Cloud und keine native App: Weiterentwickelt werden nur Web-App und API
(die frühere iPhone-/Watch-App ist eingestellt und aus dem Projekt entfernt).

```
                              Caddy (Reverse-Proxy, root-Dienst)
 Internet ── HTTPS :443 ──►  ┌──────────────────────────────┐
          ── HTTP  :80  ──►  │ nur Umleitung auf HTTPS (308)│
                             │                              │──► 127.0.0.1:8081  python3 -m app ──► SQLite
 Heimnetz ── HTTP  :8080 ──► │ nur private Absender-IPs,    │   (Sitzung/API-Token)  │                 │
 (iPhone, Watch)             │ sonst 403                    │                        └ liefert web/    └ Cron 03:17 → backups/
                             └──────────────────────────────┘
```

Öffentlich ist der Server **nur über HTTPS** erreichbar. Port 80 leitet ausschließlich um, die App selbst
lauscht nur auf `127.0.0.1`. Port 8080 mit einfachem HTTP bleibt für das Heimnetz, damit Kurzbefehle und PWA
im LAN ohne Zertifikat funktionieren. Er lauscht **nur über IPv4** (`tcp4/0.0.0.0`), über die öffentliche
IPv6-Adresse des Containers nimmt er also gar keine Verbindung an. Öffentliches IPv4 käme nur über eine
Portfreigabe im Router herein, die für 8080 nie angelegt wird. Zusätzlich antwortet er nur Absendern aus privaten Adressbereichen
(`10/8`, `172.16/12`, `192.168/16`, `fc00::/7`, `fe80::/10`, localhost). Anfragen von öffentlichen IPv4- und
IPv6-Adressen bekommen 403, auch wenn der Port versehentlich freigegeben würde.

## Stack und Begründung

| Entscheidung | Warum |
|---|---|
| **Python 3.13, nur Standardbibliothek** (`http.server`, `sqlite3`, `zoneinfo`) | Ist auf Debian 13 schon installiert. Es gibt kein pip, kein venv und keinen Build-Schritt, also auch keine Fremdpakete, die man aktuell halten muss. Der Dienst braucht etwa 20 MB RAM und passt gut auf den kleinen Container. |
| **SQLite** (WAL-Modus) | Eine einzige Datei ohne eigenen Datenbankdienst, die sich leicht sichern lässt. Für ein paar Geräte im LAN mehr als ausreichend. |
| **Caddy als Reverse-Proxy** (Debian-Paket) | Holt und verlängert Let's-Encrypt-Zertifikate selbst, sobald eine Domain eingetragen ist. Bis dahin gibt es HTTPS mit Caddys eigener CA. Die Konfiguration ist kurz und wird aus `config.env` erzeugt (`deploy/caddy.sh`). Der App-Benutzer lädt sie über die Admin-API auf `localhost:2019` neu, dafür braucht es kein root. |
| **systemd-User-Dienst + Linger** | Die App läuft vollständig unter einem eigenen Benutzer (`ZEITAPP_USER`, Standard `claude`). Root war nur einmal nötig, für `apt install`, `loginctl enable-linger` und `/etc/caddy/Caddyfile`, das nur `/srv/zeitapp/caddy/*.caddy` importiert. Deploy, Neustart und Domain-Wechsel gehen ohne root. |
| **Vanilla-JS-PWA** | Kein Framework und kein Build. Wenige Dateien, die der Python-Server selbst ausliefert. Ein kleiner Service Worker (`sw.js`) lädt immer zuerst frisch und hält nur für den Fall ohne Netz eine Kopie der Oberfläche bereit; die API wird nie zwischengespeichert. |

## Ordner

| Pfad (Repo) | Inhalt |
|---|---|
| `server/app/config.py` | Konfiguration aus Umgebungsvariablen |
| `server/app/db.py` | Schema, Migration, Benutzer/Passwörter/Sitzungen/API-Tokens, Datenzugriff, Timer-Logik (je Benutzer mehrere Timer, höchstens einer pro Kunde, Serverzeit) |
| `server/app/api.py` | REST-Routen und Handler, Rechteprüfung, Login mit Fehlversuch-Sperre, Zeit-/Zeitraum-Parsing, CSV-Export |
| `server/app/server.py` | HTTP-Server, Anmeldung (Sitzung, API-Token, alter gemeinsamer Token), JSON-Fehler, statische PWA-Dateien |
| `server/app/backup.py` | konsistente Sicherung per SQLite-Backup-API, gzip, Aufräumen nach N Tagen |
| `server/web/` | PWA: `index.html`, `app.js`, `style.css`, `manifest.webmanifest`, `sw.js`, `icons/` |
| `server/deploy/` | `root-setup.sh` (einmalig root), `deploy.sh` (vom Rechner), `install.sh` (auf dem Server), `caddy.sh` (Proxy-Konfiguration erzeugen und neu laden), `set-domain.sh`, `zeitapp.service`, `backup.sh`, `config.env.example` |
| `server/tests/test_api.py` | End-to-End-Tests gegen echten HTTP-Server (`python3 -m unittest discover -s tests`) |

| Pfad (Container) | Inhalt |
|---|---|
| `/srv/zeitapp/releases/<datum>/` | ausgelieferte Versionen (die letzten 5 bleiben) |
| `/srv/zeitapp/current` | Symlink auf die aktive Version |
| `/srv/zeitapp/config.env` | Einstellungen, Startpasswort des ersten Admins (Rechte 600) |
| `/srv/zeitapp/data/zeitapp.db` | Datenbank |
| `/srv/zeitapp/backups/` | tägliche Sicherungen `zeitapp-JJJJ-MM-TT_HHMMSS.db.gz`, 30 Tage |
| `~<App-Benutzer>/.config/systemd/user/zeitapp.service` | Dienst |
| `/srv/zeitapp/caddy/zeitapp.caddy` | erzeugte Proxy-Konfiguration (von `/etc/caddy/Caddyfile` importiert) |

## Datenmodell

```sql
users(id, username UNIQUE NOCASE, display_name, password_hash, is_admin, active, created_ts)
sessions(id, user_id → users, token_hash UNIQUE, created_ts, last_ts, expires_ts)       -- Anmeldungen der Web-App
api_tokens(id, user_id → users, name, token_hash UNIQUE, hint, created_ts, last_ts)     -- persönliche Tokens für Kurzbefehle
customers(id, name UNIQUE NOCASE, color 0–7, note, created_ts)                          -- gemeinsam für alle Benutzer
entries(id, user_id → users NOT NULL, customer_id → customers, start_ts, end_ts NULL, duration_s NULL, note, source, booked_ts NULL)
UNIQUE INDEX entries_running_user_customer ON entries(user_id, customer_id) WHERE end_ts IS NULL
  -- pro Benutzer höchstens ein laufender Timer je Kunde; zwei Benutzer dürfen gleichzeitig beim selben Kunden sein
```

- **Benutzer:** Kunden sind gemeinsam, jeder Eintrag gehört genau einem Benutzer. Passwörter werden mit
  `hashlib.scrypt` (n=2¹⁴, r=8, p=1, Salt pro Benutzer) gespeichert, Sitzungs- und API-Tokens nur als SHA-256-Hash.
  Benutzer werden nicht gelöscht, sondern deaktiviert (ihre Zeiten bleiben). Deaktivieren beendet sofort alle
  Sitzungen und widerruft die API-Tokens. Der letzte aktive Admin kann weder deaktiviert noch herabgestuft werden.
- **Migration auf Benutzer:** Gibt es beim Start noch keinen Benutzer, legt der Server einen Admin an
  (`ZEITAPP_ADMIN_USER`, Standard `admin`, Passwort aus `ZEITAPP_ADMIN_PASSWORD`, sonst zufällig und einmalig im Journal).
  Bei einer älteren Datenbank wird `entries` dabei neu aufgebaut, damit `user_id` NOT NULL sein kann; alle vorhandenen
  Einträge gehören danach diesem Admin.

- Zeiten sind **Unix-Sekunden (UTC)**. Der Startzeitpunkt kommt immer von der Server-Uhr,
  `duration_s` wird erst beim Stop berechnet.
- Ein laufender Timer ist ein Eintrag ohne `end_ts`. Es können mehrere Timer gleichzeitig laufen; der partielle
  Unique-Index verhindert schon in der Datenbank, dass für denselben Kunden zwei laufen. Ältere Datenbanken mit dem
  früheren Index „nur ein Timer insgesamt“ (`entries_one_running`) werden beim Start automatisch umgestellt. Start und Stop laufen in `BEGIN IMMEDIATE`-Transaktionen.
- Monats- und Tagesgrenzen werden in `ZEITAPP_TZ` (Europe/Berlin) berechnet. Ein Eintrag zählt zum
  Tag bzw. Monat, in dem er beginnt.
- `booked_ts` ist der Zeitpunkt, an dem ein Eintrag als gebucht (abgerechnet) markiert wurde. NULL heißt ungebucht.
  Ältere Datenbanken bekommen die Spalte beim Start automatisch (`db.migrate`), vorhandene Einträge gelten dann als ungebucht.
- Sortierung der Kunden ist überall alphabetisch (Liste, Namen für Kurzbefehle, Monatsübersicht): Groß/klein egal,
  Umlaute zählen wie der Grundbuchstabe (Ä wie A), Zahlen nach Wert („Kunde 2“ vor „Kunde 10“).

## API

Basis-URL im Heimnetz: `http://<server-ip>:8080`. Öffentlich: `https://<domain>` (bis dahin
`https://<server-ip>` mit internem Zertifikat). Alle Antworten sind JSON (UTF-8). Ausnahme ist der CSV-Export.

**Authentifizierung:** Jeder Aufruf unter `/api/` außer `/api/health` und `/api/login` braucht den Header
`Authorization: Bearer <TOKEN>` (alternativ `X-Token: <TOKEN>`). Als Token zählt, in dieser Reihenfolge:
1. ein **Sitzungs-Token** aus `POST /api/login` (Web-App; 90 Tage gültig, verlängert sich bei Benutzung),
2. ein **persönlicher API-Token** (`zt_…`, für Kurzbefehle, unter „Mein Konto“ erzeugt und widerrufbar),
3. *veraltet:* ein gemeinsamer Token aus `ZEITAPP_TOKENS` – gilt als der älteste aktive Admin.

**Rechte:**
- **Sehen und buchen darf jeder alles:** Mit `?user_id=<id>` bzw. `?user_id=all` liefern Einträge, Kundenzeiten,
  Monatsübersicht und CSV die Zeiten anderer bzw. aller; ohne Angabe die eigenen. Fremde Einträge darf jeder als
  gebucht/ungebucht markieren (`PATCH` nur mit `booked`, `/api/entries/unbook`, `/api/customers/{id}/book?user_id=…`).
- **Nur Admins:** fremde Einträge sonst ändern oder löschen, für andere nachtragen oder deren Timer bedienen
  (`"user_id"` im Body), Benutzerverwaltung, Kunden löschen (es löscht die Zeiten aller Benutzer mit). Sonst `403`.
- Kunden anlegen und bearbeiten darf jeder.

**Fehler:** `{"error": "<code>", "message": "<deutscher Text>"}` mit Status
`400` (ungültige Eingabe), `401` (nicht angemeldet / falsches Passwort), `403` (keine Berechtigung), `404` (nicht gefunden),
`405`, `409` (Konflikt, z. B. kein Timer läuft), `429` (zu viele Fehlversuche beim Anmelden), `500`.

### Anmeldung und Konto

| Methode | Pfad | Body | Antwort |
|---|---|---|---|
| POST | `/api/login` | `{"username", "password"}` | `{"token", "user"}` · `401` bei falschen Daten · `429` nach 5 Fehlversuchen pro IP und Name (bzw. 30 pro IP) in 15 min |
| POST | `/api/logout` | – | beendet die aktuelle Sitzung |
| GET | `/api/me` | – | `{id, username, display_name, is_admin, active, created, auth}` – `auth`: `session`, `api_token` oder `legacy` |
| POST | `/api/me/password` | `{"current", "new"}` (mind. 8 Zeichen) | andere Sitzungen werden abgemeldet, diese bleibt |
| GET | `/api/me/tokens` | – | eigene API-Tokens: `id, name, hint, created, last_used` (ohne Klartext) |
| POST | `/api/me/tokens` | `{"name": "Apple Watch"}` | `201` mit `"token"` und `"header"` (`Bearer zt_…`, fertig für den Header `Authorization`) – der Klartext steht **nur** in dieser Antwort |
| DELETE | `/api/me/tokens/{id}` | – | widerruft den Token |

### Benutzerverwaltung (nur Admins, außer der Liste)

| Methode | Pfad | Body | Antwort |
|---|---|---|---|
| GET | `/api/users` | – | Admins: alle Benutzer mit `entry_count`, `last_seen`. Alle anderen: nur `id, username, display_name, is_admin, active` (für die Auswahl „wessen Zeiten“) |
| POST | `/api/users` | `{"username", "password", "display_name"?, "is_admin"?}` | `201` Benutzer · `409` bei vergebenem Namen (Groß/klein egal) |
| PATCH/PUT | `/api/users/{id}` | Teilmenge von `username, display_name, is_admin, active` | Benutzer · `409` beim letzten aktiven Admin |
| POST | `/api/users/{id}/password` | `{"password"}` | setzt das Passwort und meldet den Benutzer überall ab (API-Tokens bleiben) |

**Zeitangaben** im Body (`start`, `end`): ISO 8601 (`2026-12-01T08:00`, ohne Zone = Ortszeit) oder Unix-Sekunden.
**Zeiträume** als Query: `?month=2026-12` oder `?from=2026-12-01&to=2026-12-31` (`to` inklusive).

### Kunden

| Methode | Pfad | Body / Query | Antwort |
|---|---|---|---|
| GET | `/api/customers` | `user_id`? | Liste, alphabetisch: `id, name, color, note, created, total_s, unbooked_s, entry_count, last_used` (Summen nur aus den eigenen bzw. gewählten Zeiten), `all_entry_count` (Einträge aller Benutzer) |
| GET | `/api/customers/names` | – | `["Albrecht", "Bäcker Huber", …]`, gedacht für „Aus Liste auswählen“ im Kurzbefehl |
| GET | `/api/customers/recent` | `?n=3` | Die n zuletzt vom Benutzer verwendeten Kunden (neueste zuerst) plus `"Alle anzeigen"` – Kurzauswahl für „Zeit starten“ auf der Uhr. Ohne eigene Einträge oder wenn damit schon alle Kunden drin sind: alle Namen wie `/names` |
| POST | `/api/customers` | `{"name": "…", "color": 0–7?, "note": "…"?}` | `201` Kunde · `409` bei gleichem Namen |
| GET | `/api/customers/{id}` | – | Kunde |
| PATCH/PUT | `/api/customers/{id}` | beliebige Teilmenge von `name, color, note` | Kunde |
| DELETE | `/api/customers/{id}` | nur Admins; `?force=1` löscht samt Einträgen aller Benutzer | `{"deleted": id, "entries_deleted": n}` · `409` wenn Einträge vorhanden und kein `force` |
| GET | `/api/customers/{id}/entries` | `month` oder `from`/`to`, `limit`, `booked=0\|1`, `user_id`? | `{"customer", "entries": […], "total_s", "unbooked_s", "booked_s", "unbooked_count"}` |
| POST | `/api/customers/{id}/book` | `?user_id=`? | alle eigenen (bzw. gewählten) abgeschlossenen, ungebuchten Einträge als gebucht markieren: `{"booked_count", "booked_s", "entry_ids", "message"}` (`entry_ids` erlaubt „Rückgängig“) (ein laufender Timer bleibt ungebucht) |

### Timer

| Methode | Pfad | Body | Antwort |
|---|---|---|---|
| GET | `/api/timer` | `?user_id=` (Admins) | `{"running", "entries", "entry", "elapsed_s", "now", "message"}` – `entries` sind alle laufenden Timer (ältester zuerst), `entry` der zuletzt gestartete |
| POST | `/api/timer/start` | `{"customer_id": 3}` **oder** `{"customer": "Name"}`, optional `"note"`, `"source"`, `"switch": true` | `201` mit `entry`, `stopped_entries`, `message`. Andere laufende Timer laufen weiter („zusätzlich“). Mit `switch: true` werden sie vorher gestoppt („wechseln“). Läuft für den Kunden schon einer, bleibt er einfach weiterlaufen (`200`, „Läuft bereits …“ – schützt vor Doppeltipps und doppelt ausgelösten Kurzbefehlen) |
| POST | `/api/timer/stop` | optional Kunde (`"customer"`/`"customer_id"`) oder `"entry_id"`, optional `"note"`, optional `"end"` (früherer Zeitpunkt, wenn das Stoppen vergessen wurde; nicht in der Zukunft) | ohne Angabe werden **alle** laufenden Timer gestoppt · `{"entries", "entry", "running", "message"}` · `409` wenn keiner (passender) läuft |
| POST | `/api/timer/discard` | optional Kunde oder `"entry_id"` | verwirft einen versehentlich gestarteten Timer, ohne zu speichern · `409`, wenn mehrere laufen und nicht gesagt ist, welcher |

Alle Timer-Endpunkte gelten für den angemeldeten Benutzer; Admins können mit `"user_id"` (bzw. `?user_id=`) die Timer
anderer stoppen oder verwerfen.

`message` ist ein fertiger deutscher Satz für Kurzbefehle, z. B.
`Gestartet: Huber um 14:03` · `Läuft: Huber seit 14:03 (0:42 h)` ·
`Gestoppt: Huber – 0:42 h (heute gesamt 3:10 h)` · `Gestoppt: Huber (0:42 h), Meier (1:10 h)` ·
`Gestartet: Meier um 14:05 (läuft zusätzlich zu Huber)` · `Kein Timer läuft`.

### Einträge und Auswertung

| Methode | Pfad | Body / Query | Antwort |
|---|---|---|---|
| GET | `/api/entries` | `customer_id`, `month` oder `from`/`to`, `limit`, `booked=0\|1`, `user_id`? | Liste, neueste zuerst: `id, user_id, user, customer_id, customer, start, end, duration_s, note, source, running, booked, booked_at` |
| POST | `/api/entries` | `{"customer_id" \| "customer", "start", "end", "note"?, "booked"?, "user_id"?}` | `201` Eintrag nachtragen (mit `booked: true` gleich als gebucht; `user_id` nur Admins) |
| GET | `/api/entries/{id}` | – | Eintrag |
| PATCH/PUT | `/api/entries/{id}` | Teilmenge von `customer_id`/`customer`, `start`, `end`, `note`, `booked` (true/false), `user_id` (nur Admins: anderem Benutzer zuordnen) | Eintrag (Dauer wird neu berechnet; `booked: true` setzt `booked_at` auf jetzt, `false` nimmt die Buchung zurück). Bei einem laufenden Timer beendet ein `end` (nicht in der Zukunft) den Timer; sein `start` darf nicht in der Zukunft liegen. Notizen max. 2000 Zeichen |
| DELETE | `/api/entries/{id}` | – | `{"deleted": id}` |
| POST | `/api/entries/unbook` | `{"ids": [1, 2, 3]}` | `{"unbooked_count": n}` – Buchung mehrerer Einträge zurücknehmen (Rückgängig nach „Alle als gebucht markieren“) |
| GET | `/api/summary` | `month` oder `from`/`to`, `user_id`? | `{"from", "to", "customers": [{id, name, color, total_s, unbooked_s, entry_count}], "total_s", "unbooked_s"}`, bei `user_id=all` zusätzlich `"users": [{id, name, total_s, unbooked_s, entry_count}]` |
| GET | `/api/export.csv` | `month` oder `from`/`to`, `customer_id`, `booked=0\|1`, `user_id`? | CSV für Excel: `Kunde;Datum;Beginn;Ende;Dauer;Stunden;Notiz;Gebucht`, bei `user_id=all` vorne zusätzlich `Benutzer` (Gebucht = Datum der Buchung; Semikolon, Dezimalkomma, UTF-8 mit BOM) |
| GET | `/api/health` | – | `{"ok": true}` (ohne Token) |

### Beispiele

```bash
T='<TOKEN>'; B=http://<server-ip>:8080
curl -H "Authorization: Bearer $T" $B/api/customers
curl -H "Authorization: Bearer $T" -H 'Content-Type: application/json' -d '{"name":"Huber"}' $B/api/customers
curl -H "Authorization: Bearer $T" -H 'Content-Type: application/json' -d '{"customer":"Huber","switch":true}' $B/api/timer/start
curl -H "Authorization: Bearer $T" $B/api/timer
curl -H "Authorization: Bearer $T" -X POST $B/api/timer/stop
curl -H "Authorization: Bearer $T" "$B/api/summary?month=2026-12"
```

## Sicherheit

- Von außen ist nur HTTPS erreichbar (443, mit HSTS). Port 80 leitet ausschließlich um, Port 8080 lehnt öffentliche
  Absender ab, und die App selbst lauscht nur auf `127.0.0.1:8081`. Im Router werden nur **TCP 80 und 443** freigegeben,
  **nicht 8080 und nicht 22**.
- Jeder Benutzer meldet sich mit eigenem Passwort an (scrypt-Hash). Beim Login gibt es eine Sperre nach Fehlversuchen
  (im Speicher, pro IP und Benutzername). Hinter Caddy wird die echte Absender-IP aus `X-Forwarded-For` genommen – nur
  bei Verbindungen von localhost, und Caddy überschreibt den Header selbst.
- Sitzungs- und API-Tokens sind zufällig (32 bzw. 24 Byte) und liegen nur als SHA-256-Hash in der Datenbank. Sie werden
  nicht geloggt; zu jeder Anfrage stehen nur Methode, Pfad und Status im Journal. Die alten gemeinsamen Tokens werden in
  konstanter Zeit verglichen.
- Für jedes Gerät einen eigenen API-Token anlegen – er lässt sich unter „Mein Konto“ einzeln widerrufen. `ZEITAPP_TOKENS`
  ist nur noch für den Übergang da und sollte geleert werden, sobald alle Kurzbefehle umgestellt sind.
- Die PWA speichert ihren Sitzungs-Token im `localStorage` des iPhones; „Abmelden“ beendet die Sitzung auch auf dem Server.
  Alle Ausgaben im Frontend werden escaped.
- Statische Dateien werden nur aus `web/` ausgeliefert, Pfad-Traversal wird abgewiesen. Der Body ist auf 64 KB begrenzt.
