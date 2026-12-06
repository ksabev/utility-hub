"""Runtime paths and env-driven settings."""
import os
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
DB_PATH = DATA_DIR / "utility-hub.db"
SECRET_KEY_PATH = DATA_DIR / "secret.key"

# Optional HTTP basic auth for the whole app (UI + API)
AUTH_USER = os.environ.get("AUTH_USER", "")
AUTH_PASSWORD = os.environ.get("AUTH_PASSWORD", "")

TZ = os.environ.get("TZ", "Europe/Sofia")

# Running as a Home Assistant app (set by the app's start script): trust the
# ingress prefix from the Supervisor's proxy and announce ourselves for discovery.
INGRESS = os.environ.get("UH_INGRESS") == "1"
INGRESS_PROXY = "172.30.32.2"


def provider_dir(source_id):
    """Per-source cache dir (e.g. downloaded invoice PDFs)."""
    p = DATA_DIR / "sources" / str(source_id)
    p.mkdir(parents=True, exist_ok=True)
    return p
