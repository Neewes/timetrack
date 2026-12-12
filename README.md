# timetrack

**Self-hosted time tracking per customer – a web app (PWA) for the phone, a REST API, and Apple Watch shortcuts.**
Python 3 standard library + SQLite, behind Caddy. No cloud, no framework, no build step, no third-party Python packages.

> **Language note:** The user interface, API messages and the detailed docs in [`server/docs/`](server/docs/) are in
> **German**. This README is the English overview.

<table>
  <tr>
    <td align="center"><img src="docs/screenshots/timer.png" width="200" alt="Timer view with a running timer, recent customers and today's and this week's totals"><br><sub><b>Timer</b> – running timer, recent customers</sub></td>
    <td align="center"><img src="docs/screenshots/times.png" width="200" alt="Times view with monthly totals per customer and the entries by day"><br><sub><b>Times</b> – month overview, billed / open</sub></td>
    <td align="center"><img src="docs/screenshots/customers.png" width="200" alt="Customer list showing open (unbilled) time per customer"><br><sub><b>Customers</b> – open time at a glance</sub></td>
    <td align="center"><img src="docs/screenshots/customer.png" width="200" alt="Customer detail with unbilled total, mark-all-as-billed button and entries"><br><sub><b>Customer</b> – bill, export, start timer</sub></td>
  </tr>
</table>

<sub>Screenshots with fictional demo data.</sub>

---

## Contents

- [Features](#features)
- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Quick start (local)](#quick-start-local)
- [Installing on a server](#installing-on-a-server)
- [Configuration](#configuration)
- [Users and permissions](#users-and-permissions)
- [Using the web app](#using-the-web-app)
- [Apple Watch / iOS Shortcuts](#apple-watch--ios-shortcuts)
- [REST API](#rest-api)
- [Public access over HTTPS](#public-access-over-https)
- [Backups](#backups)
- [Security](#security)
- [Project layout](#project-layout)
- [Development and tests](#development-and-tests)
- [License](#license)

---

## Features

- **Customers and timers** – tap a customer to start a timer, tap stop to save it. Several timers can run at once
  (at most one per customer and user), or you can *switch* and stop the others automatically.
- **Multiple users with an admin role** – customers are shared, every time entry belongs to one user.
  Everyone can see and mark everyone's times as billed; only admins edit or delete other people's entries and manage users.
- **Billed / unbilled** – mark single entries or all open time of a customer as billed (with undo), filter by status,
  and see the open time per customer at a glance.
- **Manual entries and corrections** – add forgotten time afterwards, fix a timer that was started too late,
  stop a timer at an earlier time, or discard one started by accident.
- **Monthly overview and CSV export** – totals per customer and per user, CSV ready for Excel
  (semicolon, decimal comma, UTF‑8 with BOM).
- **Installable PWA** – works in Safari on the iPhone (“Add to Home Screen”) and any modern browser.
  Auto-refresh, undo toasts, search once you have many customers.
- **Apple Watch via Shortcuts** – the API returns a ready-made sentence (`message`) for every call, so shortcuts
  only need to display it: *“Started: Huber at 14:03”*. A “recent customers” endpoint keeps the watch list short.
- **Personal API tokens** – one revocable token per device, created in the web app.
- **Admin server settings in the web app** – domain, Cloudflare DynDNS (AAAA record), backups, copy to an SMB share,
  and (on a Raspberry Pi) a weekly image of the whole SD card.
- **Tiny footprint** – about 20 MB RAM; runs well in a small LXC container or on a Raspberry Pi.

## How it works

```
                              Caddy (reverse proxy)
 Internet ── HTTPS :443 ──►  ┌──────────────────────────────┐
          ── HTTP  :80  ──►  │ redirect to HTTPS only (308) │
                             │                              │──► 127.0.0.1:8081  python3 -m app ──► SQLite
 Home LAN ── HTTP  :8080 ──► │ private source IPs only,     │   (session / API token)  │               │
 (phone, watch)              │ everything else gets 403     │                          └ serves web/   └ daily backup
                             └──────────────────────────────┘
```

- The app listens on `127.0.0.1` only; Caddy is the only thing facing the network.
- **Publicly** the server is reachable over **HTTPS only**. Caddy obtains and renews Let's Encrypt certificates
  automatically as soon as a domain is configured (until then it uses its own internal CA).
- **In the home network** plain HTTP on port `8080` stays available so the PWA and shortcuts work without a certificate.
  This port is IPv4-only and additionally rejects any non-private source address with `403`, even if it were
  forwarded by mistake.
- The service runs as an unprivileged **systemd user service** (with *linger*). Root is only needed once for
  `apt install` and the Caddy base config; deploys, restarts and domain changes need no root.

| Choice | Why |
|---|---|
| **Python 3, standard library only** (`http.server`, `sqlite3`, `zoneinfo`) | Already installed on Debian. No pip, no venv, no dependencies to keep up to date. |
| **SQLite** (WAL mode) | One file, no database server, easy to back up. Plenty for a small team. |
| **Caddy** (Debian package) | Automatic HTTPS, short generated config, reloadable through its local admin API without root. |
| **Vanilla JS PWA** | No framework, no build. A small service worker always fetches fresh and only keeps an offline copy of the UI; API responses are never cached. |

## Requirements

**Server**
- Debian 13 (or a similar systemd-based Linux) – a VM, an LXC container (e.g. Proxmox) or a Raspberry Pi
- Python 3 (developed and tested with 3.13, the version Debian 13 ships)
- A dedicated Unix user that runs the service – set with `ZEITAPP_USER`, default **`claude`**; the root setup creates it if missing
- A fixed IP address in your LAN

**Development machine**
- Python 3 (tests run before every deploy)
- SSH access with a key to `<user>@<server>` and, once, to `root@<server>`

**Optional**
- A domain pointing to your internet connection, with TCP 80 and 443 forwarded to the server
- A Cloudflare API token if you want the built-in DynDNS for the AAAA record
- An SMB share (NAS) for off-box backups

## Quick start (local)

No installation needed – just Python:

```bash
cd server
ZEITAPP_ADMIN_PASSWORD=local-admin-123 ZEITAPP_DB=/tmp/zeitapp.db python3 -m app
```

Open <http://localhost:8081> and sign in as `admin` / `local-admin-123`.

## Installing on a server

All commands are run from the repository root on your development machine.
`<server-ip>` is the fixed LAN address of your server.

### 1. Prepare the server (once, as root)

The app runs as its own unprivileged user. The default name is `claude`; pick another one with `ZEITAPP_USER`.
The examples below use the default.

Run the root setup. It creates the user if it does not exist, installs `sqlite3`, `curl`, `smbclient` and
**Caddy**, creates `/srv/zeitapp` for that user, writes `/etc/caddy/Caddyfile` (which only imports `/srv/zeitapp/caddy/*.caddy`) and enables linger.
It is safe to run again.

```bash
ssh root@<server-ip> 'sh -s' < server/deploy/root-setup.sh                      # user "claude"
ssh root@<server-ip> 'ZEITAPP_USER=timetrack sh -s' < server/deploy/root-setup.sh  # or any other name
```

When the script creates the user, it copies root's `authorized_keys` to it, so the key you used for root also works
for the app user. After this, root is no longer needed.
The optional `samba-setup.sh` and `pi-image-setup.sh` detect the user from the owner of `/srv/zeitapp`.

### 2. Configure the deploy target

```bash
cp server/deploy/deploy.local.example server/deploy/deploy.local
```

Edit `server/deploy/deploy.local` (it is git-ignored):

```sh
ZEITAPP_LIVE=<server-ip>                     # IP or host name of the server
ZEITAPP_USER=claude                          # user the app runs as on the server
ZEITAPP_KEY=$HOME/.ssh/id_ed25519_zeitapp    # SSH key for <user>@<server>
```

### 3. Deploy

```bash
server/deploy/deploy.sh
```

The script

1. runs the test suite,
2. copies `app/`, `web/` and `deploy/` to `/srv/zeitapp/releases/<timestamp>/` and switches the `current` symlink,
3. runs `install.sh` on the server, which on first run creates `config.env` with a random start password for the
   first admin, installs the systemd user service, generates and reloads the Caddy config, installs the backup
   cron job and restarts the service,
4. checks `GET /api/health` over the LAN port and HTTPS.

Run it again for every update. Data in `/srv/zeitapp/data` is kept; the last 5 releases stay in `releases/`.

Live deploys are only allowed from the `main` branch with a clean working tree. To deploy to a test machine
instead, override the target:

```bash
ZEITAPP_SSH=claude@<test-ip> server/deploy/deploy.sh
```

**Roll back** to a previous release:

```bash
ssh claude@<server-ip> 'cd /srv/zeitapp && ls releases && ln -sfn releases/<OLD_RELEASE> current && systemctl --user restart zeitapp'
```

### 4. First sign-in

```bash
ssh claude@<server-ip> 'grep ADMIN /srv/zeitapp/config.env'
```

Open `http://<server-ip>:8080`, sign in as `admin` with that password and change it right away under
**⚙︎ → Mein Konto** (*My account*).

## Configuration

Settings live in `/srv/zeitapp/config.env` (mode 600). See
[`server/deploy/config.env.example`](server/deploy/config.env.example) for all options. The most important:

| Variable | Default | Meaning |
|---|---|---|
| `ZEITAPP_ADMIN_USER` / `ZEITAPP_ADMIN_PASSWORD` | `admin` / random | First admin, only created while no user exists |
| `ZEITAPP_HOST` / `ZEITAPP_PORT` | `127.0.0.1` / `8081` | Where the app itself listens (behind Caddy) |
| `ZEITAPP_LAN_PORT` | `8080` | Plain-HTTP port for the home network |
| `ZEITAPP_LAN_BIND` | empty (= IPv4 only) | Bind address of the LAN port |
| `ZEITAPP_DOMAIN` | empty | Public domain for Let's Encrypt (empty = internal certificate) |
| `ZEITAPP_LAN_ONLY` | empty | `true` = no ports 80/443 at all, LAN port only (e.g. a test box) |
| `ZEITAPP_DYNDNS_NAME` / `ZEITAPP_DYNDNS_PROXIED` | empty / `true` | Cloudflare DynDNS for the AAAA record (token in `/srv/zeitapp/cloudflare.token`) |
| `ZEITAPP_TZ` | `Europe/Berlin` | Time zone for day and month boundaries |
| `ZEITAPP_DB` | `/srv/zeitapp/data/zeitapp.db` | Database file |
| `ZEITAPP_BACKUPS` / `ZEITAPP_BACKUP_DAYS` | `/srv/zeitapp/backups` / `30` | Local backups and retention |
| `ZEITAPP_TOKENS` | empty | *Deprecated* shared tokens (act as the first admin); migrate to personal tokens and leave empty |

After editing: `systemctl --user restart zeitapp`. Many of these can also be changed by admins in the web app under
**⚙︎ → Mein Konto → Server-Einstellungen**.

## Users and permissions

- On first start the server creates an **admin** (`admin`). Admins add employees in the **Benutzer** (*Users*) tab:
  user name, display name, start password, optional admin flag. Everyone changes their own password under *My account*.
- Users are never deleted, only **deactivated**: they can no longer sign in, their sessions and API tokens stop working
  immediately, their times are kept. The last active admin cannot be deactivated or demoted.

| Action | Everyone | Admins |
|---|---|---|
| Track, add and edit **own** times | ✓ | ✓ |
| **See** times of other users / all users | ✓ | ✓ |
| Mark anyone's entries as **billed / unbilled** | ✓ | ✓ |
| Create and edit customers | ✓ | ✓ |
| Edit or delete **other users'** entries, add time for them, control their timers | | ✓ |
| Delete customers (deletes their entries of all users) | | ✓ |
| Manage users, server settings | | ✓ |

## Using the web app

Open `http://<server-ip>:8080` (or your HTTPS domain). On the iPhone: Safari → **Share** → **Add to Home Screen**.
The installed app has its own storage, so you sign in once more there; sessions last 90 days and extend with use.

- **Timer** – tap a customer tile to start. While running you can add a note, change start time or customer,
  stop, or discard. Today's and this week's totals are shown below. A search field appears from 9 customers on.
- **Zeiten** (*Times*) – browse by month, filter by customer and *all / unbilled / billed*. Tap the circle to toggle
  billed, tap the row to edit. Export exactly what is shown as CSV.
- **Kunden** (*Customers*) – list with open (unbilled) time per customer. The customer view shows the open total,
  **mark all as billed** (with undo), CSV of unbilled time (e.g. for an invoice), and all entries.
- **User picker** – *my times / all users / a single user* in the Times tab and the customer view.

## Apple Watch / iOS Shortcuts

Shortcuts created on the iPhone appear on the Apple Watch automatically. Each one is just *“Get Contents of URL”*
plus *“Show Result”* of the `message` field.

1. In the web app go to **⚙︎ → Mein Konto → API-Tokens**, enter a name (e.g. “Apple Watch”) and create a token.
   The full header value `Bearer zt_…` is shown **once** – copy it.
2. In every *Get Contents of URL* action add the header `Authorization` with that value.

| Shortcut | Calls | Notes |
|---|---|---|
| **Start time** | `GET /api/customers/recent` → *Choose from List* → (if “Alle anzeigen”: `GET /api/customers/names` → *Choose from List*) → `POST /api/timer/start` with JSON `{"customer": <choice>, "switch": true, "source": "watch"}` | Shows the 3 most recent customers first, the full list on demand. `switch: false` keeps other timers running. |
| **Stop time** | `GET /api/timer/choices` → *Choose from List* → `POST /api/timer/stop` with JSON `{"choice": <choice>}` | Asks which timer if several run; offers “stop all”. An empty body stops all timers. |
| **Status** | `GET /api/timer` | e.g. *“Läuft: Huber seit 14:03 (0:42 h)”* |

Finish each shortcut with *Get Dictionary Value* `message` → *Show Result*, and enable **Show on Apple Watch**.
Add them as a watch-face complication for one-tap access. A step-by-step guide (German) is in
[`server/docs/EINRICHTUNG.md`](server/docs/EINRICHTUNG.md#5-kurzbefehle-für-die-apple-watch).

> Use `https://` once you have a domain: a redirect from `http://` drops the `Authorization` header.

## REST API

Base URL: `http://<server-ip>:8080` in the LAN, `https://<domain>` publicly. All responses are JSON (UTF-8),
except the CSV export.

**Authentication** – every call under `/api/` except `/api/health` and `/api/login` needs
`Authorization: Bearer <token>` (or `X-Token: <token>`). Accepted tokens, in this order:

1. a **session token** from `POST /api/login` (web app; valid 90 days, extended on use),
2. a **personal API token** (`zt_…`, created and revoked in the web app),
3. *deprecated:* a shared token from `ZEITAPP_TOKENS` (acts as the oldest active admin).

**Times** in bodies (`start`, `end`): ISO 8601 (`2026-12-01T08:00`, no zone = local time) or Unix seconds.
**Ranges** as query: `?month=2026-12` or `?from=2026-12-01&to=2026-12-31` (`to` inclusive).
Most read endpoints accept `?user_id=<id>` or `?user_id=all`.

**Errors** – `{"error": "<code>", "message": "<German text>"}` with status `400`, `401`, `403`, `404`, `405`,
`409` (conflict, e.g. no timer running), `429` (too many failed logins) or `500`.

### Endpoints

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/login` | `{"username", "password"}` → `{"token", "user"}` |
| POST | `/api/logout` | End the current session |
| GET | `/api/me` | Current user |
| POST | `/api/me/password` | `{"current", "new"}` (min. 8 chars); signs out other sessions |
| GET / POST / DELETE | `/api/me/tokens`, `/api/me/tokens/{id}` | List, create (`{"name"}`, plain token returned once), revoke personal API tokens |
| GET / POST | `/api/users` | List users / create user (admins) |
| PATCH | `/api/users/{id}` | Change `username`, `display_name`, `is_admin`, `active` (admins) |
| POST | `/api/users/{id}/password` | Set a user's password (admins) |
| GET / POST | `/api/customers` | List (with totals) / create `{"name", "color"?: 0–7, "note"?}` |
| GET | `/api/customers/names` | Plain list of names, for *Choose from List* |
| GET | `/api/customers/recent?n=3` | The n most recently used customers + `"Alle anzeigen"` |
| GET / PATCH / DELETE | `/api/customers/{id}` | Read / edit / delete (admins; `?force=1` deletes entries too) |
| GET | `/api/customers/{id}/entries` | Entries of a customer with totals |
| POST | `/api/customers/{id}/book` | Mark all finished, unbilled entries as billed (returns ids for undo) |
| GET | `/api/timer` | Running timers + `message` |
| GET | `/api/timer/choices` | List for the “stop” shortcut |
| POST | `/api/timer/start` | `{"customer_id"}` or `{"customer": "Name"}`, optional `note`, `source`, `switch` |
| POST | `/api/timer/stop` | Optional `customer` / `customer_id` / `entry_id` / `choice`, `note`, `end`; no target = stop all |
| POST | `/api/timer/discard` | Throw away a timer without saving |
| GET / POST | `/api/entries` | List (filters: `customer_id`, range, `booked=0\|1`, `limit`) / add an entry |
| GET / PATCH / DELETE | `/api/entries/{id}` | Read / edit (incl. `booked: true\|false`) / delete |
| POST | `/api/entries/unbook` | `{"ids": [...]}` – undo billing |
| GET | `/api/summary` | Totals per customer (and per user with `user_id=all`) |
| GET | `/api/export.csv` | CSV export (Excel-friendly) |
| GET | `/api/health` | `{"ok": true}`, no token required |

Full request/response details (German): [`server/docs/ARCHITEKTUR.md`](server/docs/ARCHITEKTUR.md#api).

### Examples

```bash
T='zt_your_token'; B=http://<server-ip>:8080
curl -H "Authorization: Bearer $T" $B/api/customers
curl -H "Authorization: Bearer $T" -H 'Content-Type: application/json' -d '{"name":"Huber"}' $B/api/customers
curl -H "Authorization: Bearer $T" -H 'Content-Type: application/json' -d '{"customer":"Huber","switch":true}' $B/api/timer/start
curl -H "Authorization: Bearer $T" $B/api/timer
curl -H "Authorization: Bearer $T" -X POST $B/api/timer/stop
curl -H "Authorization: Bearer $T" "$B/api/summary?month=2026-12"
curl -H "Authorization: Bearer $T" -o times.csv "$B/api/export.csv?month=2026-12&user_id=all"
```

## Public access over HTTPS

| Port | Who | What |
|---|---|---|
| **443** | everyone | HTTPS with HSTS → app |
| **80** | everyone | redirect to HTTPS / Let's Encrypt challenge only |
| **8080** | home network only | plain HTTP → app (IPv4 only, public sources get 403) |
| 8081 | the server itself | the app on `127.0.0.1` |

1. **DNS** – create an `A` record for your domain pointing to your public IPv4 (use DynDNS / a CNAME if it changes),
   optionally an `AAAA` record to the server's global IPv6. The built-in Cloudflare DynDNS can keep the AAAA record
   up to date.
2. **Router** – forward **only TCP 80 and 443** to the server. **Never** forward 8080 or 22.
3. **Set the domain** (or use the admin settings in the web app):

   ```bash
   ssh claude@<server-ip> '/srv/zeitapp/current/deploy/set-domain.sh time.example.com'
   ```

   Caddy fetches the certificate within seconds. `set-domain.sh ""` goes back to the internal certificate.
4. Re-add the PWA from the HTTPS address and switch the shortcut URLs to `https://time.example.com`.

## Backups

- **Daily** at 03:17 (server clock) a cron job makes a consistent copy via SQLite's backup API (safe while the service
  runs), gzips it to `/srv/zeitapp/backups/` and deletes copies older than `ZEITAPP_BACKUP_DAYS` (30).
- **SMB / NAS copy** – configure a share (`//nas/backup`) in the admin settings; each backup is also copied there
  (uses `smbclient`, no mount, so it works in unprivileged containers).
- **Weekly SD-card image** (Raspberry Pi only) – after a one-time `sudo sh /srv/zeitapp/current/deploy/pi-image-setup.sh`,
  a full image of the card is written to the share every Monday.
- **Read-only SMB share of the data** (optional, `deploy/samba-setup.sh`) – exposes CSV exports refreshed every
  10 minutes to the LAN.

Restore:

```bash
systemctl --user stop zeitapp
gunzip -c /srv/zeitapp/backups/zeitapp-YYYY-MM-DD_HHMMSS.db.gz > /srv/zeitapp/data/zeitapp.db
rm -f /srv/zeitapp/data/zeitapp.db-wal /srv/zeitapp/data/zeitapp.db-shm
systemctl --user start zeitapp
```

## Security

- Only HTTPS is reachable from outside; the app itself only listens on localhost.
- Passwords are hashed with **scrypt** (per-user salt). Session and API tokens are random and stored only as
  **SHA-256 hashes**; they are never logged.
- Login is rate-limited (5 failures per IP and user name, 30 per IP, within 15 minutes).
  The real client IP is taken from `X-Forwarded-For` only for connections from localhost (Caddy).
- One API token per device – revoke a lost device without touching the others.
- Static files are served from `web/` only (path traversal rejected), request bodies are limited to 64 KB,
  all output in the frontend is escaped.
- Secrets stay out of the repository: `config.env`, `cloudflare.token`, `smb.credentials` live on the server
  with mode 600; your deploy target lives in the git-ignored `deploy.local`.

Found a security issue? Please open a private security advisory on GitHub instead of a public issue.

## Project layout

```
server/
├── app/            Python server
│   ├── config.py     configuration from environment variables
│   ├── db.py         schema, migrations, users/sessions/tokens, timer logic
│   ├── api.py        REST routes, permissions, CSV export
│   ├── server.py     HTTP server, authentication, static files
│   ├── backup.py     consistent SQLite backups + retention
│   ├── settings.py   admin server settings (domain, DynDNS, SMB, image)
│   └── smb.py        copy backups to an SMB share
├── web/            PWA (index.html, app.js, style.css, sw.js, manifest, icons)
├── deploy/         install, deploy, Caddy, backup, DynDNS, Samba and Raspberry Pi scripts
├── docs/           detailed docs in German (setup guide, architecture & API)
└── tests/          end-to-end tests against a real HTTP server
```

On the server:

| Path | Content |
|---|---|
| `/srv/zeitapp/releases/<timestamp>/` | deployed releases (last 5 kept) |
| `/srv/zeitapp/current` | symlink to the active release |
| `/srv/zeitapp/config.env` | settings (mode 600) |
| `/srv/zeitapp/data/zeitapp.db` | database |
| `/srv/zeitapp/backups/` | daily backups |
| `~<user>/.config/systemd/user/zeitapp.service` | service unit |

## Development and tests

```bash
cd server
python3 -m unittest discover -s tests -v
ZEITAPP_ADMIN_PASSWORD=local-admin-123 ZEITAPP_DB=/tmp/zeitapp.db python3 -m app   # http://localhost:8081
```

The tests start a real HTTP server on a temporary database and exercise the API end to end.
There are no dependencies to install.

Useful commands on the server (as the app user):

| Task | Command |
|---|---|
| Status / restart | `systemctl --user status zeitapp` · `systemctl --user restart zeitapp` |
| Logs | `journalctl --user -u zeitapp -n 50` |
| Health check | `curl http://127.0.0.1:8080/api/health` |
| Backup now | `/srv/zeitapp/current/deploy/backup.sh` |
| Regenerate proxy config | `/srv/zeitapp/current/deploy/caddy.sh` |

## License

Copyright (C) 2026 Neewes

This program is free software: you can redistribute it and/or modify it under the terms of the
[GNU Affero General Public License v3.0](LICENSE) as published by the Free Software Foundation.
If you run a modified version as a network service, you must make its source code available to its users.
