"""Schmale Anbindung an die Home-Assistant-REST-API über den Supervisor (nur Standardbibliothek)."""
import json
import logging
import os
import urllib.parse
import urllib.request
from datetime import datetime

log = logging.getLogger("ha")

BASE = os.environ.get("HA_BASE", "http://supervisor/core/api")
TOKEN = os.environ.get("SUPERVISOR_TOKEN", "")


def _req(method, path, body=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path,
        data=data,
        method=method,
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        txt = resp.read().decode()
        return json.loads(txt) if txt else None


def state(entity_id):
    if not entity_id:
        return None
    try:
        return _req("GET", "/states/" + entity_id)
    except Exception as e:  # noqa: BLE001
        log.debug("state %s: %s", entity_id, e)
        return None


def num(entity_id, attr=None):
    """Zahlenwert eines Sensors oder Attributs, sonst None."""
    st = state(entity_id)
    if not st:
        return None
    val = st.get("attributes", {}).get(attr) if attr else st.get("state")
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def history(entity_ids, start, end, attributes=False):
    """Liefert {entity_id: [(datetime, state, attributes), ...]}."""
    if not entity_ids:
        return {}
    q = {
        "filter_entity_id": ",".join(entity_ids),
        "end_time": end.isoformat(),
    }
    path = "/history/period/" + urllib.parse.quote(start.isoformat()) + "?" + urllib.parse.urlencode(q)
    if not attributes:
        path += "&minimal_response&no_attributes"
    try:
        data = _req("GET", path, timeout=120) or []
    except Exception as e:  # noqa: BLE001
        log.warning("Verlauf nicht lesbar: %s", e)
        return {}
    out = {}
    for series in data:
        if not series:
            continue
        eid = series[0].get("entity_id")
        rows = []
        for item in series:
            ts = item.get("last_changed") or item.get("last_updated")
            try:
                t = datetime.fromisoformat(ts)
            except (TypeError, ValueError):
                continue
            rows.append((t, item.get("state"), item.get("attributes") or {}))
        if eid:
            out[eid] = rows
    return out


def call(domain, service, data):
    try:
        _req("POST", f"/services/{domain}/{service}", data)
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("Dienst %s.%s fehlgeschlagen: %s", domain, service, e)
        return False


def forecast_hourly(entity_id):
    """Stündliche Vorhersage [(datetime, temperatur)], leer wenn nicht verfügbar."""
    if not entity_id:
        return []
    try:
        res = _req(
            "POST",
            "/services/weather/get_forecasts?return_response",
            {"entity_id": entity_id, "type": "hourly"},
        )
    except Exception as e:  # noqa: BLE001
        log.debug("Vorhersage: %s", e)
        return []
    resp = (res or {}).get("service_response", res or {})
    fc = (resp.get(entity_id) or {}).get("forecast") or []
    out = []
    for f in fc:
        try:
            out.append((datetime.fromisoformat(f["datetime"]), float(f["temperature"])))
        except (KeyError, TypeError, ValueError):
            continue
    return out
