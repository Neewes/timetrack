"""Start: python3 -m app   (Konfiguration über Umgebungsvariablen, siehe config.py)."""
from .config import Config
from .server import serve

serve(Config.from_env())
