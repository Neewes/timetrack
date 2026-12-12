"""Konfiguration aus Umgebungsvariablen (auf dem Server aus /srv/zeitapp/config.env)."""
import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8081
    db_path: Path = BASE / "data" / "zeitapp.db"
    web_dir: Path = BASE / "web"
    tokens: list = field(default_factory=list)   # veraltet: gemeinsame Tokens, gelten als erster Admin
    admin_user: str = "admin"                    # nur beim allerersten Start: Name des ersten Admins
    admin_password: str = ""                     # … und sein Startpasswort (leer = zufällig, steht im Log)
    tz: ZoneInfo = ZoneInfo("Europe/Berlin")
    home: Path = Path("/srv/zeitapp")             # config.env, Geheimnisse, backups/ (Server-Einstellungen)

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        tokens = [t.strip() for t in env.get("ZEITAPP_TOKENS", env.get("ZEITAPP_TOKEN", "")).split(",")]
        tokens = [t for t in tokens if t]
        if any(len(t) < 16 for t in tokens):
            raise SystemExit("Jeder Token muss mindestens 16 Zeichen lang sein")
        return cls(
            host=env.get("ZEITAPP_HOST", "127.0.0.1"),
            port=int(env.get("ZEITAPP_PORT", "8081")),
            db_path=Path(env.get("ZEITAPP_DB", str(BASE / "data" / "zeitapp.db"))),
            web_dir=Path(env.get("ZEITAPP_WEB", str(BASE / "web"))),
            tokens=tokens,
            admin_user=env.get("ZEITAPP_ADMIN_USER", "admin").strip() or "admin",
            admin_password=env.get("ZEITAPP_ADMIN_PASSWORD", ""),
            tz=ZoneInfo(env.get("ZEITAPP_TZ", "Europe/Berlin")),
            home=Path(env.get("ZEITAPP_HOME", "/srv/zeitapp")),
        )
