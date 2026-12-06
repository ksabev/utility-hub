"""Running as a Home Assistant app: announce ourselves to Home Assistant
(Supervisor discovery), so the Utility Hub integration shows up as
"Discovered" with the address and an API token already filled in."""
import logging
import os
import secrets

import requests

from . import db
from .config import INGRESS

log = logging.getLogger("utility_hub.addon")
SUPERVISOR = "http://supervisor"


def announce():
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not (INGRESS and token):
        return False
    headers = {"Authorization": f"Bearer {token}"}
    info = requests.get(f"{SUPERVISOR}/addons/self/info", headers=headers, timeout=10)
    info.raise_for_status()
    host = info.json()["data"]["hostname"]

    api = db.get_setting("api")
    if not api.get("token"):     # the integration needs one; the API stays internal to HA
        api["token"] = "uh_" + secrets.token_urlsafe(32)
        db.set_setting("api", api)

    r = requests.post(f"{SUPERVISOR}/discovery", headers=headers, timeout=10, json={
        "service": "utility_hub",
        "config": {"host": host, "port": int(os.environ.get("PORT", 8080)), "token": api["token"]},
    })
    r.raise_for_status()
    log.info(f"Announced to Home Assistant as {host}")
    return True
