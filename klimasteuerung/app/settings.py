"""Einstellungen aus der Oberfläche: liegen in /data/settings.json und überschreiben die App-Konfiguration."""
import copy

# Feld: (Typ, min, max)
GLOBAL = {
    "night_start": ("time",), "night_end": ("time",),
    "spielraum": ("float", 0.5, 3.0),
    "allow_heating": ("bool",), "ac_before_battery": ("bool",),
    "battery_min_soc": ("int", 0, 100),
    "heat_below_outdoor": ("float", 0, 25), "cool_above_outdoor": ("float", 5, 30),
    "start_margin_w": ("int", 0, 3000), "stop_import_w": ("int", 0, 3000),
    "min_run_minutes": ("int", 5, 240), "min_off_minutes": ("int", 5, 240),
    "max_actions_per_day": ("int", 10, 180),
    "grid_sensor": ("entity",), "grid_export_negative": ("bool",), "pv_sensor": ("entity",),
    "battery_soc_sensor": ("entity",), "battery_charge_sensor": ("entity",),
    "outdoor_sensor": ("entity",), "solar_radiation_sensor": ("entity",), "weather_entity": ("entity",),
}
ROOM = {
    "wunsch": ("float", 16, 28), "day_min": ("float", 14, 28), "day_max": ("float", 16, 30),
    "priority": ("int", 1, 9), "power_w": ("int", 100, 3000),
    "climate": ("entity",), "temp_sensor": ("entity",),
}


def _clean(spec, v):
    kind = spec[0]
    if kind == "bool":
        return bool(v)
    if kind in ("int", "float"):
        v = float(v)
        v = max(spec[1], min(spec[2], v))
        return int(round(v)) if kind == "int" else round(v * 2) / 2
    if kind == "time":
        h, m = str(v).split(":")[:2]
        h, m = int(h), int(m)
        if not (0 <= h < 24 and 0 <= m < 60):
            raise ValueError
        return f"{h:02d}:{m:02d}"
    if kind == "entity":
        v = str(v or "").strip()
        if v and "." not in v:
            raise ValueError
        return v
    raise ValueError


def effective(base, st):
    """Konfiguration + Einstellungen → wirksame Optionen."""
    o = copy.deepcopy(base)
    g = st.get("global", {})
    for k in GLOBAL:
        if k in g and k != "spielraum":
            o[k] = g[k]
    o["allow_heating"] = o.get("allow_heating", False)
    spiel = g.get("spielraum")
    for r in o["rooms"]:
        rs = st.get("rooms", {}).get(r["name"], {})
        for k in ROOM:
            if k in rs and k != "wunsch":
                r[k] = rs[k]
        w = rs.get("wunsch", (r["night_min"] + r["night_max"]) / 2)
        sp = spiel if spiel is not None else (r["night_max"] - r["night_min"]) / 2
        r["night_min"], r["night_max"] = w - sp, w + sp
        r["wunsch"], r["spielraum"] = w, sp
    return o


def view(o):
    """Werte für die Einstellungsseite."""
    g = {k: o.get(k) for k in GLOBAL if k != "spielraum"}
    g["spielraum"] = o["rooms"][0]["spielraum"] if o["rooms"] else 1.0
    rooms = [{"name": r["name"], **{k: r.get(k) for k in ROOM}} for r in o["rooms"]]
    return {"global": g, "rooms": rooms}


def merge(st, data):
    """Änderungen aus der Oberfläche prüfen und übernehmen. Liefert neue Einstellungen."""
    st = copy.deepcopy(st)
    for k, v in (data.get("global") or {}).items():
        if k in GLOBAL:
            st.setdefault("global", {})[k] = _clean(GLOBAL[k], v)
    for name, vals in (data.get("rooms") or {}).items():
        for k, v in (vals or {}).items():
            if k in ROOM:
                st.setdefault("rooms", {}).setdefault(name, {})[k] = _clean(ROOM[k], v)
    return st
