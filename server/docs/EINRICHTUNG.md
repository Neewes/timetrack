# Zeitapp-Server – Einrichtung Schritt für Schritt

Server: Linux-Server oder -Container (z. B. Proxmox-LXC), Debian 13, feste IP **`<server-ip>`**, Port **8080**.
Adresse im Browser und in den Kurzbefehlen: **`http://<server-ip>:8080`**

Überblick und API-Beschreibung stehen in [ARCHITEKTUR.md](ARCHITEKTUR.md).

**App-Benutzer:** Die App läuft unter einem eigenen Linux-Benutzer. Standard ist `claude`; ein anderer Name wird
mit `ZEITAPP_USER` gesetzt – beim Root-Setup (`ssh root@<server-ip> 'ZEITAPP_USER=zeit sh -s' < …`) und in
`server/deploy/deploy.local`. Die Beispiele unten verwenden `claude`.

---

## 1. Server einrichten (einmalig)

Voraussetzungen auf dem Entwicklungsrechner:
- Der SSH-Schlüssel `~/.ssh/id_ed25519_zeitapp` ist beim Benutzer `claude` **und** einmalig bei `root` hinterlegt.
- Python 3 (für die Tests vor dem Deploy).

**1.1 Feste IP vergeben.** Im Router (FRITZ!Box: *Heimnetz → Netzwerk → Gerät des Servers → „Diesem
Netzwerkgerät immer die gleiche IPv4-Adresse zuweisen“*) die Adresse <server-ip> festlegen. Die
Kurzbefehle und die PWA verwenden genau diese Adresse.

**1.2 Einmalig als root.** Das Skript installiert `sqlite3` und `curl` (für die Wartung) sowie **Caddy**
(HTTPS-Reverse-Proxy). Es legt den App-Benutzer an, falls er fehlt (mit den SSH-Schlüsseln von root), legt `/srv/zeitapp` für ihn an, schreibt `/etc/caddy/Caddyfile` (importiert nur
`/srv/zeitapp/caddy/*.caddy`) und aktiviert *Linger*. Mit Linger starten die Dienste von `claude` beim Booten,
ohne dass sich jemand anmelden muss. Das Skript lässt sich gefahrlos wiederholen.

```bash
ssh -i ~/.ssh/id_ed25519_zeitapp root@<server-ip> 'sh -s' < server/deploy/root-setup.sh
```

Danach wird root nicht mehr gebraucht. Wer möchte, kann den root-Schlüssel wieder aus
`/root/.ssh/authorized_keys` entfernen.

## 2. Deploy

Einmalig das Ziel eintragen: `server/deploy/deploy.local.example` nach `server/deploy/deploy.local` kopieren
und `ZEITAPP_LIVE` (IP des Servers), `ZEITAPP_USER` (App-Benutzer) sowie `ZEITAPP_KEY` (SSH-Schlüssel) anpassen. Die Datei steht nicht im Git.

Dann aus dem Projektordner:

```bash
server/deploy/deploy.sh
```

Das Skript
1. führt die Tests aus (`server/tests/`),
2. kopiert `app/`, `web/` und `deploy/` nach `/srv/zeitapp/releases/<datum>/` und stellt den Symlink `current` um,
3. ruft auf dem Server `install.sh` als `claude` auf. Das legt beim ersten Mal `config.env` an, trägt ein
   zufälliges Startpasswort für den ersten Admin ein, installiert den systemd-User-Dienst, erzeugt die Caddy-Konfiguration und lädt sie neu
   (`caddy.sh`), trägt den Backup-Cronjob ein und startet den Dienst neu,
4. prüft `GET /api/health` über den LAN-Port und über HTTPS.

Bei Updates führt man einfach `deploy.sh` erneut aus. Die Daten in `/srv/zeitapp/data` bleiben erhalten, die
letzten 5 Versionen liegen unter `releases/`.

**Zurück auf die vorige Version:**
```bash
ssh -i ~/.ssh/id_ed25519_zeitapp claude@<server-ip> 'cd /srv/zeitapp && ls releases && ln -sfn releases/<ALTE_VERSION> current && systemctl --user restart zeitapp'
```

## 3. Benutzer einrichten

Beim ersten Start legt der Server einen **Admin** an (Benutzername `admin`). Sein Startpasswort steht in
`config.env`:

```bash
ssh -i ~/.ssh/id_ed25519_zeitapp claude@<server-ip> 'grep ADMIN /srv/zeitapp/config.env'
```

Fehlt es dort, steht es einmalig im Journal: `journalctl --user -u zeitapp | grep Startpasswort`.

1. In der Web-App mit `admin` und dem Startpasswort anmelden.
2. Unter **⚙︎ → Mein Konto** sofort ein eigenes Passwort setzen.
3. Unter **Benutzer** (Tab unten, nur für Admins) mit **＋ Benutzer** die Mitarbeiter anlegen: Benutzername für die
   Anmeldung, Anzeigename, Startpasswort. Wer auch Benutzer verwalten und alle Zeiten sehen soll, bekommt das Häkchen **Admin**.
4. Das Startpasswort weitergeben; jeder ändert es unter **Mein Konto** selbst.

Benutzer werden nicht gelöscht, sondern **deaktiviert** (Häkchen „aktiv“ entfernen): Sie können sich dann nicht mehr
anmelden, ihre Sitzungen und API-Tokens sind sofort ungültig, ihre Zeiten bleiben erhalten. Hat jemand sein Passwort
vergessen, setzt ein Admin im selben Dialog ein neues. Den letzten Admin kann man nicht deaktivieren oder herabstufen.

**Update von einer Version ohne Benutzer:** Beim ersten Start nach dem Update wird der Admin angelegt, und alle
bisherigen Zeiten gehören ihm. Die alten gemeinsamen Tokens in `ZEITAPP_TOKENS` funktionieren übergangsweise weiter und
gelten als dieser Admin – so laufen Kurzbefehle und PWA zunächst unverändert. Danach die Kurzbefehle auf persönliche
API-Tokens umstellen (Abschnitt 5) und `ZEITAPP_TOKENS=` leeren:

```bash
ssh -i ~/.ssh/id_ed25519_zeitapp claude@<server-ip> 'nano /srv/zeitapp/config.env && systemctl --user restart zeitapp'
```

## 4. PWA auf dem iPhone installieren

Das iPhone muss im **Heim-WLAN** sein.

1. **Safari** öffnen und `http://<server-ip>:8080` aufrufen.
2. Unten auf **Teilen** (Quadrat mit Pfeil) tippen, dann **„Zum Home-Bildschirm“** und **„Hinzufügen“** wählen.
3. Die neue App **„Zeiten“** vom Home-Bildschirm aus öffnen.
4. Mit **Benutzername und Passwort** anmelden.
   *Wichtig:* Die installierte App hat einen eigenen Speicher. Wer sich schon in Safari angemeldet hat, muss das in
   der App noch einmal tun. Die Anmeldung bleibt 90 Tage gültig und verlängert sich bei jeder Benutzung.
   Über das Zahnrad **⚙︎** oben rechts geht es zu **Mein Konto** (Passwort ändern, API-Tokens, Abmelden).

Bedienung:
- Oben rechts steht immer die passende Hauptaktion: **＋ Nachtragen** (Zeit nachträglich erfassen) bzw. in der
  Kundenliste **＋ Kunde**. Gelöschtes und „Alle als gebucht markieren“ lassen sich über **Rückgängig** im Hinweis
  unten einige Sekunden lang zurücknehmen. Die Ansicht aktualisiert sich alle 30 s und beim Zurückkehren in die App
  (z. B. nach Start/Stopp auf der Uhr).
- **Timer:** Kunden-Kachel antippen startet die Zeit. Läuft schon ein Timer, wird nach Rückfrage gewechselt.
  Während der Timer läuft, nimmt das Feld **„Notiz hinzufügen …“** eine Notiz auf (wird beim Stopp mitgespeichert),
  **Startzeit / Kunde ändern** korrigiert einen zu spät gestarteten Timer, **Stopp** speichert die Zeit,
  **Verwerfen** löscht einen versehentlich gestarteten Timer. Darunter stehen die Summen für **heute** und **diese Woche**.
  Ab 9 Kunden erscheint ein **Suchfeld**; Enter startet den Timer, wenn genau ein Kunde passt.
- **Zeiten:** Monat mit ‹ › wechseln (**zum aktuellen Monat** springt zurück). Filter nach **Kunde** und nach
  **Alle / Ungebucht / Gebucht**. Oben stehen die Summen pro Kunde mit offener Zeit, darunter die Einträge nach Tagen.
  **Kreis antippen** bucht einen Eintrag bzw. nimmt die Buchung zurück, **Zeile antippen** öffnet ihn zum Bearbeiten
  oder Löschen. **„Angezeigte Zeiten als CSV“** exportiert genau das, was gefiltert angezeigt wird.
- **Kunden:** **＋ Kunde** legt einen Kunden an (danach bietet der Hinweis „Timer starten“ an). Die Liste zeigt je Kunde
  die noch **offene (ungebuchte)** Zeit. Ein Antippen öffnet die **Kundenansicht**:
  - oben die Summe der ungebuchten Zeit und **„Alle als gebucht markieren“** (mit Rückfrage; ein laufender Timer bleibt offen),
  - **„CSV ungebucht“** exportiert die offenen Zeiten (z. B. für die Rechnung), **„▶ Timer starten“** startet für diesen Kunden,
  - darunter alle Zeiten nach Tagen, mit Filter **Alle / Ungebucht / Gebucht**,
  - **Kreis antippen** markiert einen Block als gebucht (✓, durchgestrichen) oder nimmt die Buchung zurück,
  - **Zeile antippen** öffnet den Eintrag zum Bearbeiten (inkl. Häkchen „gebucht“), **＋ Nachtragen** trägt einen Eintrag für diesen Kunden nach,
  - **„Kunde bearbeiten“** öffnet Umbenennen, Farbe und Notiz (Löschen nur für Admins, weil es die Zeiten aller Benutzer mitlöscht).
- **Jeder kann die Zeiten aller sehen und buchen.** Unter **Zeiten** und in der Kundenansicht gibt es die Auswahl
  **Meine Zeiten / Alle Benutzer / einzelner Benutzer**. Bei „Alle Benutzer“ stehen oben die Summen pro Person und an
  jeder Zeile der Name; der CSV-Export bekommt dann eine Spalte „Benutzer“. **Kreis antippen** bucht auch fremde
  Einträge, **„Alle als gebucht markieren“** gilt für die gerade gewählten Benutzer.
- Timer, Nachtragen und Bearbeiten gelten für die eigenen Zeiten. Kunden sind gemeinsam; zwei Mitarbeiter können
  gleichzeitig beim selben Kunden einen Timer laufen haben.
- **Admins** können fremde Einträge zusätzlich bearbeiten und löschen und beim Nachtragen den **Benutzer** auswählen.

Hinweis: Weil die Verbindung im LAN über HTTP läuft, gibt es keinen Offline-Modus. Die App braucht also das Heim-WLAN.

## 5. Kurzbefehle für die Apple Watch

Die Kurzbefehle legt man auf dem **iPhone** in der App **Kurzbefehle** an. Sie erscheinen dann automatisch
auf der Uhr. Die Uhr erreicht den Server, wenn sie selbst im Heim-WLAN ist oder das iPhone in der Nähe ist.

**Persönlichen Token holen:** In der Web-App unter **⚙︎ → Mein Konto → API-Tokens** einen Namen eintragen
(z. B. „Apple Watch“) und **Erzeugen** tippen. Angezeigt wird gleich der fertige Header-Wert `Bearer zt_…` – nur
dieses eine Mal. Mit **Kopieren** übernehmen und im Kurzbefehl als Wert des Headers `Authorization` einfügen
(ohne Anführungszeichen). So laufen Start und Stopp unter dem eigenen Namen. Jedes Gerät bekommt am besten
einen eigenen Token; geht eins verloren, widerruft man nur diesen.

Überall gilt:
- **Header:** Schlüssel `Authorization`, Wert `Bearer DEIN_TOKEN` (zwischen „Bearer“ und Token steht ein Leerzeichen).
- In der Aktion **„Inhalte von URL abrufen“** stellt man Methode, Header und Anfragetext über den Pfeil
  **›** bzw. **„Mehr anzeigen“** ein.
- Die Antwort enthält immer das Feld **`message`** mit einem fertigen Satz, auch bei Fehlern wie
  „Es läuft kein Timer“. Diesen Satz zeigt man an.

### 5.1 Kurzbefehl „Zeit starten“ (Kunde auswählen + Start)

Zuerst erscheinen nur die **3 zuletzt verwendeten Kunden** und darunter **„Alle anzeigen“** – auf der Uhr
ist der gewünschte Kunde so meist mit einem Tipp erreicht. Erst „Alle anzeigen“ öffnet die ganze Liste.

1. Kurzbefehle → **＋** → Name **„Zeit starten“**.
2. Aktion **„Inhalte von URL abrufen“**
   - URL: `http://<server-ip>:8080/api/customers/recent`
   - Methode: **GET**
   - Header: `Authorization` = `Bearer DEIN_TOKEN`
3. Aktion **„Aus Liste auswählen“**
   - Liste: **Inhalte der URL** (Variable aus Schritt 2)
   - Eingabeaufforderung: `Kunde?`
4. Aktion **„Wenn“**: **Ausgewähltes Objekt** · **ist** · `Alle anzeigen`
   - **im „Wenn“-Zweig:**
     - **„Inhalte von URL abrufen“** – URL `http://<server-ip>:8080/api/customers/names`, Methode **GET**,
       Header `Authorization` = `Bearer DEIN_TOKEN`
     - **„Aus Liste auswählen“** – Liste: **Inhalte der URL**, Eingabeaufforderung `Kunde?`
   - **im „Sonst“-Zweig:** Aktion **„Text“** mit der Variable **„Ausgewähltes Objekt“** (aus Schritt 3)
   - Nach **„Ende Wenn“** steht der gewählte Kunde in der Variable **„Wenn-Ergebnis“**.
5. Aktion **„Inhalte von URL abrufen“**
   - URL: `http://<server-ip>:8080/api/timer/start`
   - Methode: **POST**
   - Header: `Authorization` = `Bearer DEIN_TOKEN`
   - Anfragetext: **JSON** mit drei Feldern:
     - **Text** `customer` = Variable **„Wenn-Ergebnis“** (aus Schritt 4)
     - **Boolescher Wert** `switch` = **Wahr** (laufende Timer werden dann automatisch gestoppt – „wechseln“.
       Mit **Falsch** läuft der neue Timer zusätzlich zu den anderen)
     - **Text** `source` = `watch`
6. Aktion **„Wörterbuchwert abrufen“**: **Wert** für Schlüssel `message` in **Inhalte der URL** (aus Schritt 5).
7. Aktion **„Ergebnis anzeigen“**: **Wörterbuchwert**.
8. Oben auf den Namen → **ⓘ Info** → **„Auf Apple Watch anzeigen“** einschalten.

Die Uhr zeigt danach z. B.: *„Gestartet: Huber um 14:03“*.

Hinweise:
- Wer noch keine eigenen Zeiten hat (oder nur wenige Kunden), bekommt gleich die ganze Liste ohne „Alle anzeigen“.
- Mehr oder weniger Kunden in der Kurzauswahl: `…/api/customers/recent?n=5`.
- Der alte Kurzbefehl mit `/api/customers/names` in Schritt 2 und ohne „Wenn“ funktioniert weiter.

### 5.2 Kurzbefehl „Zeit stoppen“ (bei mehreren Timern fragen, welcher)

1. Neuer Kurzbefehl **„Zeit stoppen“**.
2. **„Inhalte von URL abrufen“**
   - URL: `http://<server-ip>:8080/api/timer/choices`
   - Methode: **GET**
   - Header: `Authorization` = `Bearer DEIN_TOKEN`
3. **„Aus Liste auswählen“**
   - Liste: **Inhalte der URL** (aus Schritt 2)
   - Eingabeaufforderung: `Welchen Timer stoppen?`
4. **„Inhalte von URL abrufen“**
   - URL: `http://<server-ip>:8080/api/timer/stop`
   - Methode: **POST**
   - Header: `Authorization` = `Bearer DEIN_TOKEN`
   - Anfragetext: **JSON** mit einem Feld **Text** `choice` = Variable **„Ausgewähltes Objekt“** (aus Schritt 3)
     (optional ein zweites Feld **Text** `note`, falls eine Notiz mitgegeben werden soll)
5. **„Wörterbuchwert abrufen“**: `message` in **Inhalte der URL** (aus Schritt 4).
6. **„Ergebnis anzeigen“**: **Wörterbuchwert**.
7. **ⓘ Info** → **„Auf Apple Watch anzeigen“**.

Was die Liste in Schritt 3 zeigt:
- **mehrere Timer:** die Kunden, z. B. *Huber*, *Meier* und darunter **Alle stoppen**
- **ein Timer:** nur diesen Kunden
- **kein Timer:** *Kein Timer läuft* – nach dem Tipp kommt die Meldung „Es läuft kein Timer“

Anzeige z. B.: *„Gestoppt: Huber – 1:25 h (heute gesamt 3:10 h). Läuft noch: Meier“*.

Der bisherige Kurzbefehl ohne Auswahl (nur Schritt 4 mit leerem Anfragetext) funktioniert weiter und stoppt
**alle** laufenden Timer auf einmal.

### 5.3 Kurzbefehl „Zeit-Status“

1. Neuer Kurzbefehl **„Zeit-Status“**.
2. **„Inhalte von URL abrufen“**
   - URL: `http://<server-ip>:8080/api/timer`
   - Methode: **GET**
   - Header: `Authorization` = `Bearer DEIN_TOKEN`
3. **„Wörterbuchwert abrufen“**: `message` in **Inhalte der URL**.
4. **„Ergebnis anzeigen“**: **Wörterbuchwert**.
5. **ⓘ Info** → **„Auf Apple Watch anzeigen“**.

Anzeige z. B.: *„Läuft: Huber seit 14:03 (0:42 h)“* oder *„Kein Timer läuft“*.

### 5.4 Auf der Uhr benutzen

- Auf der Apple Watch die App **Kurzbefehle** öffnen und den gewünschten Kurzbefehl antippen.
- Schneller geht es mit einer **Komplikation**: Zifferblatt lange drücken → **Bearbeiten** →
  Komplikation **Kurzbefehle** → „Zeit starten“ bzw. „Zeit stoppen“.
- Bei der Siri-Taste bzw. per Sprache funktioniert z. B. *„Hey Siri, Zeit stoppen“*.

### 5.5 Wenn etwas nicht klappt

| Anzeige | Ursache |
|---|---|
| „Nicht angemeldet …“ | Der Header kommt nicht an. Häufigste Ursache: URL beginnt mit `http://` statt **`https://`** – die Umleitung auf HTTPS verwirft den Token. Sonst: Schlüssel muss genau `Authorization` heißen (nicht `Authorization=…`), der Wert steht im **rechten** Feld. Nach dem Ändern der URL prüfen, ob der Header noch da ist |
| „Token ist falsch oder abgelaufen“ | Wert prüfen: `Bearer ` + Token, ohne Zeilenumbruch. Wurde der Token widerrufen oder der Benutzer deaktiviert, einen neuen erzeugen |
| PWA fragt unter der Domain erneut nach der Anmeldung | Normal: Unter jeder Adresse (Domain / Heimnetz-IP) speichert die App die Anmeldung getrennt |
| „Zu viele Fehlversuche“ beim Anmelden | Nach 5 falschen Passwörtern ist der Name für 15 Minuten gesperrt (ein Neustart des Dienstes hebt die Sperre auf) |

Was beim Server ankommt, zeigt das Log, mit den Header-Namen, aber ohne Tokenwert:
`journalctl --user -u zeitapp -n 20 | grep 401`
| „Kunde „…“ nicht gefunden“ | Kunde wurde umbenannt oder gelöscht, Liste wird beim nächsten Start neu geladen |
| Zeitüberschreitung / keine Verbindung | Uhr bzw. iPhone ist nicht im Heim-WLAN, oder der Server läuft nicht (siehe 6.) |

## 6. Öffentlicher Zugang über HTTPS

So ist der Server eingerichtet:

| Port | Wer | Was |
|---|---|---|
| **443** | alle | HTTPS mit HSTS → App |
| **80** | alle | nur Umleitung auf HTTPS (bzw. Zertifikatsprüfung von Let's Encrypt) |
| **8080** | nur Heimnetz | HTTP → App. Nur IPv4 (öffentliche IPv6 bleibt zu), öffentliche Absender bekommen 403 |
| 8081 | nur der Container selbst | die App (`127.0.0.1`) |

### 6.1 Solange es noch keine Domain gibt

HTTPS läuft schon, und zwar mit einem Zertifikat von Caddys eigener Zertifizierungsstelle. Browser warnen
deshalb, und Kurzbefehle lehnen die Verbindung ab. Im Heimnetz verwendet man weiter `http://<server-ip>:8080`, dort
ändert sich nichts. Im Router muss noch nichts freigegeben werden.

### 6.2 Domain eintragen (wenn sie da ist)

1. **DNS:** Für die Domain (z. B. `zeiten.example.de`) beim Anbieter einen Eintrag anlegen:
   - **A** auf die öffentliche IPv4 des Anschlusses. Bei wechselnder IP nimmt man DynDNS oder MyFRITZ!
     und setzt einen **CNAME** auf diese Adresse.
   - optional **AAAA** auf die IPv6 des Containers. Sie steht auf dem Container in `ip -6 addr show scope global`
     (nicht die mit `fd…` oder `fe80…`).
2. **Router (FRITZ!Box):** *Internet → Freigaben → Portfreigaben → Gerät für Freigaben hinzufügen →
   den Zeitapp-Server*. Dort **nur TCP 80 und TCP 443** freigeben, für IPv4 und, falls ein AAAA-Eintrag gesetzt ist, für IPv6.
   **Nicht** 8080 und nicht 22 freigeben.
3. **Auf dem Container** (als `claude`):
   ```bash
   ssh -i ~/.ssh/id_ed25519_zeitapp claude@<server-ip> '/srv/zeitapp/current/deploy/set-domain.sh zeiten.example.de'
   ```
   Caddy holt das Zertifikat innerhalb weniger Sekunden von Let's Encrypt und verlängert es danach selbst.
   Ob es geklappt hat, zeigt ohne root `curl -vI https://zeiten.example.de/api/health 2>&1 | grep -i issuer`
   (erwartet: „Let's Encrypt“). Fehlermeldungen von Caddy stehen im Systemlog, das nur root lesen kann:
   `ssh root@<server-ip> journalctl -u caddy -n 30`.
4. **Testen**, am besten aus dem Mobilfunknetz:
   ```bash
   curl -I https://zeiten.example.de/api/health
   ```
5. **Unterwegs nutzen:** Die PWA unter `https://zeiten.example.de` erneut zum Home-Bildschirm hinzufügen
   (sie gilt als neue App, man meldet sich dort noch einmal an). In den Kurzbefehlen die URL
   `http://<server-ip>:8080` durch `https://zeiten.example.de` ersetzen. Das klappt dann im Heimnetz und unterwegs.

Zurück zum internen Zertifikat: `set-domain.sh ""`.

## 7. Betrieb und Wartung (alles als `claude`)

```bash
ssh -i ~/.ssh/id_ed25519_zeitapp claude@<server-ip>
```

| Aufgabe | Befehl |
|---|---|
| Status | `systemctl --user status zeitapp` |
| Neustart | `systemctl --user restart zeitapp` |
| Logs | `journalctl --user -u zeitapp -n 50` |
| Health-Check | `curl http://127.0.0.1:8080/api/health` · `curl -k https://127.0.0.1/api/health` |
| Proxy-Status | `systemctl is-active caddy` (Logs nur als root: `journalctl -u caddy -n 30`) |
| Proxy-Konfiguration neu erzeugen | `/srv/zeitapp/current/deploy/caddy.sh` |
| Backup sofort | `/srv/zeitapp/current/deploy/backup.sh` |
| Backups ansehen | `ls -l /srv/zeitapp/backups/` |
| Cronjob ansehen | `crontab -l` |
| Export sofort | `/srv/zeitapp/current/deploy/export.sh` |
| Datenbank ansehen | `sqlite3 /srv/zeitapp/data/zeitapp.db 'SELECT * FROM customers'` |

**Netzwerkordner (Samba):** Einmalig als root einrichten, danach das Passwort für den Login `zeitapp` selbst setzen:
```bash
ssh -i ~/.ssh/id_ed25519_zeitapp root@<server-ip> 'sh -s' < server/deploy/samba-setup.sh
ssh -t -i ~/.ssh/id_ed25519_zeitapp root@<server-ip> smbpasswd -a zeitapp
```
Freigabe `\\<server-ip>\zeitapp` (Windows) bzw. `smb://<server-ip>/zeitapp` (Mac/Linux), Benutzer `zeitapp`.
Sie zeigt `/srv/zeitapp`, **nur lesend** und **nur aus dem Heimnetz**. `config.env`, `cloudflare.token` und die laufende
Datenbank (`data/`) sind ausgeblendet. Die Datensätze liegen in `export/` und werden alle 10 Minuten neu geschrieben
(`deploy/export.sh`): `zeiten.csv`, `kunden.csv` und `benutzer.csv` lassen sich direkt in Excel öffnen, `zeitapp.db` ist eine
Kopie der ganzen Datenbank für „DB Browser for SQLite“. Änderungen daran gehen beim nächsten Export verloren.

**Backup:** Der Cronjob von `claude` läuft täglich um 03:17 (Container-Uhr, UTC, also 04:17 bzw. 05:17 Ortszeit).
Er sichert per SQLite-Backup-API eine konsistente Kopie, auch während der Dienst läuft, und packt sie mit gzip nach
`/srv/zeitapp/backups/`. Sicherungen, die älter als 30 Tage sind, werden gelöscht (`ZEITAPP_BACKUP_DAYS`).
Zusätzlich sollte man die Proxmox-Sicherung des Containers aktiviert lassen oder `backups/` gelegentlich vom Container
herunterkopieren:

```bash
scp -i ~/.ssh/id_ed25519_zeitapp 'claude@<server-ip>:/srv/zeitapp/backups/*.gz' ~/Sicherungen/zeitapp/
```

**Backup zurückspielen:**
```bash
systemctl --user stop zeitapp
gunzip -c /srv/zeitapp/backups/zeitapp-JJJJ-MM-TT_HHMMSS.db.gz > /srv/zeitapp/data/zeitapp.db
rm -f /srv/zeitapp/data/zeitapp.db-wal /srv/zeitapp/data/zeitapp.db-shm
systemctl --user start zeitapp
```

**Nach einem Neustart des Containers** starten die App (Linger + `WantedBy=default.target`) und Caddy
(Systemdienst, startet bei einem Fehler nach 5 s erneut) von selbst. Kontrolle: `systemctl --user is-active zeitapp` und
`systemctl is-active caddy`. Läuft Caddy nicht, muss root ihn starten: `ssh root@<server-ip> systemctl start caddy`.

## 7a. Server-Einstellungen in der Web-App (nur Admins)

Unter **⚙︎ → Mein Konto → Server-Einstellungen ›** lassen sich ohne Konsole einstellen:

- **Domain:** wie `set-domain.sh` – speichert `ZEITAPP_DOMAIN` und lädt Caddy neu. Der Heimnetz-Port
  `:8080` bleibt dabei immer erreichbar, auch wenn mit der Domain etwas nicht stimmt.
- **DynDNS bei Cloudflare:** DNS-Name, API-Token (wird in `cloudflare.token` gespeichert und nie wieder
  angezeigt) und Proxy ja/nein. **Prüfen** zeigt, was `dyndns.py` setzen würde, ohne etwas zu ändern.
- **Backup:** Stand der Sicherungen und **Jetzt sichern**.
- **Backup auf Netzlaufwerk:** Freigabe (`//nas/backup`), Unterordner, Benutzer, Passwort.
  **Speichern & Verbindung testen** legt den Ordner an und schreibt eine Testdatei. Danach kopiert die
  nächtliche Sicherung die Datei zusätzlich dorthin und löscht dort Sicherungen, die älter sind als
  eingestellt. Ohne Einhängen (`smbclient`), funktioniert also im unprivilegierten Container. Die
  Anmeldedaten liegen in `/srv/zeitapp/smb.credentials` (Rechte 600). `smbclient` installiert
  `root-setup.sh`; auf einem älteren Container einmalig als root: `apt install smbclient`.
- **Wöchentliches System-Image (nur Raspberry Pi):** jeden Montag um 02:00 (Ortszeit des Pi) ein Abbild der
  ganzen SD-Karte auf das Netzlaufwerk von oben, Ordner `system-images/`, als `zeitapp-system-<datum>.img.gz`.
  Die neuesten N bleiben (Standard 4). **Jetzt erstellen** startet sofort einen Durchgang.

  Weil dafür root nötig ist, einmalig auf dem Pi einrichten:

  ```bash
  sudo sh /srv/zeitapp/current/deploy/pi-image-setup.sh
  ```

  Das installiert `cifs-utils`/`rsync`, kopiert `deploy/system-image.sh` nach `/usr/local/sbin/zeitapp-system-image`
  (gehört root, wird nicht aus `current/` ausgeführt) und richtet `zeitapp-image.timer` (Montag 02:00) und
  `zeitapp-image.path` (Auslöser für „Jetzt erstellen“) ein. Nach einer Änderung an `system-image.sh` das Setup
  erneut ausführen. Ein/aus und Anzahl stehen in `config.env` (`ZEITAPP_IMAGE_WEEKLY`, `ZEITAPP_IMAGE_KEEP`).

  Ablauf: Image-Datei nur so groß wie belegt + Reserve, Partitionstabelle der Karte übernommen (gleiche
  PARTUUIDs), Boot-Partition 1:1, Root-Partition frisch formatiert und per `rsync` befüllt. Nur dafür wird der
  Zeitapp-Dienst kurz angehalten (wenige Minuten), damit die Datenbank stimmig ist. Danach wird mit gzip gepackt.
  Dauer auf einem Pi 3B etwa 20–40 Minuten. Status: `/var/lib/zeitapp-image/status.json`, Log:
  `journalctl -u zeitapp-image`.

  **Zurückspielen:** `.img.gz` mit dem Raspberry Pi Imager („Eigenes Image verwenden“) auf eine Karte schreiben,
  Pi davon starten, dann `sudo raspi-config nonint do_expand_rootfs && sudo reboot`, damit die Root-Partition
  wieder die ganze Karte nutzt. Das Image ersetzt nicht die tägliche Datenbank-Sicherung: es bringt das System
  zurück, die tägliche Sicherung den Datenstand vom Vortag.

## 8. Entwicklung lokal

```bash
cd server
python3 -m unittest discover -s tests -v
ZEITAPP_ADMIN_PASSWORD=lokal-admin-123 ZEITAPP_DB=/tmp/zeitapp.db python3 -m app   # http://localhost:8081, Anmeldung admin / lokal-admin-123
```
