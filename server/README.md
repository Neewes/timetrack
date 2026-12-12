# Zeitapp-Server

Kunden und Arbeitszeiten selbst gehostet: REST-API + PWA fürs iPhone, Kurzbefehle für die Apple Watch.
Python 3 (nur Standardbibliothek) + SQLite hinter Caddy auf dem eigenen Server:
im Heimnetz `http://<server-ip>:8080`, öffentlich nur HTTPS (Domain über `deploy/set-domain.sh`).

- [docs/EINRICHTUNG.md](docs/EINRICHTUNG.md): Server einrichten, Deploy, Benutzer und Admin, PWA, Kurzbefehle
- [docs/ARCHITEKTUR.md](docs/ARCHITEKTUR.md): Aufbau, Datenmodell, API

```bash
python3 -m unittest discover -s tests -v   # Tests
deploy/deploy.sh                            # testen + ausliefern
```
