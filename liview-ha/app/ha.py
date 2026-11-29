"""Zugriff auf Home Assistant ueber den Supervisor.

Am PC (Vorschau) geht es auch direkt: LIVIEW_HA_URL (z.B. http://<HA-IP>:8123)
und LIVIEW_HA_TOKEN (langlebiges Zugriffstoken aus dem HA-Profil).
"""

import os

import httpx

CORE_API = "http://supervisor/core/api"


def _base() -> str:
    if "SUPERVISOR_TOKEN" in os.environ:
        return CORE_API
    return os.environ["LIVIEW_HA_URL"].rstrip("/") + "/api"


def _headers() -> dict:
    token = os.environ.get("SUPERVISOR_TOKEN") or os.environ["LIVIEW_HA_TOKEN"]
    return {"Authorization": f"Bearer {token}"}


def core_config() -> dict:
    """Allgemeine Konfiguration von HA: Zeitzone, Koordinaten, Einheiten."""
    response = httpx.get(f"{_base()}/config", headers=_headers(), timeout=10)
    response.raise_for_status()
    return response.json()


def set_state(entity_id: str, state_value, attributes: dict) -> None:
    """Eigenen Sensor in HA setzen; er lebt bis zum naechsten Neustart von HA oder bis zur naechsten Meldung."""
    response = httpx.post(f"{_base()}/states/{entity_id}", headers=_headers(), timeout=10,
                          json={"state": state_value, "attributes": attributes})
    response.raise_for_status()

