"""Klimasteuerung: Klimaanlagen nach PV-Überschuss mit lernendem Raummodell."""
import json
import logging
import os
import queue
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import ha
import settings as cfg
from model import SLOT, RoomModel
import web

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("klima")

DATA = os.environ.get("DATA_DIR", "/data")
TZ = ZoneInfo(os.environ.get("TZ") or "Europe/Berlin")
KEEP_DAYS = 21
CONTROL_EVERY = 300
LIVE_EVERY = 15
SETTLE = 300  # nach einem Schaltvorgang so lange keine weitere Entscheidung über den Überschuss


def load_json(name, default):
    try:
        with open(os.path.join(DATA, name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(name, obj):
    path = os.path.join(DATA, name)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def hm(s):
    h, m = s.split(":")
    return int(h), int(m)


def mode_of(state):
    if state == "off":
        return "off"
    if state in ("cool", "heat"):
        return state
    return None


class Controller:
    def __init__(self, opts):
        self.base = opts
        self.settings = load_json("settings.json", {})
        opts = cfg.effective(opts, self.settings)
        self.o = opts
        self.lock = threading.RLock()
        self.rooms = sorted(opts["rooms"], key=lambda r: r.get("priority", 9))
        st = load_json("state.json", {})
        self.auto = st.get("auto", False)
        self.owned = st.get("owned", {})  # name -> {"mode","sp","since","cmd_at"}
        self.last_off = st.get("last_off", {})
        self.ruhe = st.get("ruhe", {})  # name -> epoch bis
        self.power = st.get("power", {})
        self.evals = st.get("evals", {})
        self.pending = st.get("pending", {})
        self.season = st.get("season")
        self.budget = st.get("budget", {"day": "", "n": 0})
        self.log = st.get("log", [])
        m = load_json("models.json", {})
        self.models = {r["name"]: RoomModel(m.get(r["name"])) for r in self.rooms}
        smp = load_json("samples.json", {})
        self.env = {int(k): v for k, v in smp.get("env", {}).items()}
        self.rs = {r["name"]: {int(k): v for k, v in smp.get("rooms", {}).get(r["name"], {}).items()}
                   for r in self.rooms}
        self.import_since = None
        self.settle_until = 0
        self.power_check = []
        saved = st.get("status")
        self.status = dict(saved, stale=True) if saved and saved.get("ready") else {"ready": False, "msg": "Starte …"}
        self.forecast = []
        self.forecast_at = 0
        self.cmds = queue.Queue()
        self.force_ctrl = False
        self.auto_ui = None
        self.ruhe_ui = {}

    # ---------- Persistenz ----------
    def save(self):
        with self.lock:
            save_json("state.json", {
                "auto": self.auto, "owned": self.owned, "last_off": self.last_off, "ruhe": self.ruhe,
                "power": self.power, "evals": self.evals, "pending": self.pending,
                "season": self.season, "budget": self.budget, "log": self.log[-60:],
                "status": self.status if self.status.get("ready") else None,
            })
            save_json("models.json", {n: m.to_dict() for n, m in self.models.items()})
            save_json("samples.json", {
                "env": {str(k): v for k, v in self.env.items()},
                "rooms": {n: {str(k): v for k, v in d.items()} for n, d in self.rs.items()},
            })

    def note(self, text):
        t = datetime.now(TZ).strftime("%d.%m. %H:%M")
        self.log.append(f"{t}  {text}")
        self.log = self.log[-60:]
        log.info(text)

    # ---------- Messwerte ----------
    def room_temp(self, room, cl):
        t = ha.num(room.get("temp_sensor")) if room.get("temp_sensor") else None
        if t is None and cl:
            try:
                t = float(cl["attributes"].get("current_temperature"))
            except (TypeError, ValueError):
                t = None
        return t

    def record(self, now_ts):
        slot = int(now_ts // SLOT * SLOT)
        if slot in self.env:
            return
        tout = ha.num(self.o["outdoor_sensor"])
        g = ha.num(self.o.get("solar_radiation_sensor")) or 0.0
        self.env[slot] = {"Tout": tout, "G": g}
        for room in self.rooms:
            cl = ha.state(room["climate"])
            attrs = (cl or {}).get("attributes", {})
            self.rs[room["name"]][slot] = {
                "T": self.room_temp(room, cl),
                "mode": mode_of((cl or {}).get("state")),
                "sp": _f(attrs.get("temperature")),
                "Tin": _f(attrs.get("current_temperature")),
            }
        cut = slot - KEEP_DAYS * 86400
        self.env = {k: v for k, v in self.env.items() if k >= cut}
        for n in self.rs:
            self.rs[n] = {k: v for k, v in self.rs[n].items() if k >= cut}

    def bootstrap(self, days=10):
        """Verlauf aus Home Assistant einlesen, damit das Modell sofort lernt."""
        end = datetime.now(TZ)
        start = end - timedelta(days=days)
        if self.env:  # nur die Lücke seit dem letzten gespeicherten Messpunkt nachladen
            start = max(start, datetime.fromtimestamp(max(self.env) - SLOT, TZ))
        sensors = [self.o["outdoor_sensor"]]
        if self.o.get("solar_radiation_sensor"):
            sensors.append(self.o["solar_radiation_sensor"])
        sensors += [r["temp_sensor"] for r in self.rooms if r.get("temp_sensor")]
        t_start = time.time()
        # tageweise abfragen: große JSON-Antworten blockieren sonst die Oberfläche
        hs, hc = {}, {}
        a = start
        while a < end:
            b = min(end, a + timedelta(days=1))
            for dst, ids, attrs in ((hs, sensors, False), (hc, [r["climate"] for r in self.rooms], True)):
                for eid, rows in ha.history(ids, a, b, attributes=attrs).items():
                    dst.setdefault(eid, []).extend(rows)
            a = b
            time.sleep(0.2)
        log.info("Verlauf geladen in %.1f s", time.time() - t_start)
        slots = range(int(start.timestamp() // SLOT * SLOT) + SLOT, int(end.timestamp()), SLOT)

        def stepper(rows):
            rows = sorted(rows, key=lambda x: x[0])
            i, cur = 0, None
            for s in slots:
                while i < len(rows) and rows[i][0].timestamp() <= s:
                    cur = rows[i]
                    i += 1
                yield s, cur

        def numv(row):
            return _f(row[1]) if row else None

        n_env = 0
        tout = dict(stepper(hs.get(self.o["outdoor_sensor"], [])))
        grad = dict(stepper(hs.get(self.o.get("solar_radiation_sensor"), []))) if self.o.get("solar_radiation_sensor") else {}
        for s in slots:
            if s in self.env:
                continue
            tv = numv(tout.get(s))
            if tv is None:
                continue
            self.env[s] = {"Tout": tv, "G": numv(grad.get(s)) or 0.0}
            n_env += 1
        for room in self.rooms:
            d = self.rs[room["name"]]
            ts = dict(stepper(hs.get(room.get("temp_sensor"), []))) if room.get("temp_sensor") else {}
            cs = dict(stepper(hc.get(room["climate"], [])))
            for s in slots:
                if s in d:
                    continue
                c = cs.get(s)
                attrs = c[2] if c else {}
                T = numv(ts.get(s)) if room.get("temp_sensor") else _f(attrs.get("current_temperature"))
                if T is None:
                    continue
                d[s] = {"T": T, "mode": mode_of(c[1]) if c else None,
                        "sp": _f(attrs.get("temperature")), "Tin": _f(attrs.get("current_temperature"))}
        if n_env:
            self.note(f"Verlauf eingelesen: {n_env} Messpunkte à 15 min")

    def refit(self):
        now = time.time()
        for room in self.rooms:
            self.models[room["name"]].fit(self.rs[room["name"]], self.env, now)

    # ---------- Prognose-Hilfen ----------
    def night_bounds(self, now):
        sh, sm = hm(self.o["night_start"])
        eh, em = hm(self.o["night_end"])
        start = now.replace(hour=sh, minute=sm, second=0, microsecond=0)
        end = now.replace(hour=eh, minute=em, second=0, microsecond=0)
        if (now.hour, now.minute) >= (sh, sm):
            night = True
        elif (now.hour, now.minute) < (eh, em):
            night = True
        else:
            night = False
        nxt = start if now < start else start + timedelta(days=1)
        return night, nxt

    def tout_fn(self, now_ts, tout_now):
        if time.time() - self.forecast_at > 3600:
            self.forecast = [(t.timestamp(), v) for t, v in ha.forecast_hourly(self.o.get("weather_entity"))]
            self.forecast_at = time.time()
        pts = [(now_ts, tout_now)] + [p for p in self.forecast if p[0] > now_ts + 600]

        def f(t):
            if t <= pts[0][0]:
                return pts[0][1]
            return _interp(pts, t)
        return f

    def g_fn(self, now_ts, g_now):
        """Strahlungsprofil der letzten Tage, auf den aktuellen Wert skaliert."""
        prof = {}
        for s, e in self.env.items():
            if now_ts - s < 3 * 86400:
                tod = int((s + _utcoff(s)) % 86400 // SLOT)
                prof.setdefault(tod, []).append(e.get("G") or 0.0)
        prof = {k: sum(v) / len(v) for k, v in prof.items()}

        def tod_of(t):
            return int((t + _utcoff(t)) % 86400 // SLOT)
        base = prof.get(tod_of(now_ts), 0.0)
        scale = min(1.5, max(0.0, g_now / base)) if base > 20 else (1.0 if g_now > 20 else 0.0)

        def f(t):
            return prof.get(tod_of(t), 0.0) * scale
        return f

    # ---------- Regelung ----------
    def budget_ok(self):
        today = datetime.now(TZ).strftime("%Y-%m-%d")
        if self.budget.get("day") != today:
            self.budget = {"day": today, "n": 0}
        return self.budget["n"] < self.o["max_actions_per_day"]

    def act(self, domain, service, data):
        self.budget["n"] += 1
        return ha.call(domain, service, data)

    def control(self):
        now = datetime.now(TZ)
        now_ts = now.timestamp()
        o = self.o
        night, night_start = self.night_bounds(now)
        tout_now = ha.num(o["outdoor_sensor"])
        g_now = ha.num(o.get("solar_radiation_sensor")) or 0.0
        grid = ha.num(o["grid_sensor"])
        pv = ha.num(o.get("pv_sensor"))
        soc = ha.num(o.get("battery_soc_sensor"))
        batt_in = ha.num(o.get("battery_charge_sensor")) or 0.0
        export = None
        if grid is not None:
            export = -grid if o["grid_export_negative"] else grid
            if o["ac_before_battery"] and (soc is None or soc >= o["battery_min_soc"]):
                export += max(0.0, batt_in)

        # Jahreszeit aus dem 24-h-Mittel draußen
        last = [e["Tout"] for s, e in self.env.items() if now_ts - s < 86400 and e.get("Tout") is not None]
        mean24 = sum(last) / len(last) if last else tout_now
        if mean24 is not None:
            if mean24 < o["heat_below_outdoor"]:
                self.season = "heat"
            elif mean24 > o["cool_above_outdoor"]:
                self.season = "cool"
        if self.season is None:
            self.season = "cool" if now.month in (5, 6, 7, 8, 9) else "heat"
        season = self.season

        # gelernte Leistung nach Einschalten prüfen
        for pc in list(self.power_check):
            if now_ts >= pc["at"] and export is not None:
                delta = pc["export"] - export
                if 200 < delta < 2500:
                    old = self.power.get(pc["room"], pc["default"])
                    self.power[pc["room"]] = round(0.7 * old + 0.3 * delta)
                self.power_check.remove(pc)

        # Netzbezug verfolgen
        if export is not None and export < -o["stop_import_w"]:
            self.import_since = self.import_since or now_ts
        else:
            self.import_since = None

        tf = self.tout_fn(now_ts, tout_now if tout_now is not None else 15.0)
        gf = self.g_fn(now_ts, g_now)
        t_night = night_start.timestamp()
        rooms_out = []
        started = False

        for room in self.rooms:
            name = room["name"]
            m = self.models[name]
            cl = ha.state(room["climate"]) or {}
            st = cl.get("state")
            attrs = cl.get("attributes", {})
            T = self.room_temp(room, cl)
            sp_now = _f(attrs.get("temperature"))
            own = self.owned.get(name)
            ruhe = self.ruhe.get(name, 0) > now_ts
            power_w = self.power.get(name, room["power_w"])
            info = {"name": name, "T": T, "Tin": _f(attrs.get("current_temperature")), "state": st,
                    "sp": sp_now, "owned": bool(own), "ruhe_until": self.ruhe.get(name) if ruhe else None,
                    "power_w": power_w, "night_min": room["night_min"], "night_max": room["night_max"],
                    "tau_h": m.tau_h, "eff": m.eff, "n_off": m.n_off,
                    "n_eff": m.n_eff, "rmse": m.rmse, "offset": m.offset}
            ev = [e for e in self.evals.get(name, []) if e.get("valid")][-7:]
            info["mae"] = sum(abs(e["pred"] - e["actual"]) for e in ev) / len(ev) if ev else None
            info["evals"] = self.evals.get(name, [])[-7:]

            # Fremdeingriff erkennen
            if own and now_ts - own.get("cmd_at", 0) > 180:
                if st == "off" or st != own["mode"] or (sp_now is not None and abs(sp_now - own["sp"]) > 0.25):
                    self.note(f"{name}: von Hand geändert – Automatik gibt den Raum frei")
                    self.owned.pop(name, None)
                    own = None
                    info["owned"] = False

            # Prognose-Kontrolle: Snapshot 4 h vor Nachtbeginn, Abgleich bei Nachtbeginn
            self.track_eval(name, m, T, st, now, night, night_start, tf, gf)

            if T is None:
                info["decision"] = "Keine Raumtemperatur"
                rooms_out.append(info)
                continue

            pred = m.simulate(T, now_ts, t_night, tf, gf)
            aim = room["night_min"] + 0.3 if season == "cool" else room["night_max"] - 0.3
            req = m.required_start(now_ts, t_night, aim, tf, gf)
            if season == "cool":
                target = max(room["day_min"], min(room["day_max"], req))
                need = T > target + 0.3
            else:
                target = min(room["day_max"], max(room["day_min"], req))
                need = T < target - 0.3
            cmd_sp = _round_half(max(16.0, min(30.0, target - m.offset[season])))
            info.update({"pred": pred, "aim": aim, "req": req, "target": target, "need": need,
                         "cmd_sp": cmd_sp, "season": season})

            if night:
                if own:
                    if self.auto and self.budget_ok():
                        self.act("climate", "set_hvac_mode", {"entity_id": room["climate"], "hvac_mode": "off"})
                    self.owned.pop(name, None)
                    self.last_off[name] = now_ts
                    self.note(f"{name}: Nacht beginnt – ausgeschaltet")
                info["decision"] = "Nacht – keine Steuerung"
            elif ruhe:
                info["decision"] = "Ruhe – keine Änderung"
            elif st not in (None, "off") and not own:
                info["decision"] = "Von Hand an – bleibt unangetastet"
            elif own:
                ran = now_ts - own["since"]
                if (self.import_since and now_ts - self.import_since >= 600 and ran >= o["min_run_minutes"] * 60
                        and now_ts >= self.settle_until and self.lowest_owned() == name):
                    if self.auto and self.budget_ok():
                        self.act("climate", "set_hvac_mode", {"entity_id": room["climate"], "hvac_mode": "off"})
                    self.owned.pop(name, None)
                    self.last_off[name] = now_ts
                    self.import_since = now_ts
                    self.settle_until = now_ts + SETTLE
                    self.note(f"{name}: kein Überschuss mehr – ausgeschaltet")
                    info["decision"] = "Ausgeschaltet (Netzbezug)"
                elif abs(cmd_sp - own["sp"]) >= 0.5 and now_ts - own.get("cmd_at", 0) >= 1800 and self.budget_ok():
                    self.act("climate", "set_temperature", {"entity_id": room["climate"], "temperature": cmd_sp})
                    own["sp"], own["cmd_at"] = cmd_sp, now_ts
                    self.note(f"{name}: Sollwert auf {cmd_sp:.1f} °C")
                    info["decision"] = f"Läuft, Sollwert {cmd_sp:.1f} °C"
                else:
                    info["decision"] = f"Läuft mit Überschuss ({'kühlt' if own['mode'] == 'cool' else 'heizt'})"
            elif season == "heat" and not o.get("allow_heating", False):
                info["decision"] = ("Heizsaison – automatisches Heizen ist aus"
                                    + (" (würde heizen)" if need else ""))
            elif not need:
                info["decision"] = "Ziel für die Nacht erreichbar – nichts nötig"
            else:
                free_ok = now_ts - self.last_off.get(name, 0) >= o["min_off_minutes"] * 60
                enough = export is not None and export >= power_w + o["start_margin_w"]
                verb = "kühlen" if season == "cool" else "heizen"
                if not enough:
                    info["decision"] = f"Würde {verb}, zu wenig Überschuss"
                elif not free_ok:
                    info["decision"] = f"Würde {verb}, Pause nach dem Ausschalten"
                elif started or now_ts < self.settle_until:
                    info["decision"] = f"Würde {verb}, wartet auf nächste Runde"
                elif not self.auto:
                    info["decision"] = f"Würde jetzt {verb} auf {cmd_sp:.1f} °C (Beobachtung)"
                elif not self.budget_ok():
                    info["decision"] = "Tageslimit für Befehle erreicht"
                else:
                    ok = self.act("climate", "set_temperature",
                                  {"entity_id": room["climate"], "temperature": cmd_sp, "hvac_mode": season})
                    if ok:
                        self.owned[name] = {"mode": season, "sp": cmd_sp, "since": now_ts, "cmd_at": now_ts}
                        self.power_check.append({"room": name, "at": now_ts + 240, "export": export,
                                                 "default": room["power_w"]})
                        self.settle_until = now_ts + SETTLE
                        started = True
                        export -= power_w
                        self.note(f"{name}: {verb} auf {cmd_sp:.1f} °C (Überschuss)")
                        info["decision"] = f"Eingeschaltet: {verb} auf {cmd_sp:.1f} °C"
                    else:
                        info["decision"] = "Befehl fehlgeschlagen"
            info["owned"] = name in self.owned
            rooms_out.append(info)

        self.status = {
            "ready": True, "auto": self.auto, "season": season, "mean24": mean24, "night": night,
            "night_start": night_start.strftime("%H:%M"), "grid": grid, "export": export, "pv": pv,
            "soc": soc, "tout": tout_now, "g": g_now, "budget": self.budget["n"],
            "budget_max": o["max_actions_per_day"], "forecast": bool(self.forecast),
            "rooms": rooms_out, "log": list(reversed(self.log[-30:])),
            "updated": now.strftime("%H:%M"),
        }

    def live(self):
        if not self.status.get("ready"):
            return
        o = self.o
        grid = ha.num(o["grid_sensor"])
        export = None
        if grid is not None:
            export = -grid if o["grid_export_negative"] else grid
            soc = ha.num(o.get("battery_soc_sensor"))
            if o["ac_before_battery"] and (soc is None or soc >= o["battery_min_soc"]):
                export += max(0.0, ha.num(o.get("battery_charge_sensor")) or 0.0)
        rooms = []
        for r, cfg in zip(self.status.get("rooms", []), self.rooms):
            cl = ha.state(cfg["climate"]) or {}
            rooms.append(dict(r, T=self.room_temp(cfg, cl), state=cl.get("state", r.get("state")),
                              sp=_f(cl.get("attributes", {}).get("temperature"))))
        st = dict(self.status, grid=grid, export=export, pv=ha.num(o.get("pv_sensor")),
                  soc=ha.num(o.get("battery_soc_sensor")), tout=ha.num(o["outdoor_sensor"]),
                  rooms=rooms, live=datetime.now(TZ).strftime("%H:%M:%S"), stale=False)
        self.status = st
        self._patch_status()

    def lowest_owned(self):
        names = [r["name"] for r in self.rooms if r["name"] in self.owned]
        return names[-1] if names else None

    def track_eval(self, name, m, T, st, now, night, night_start, tf, gf):
        day = (night_start - timedelta(hours=1)).strftime("%Y-%m-%d")
        snap_at = night_start - timedelta(hours=4)
        p = self.pending.get(name)
        if not night and T is not None and now >= snap_at and (not p or p["day"] != day):
            self.pending[name] = {"day": day, "pred": m.simulate(T, now.timestamp(), night_start.timestamp(), tf, gf),
                                  "valid": st == "off"}
        elif p and not night and st not in (None, "off"):
            p["valid"] = False
        if night and p and T is not None:
            self.evals.setdefault(name, []).append({"day": p["day"], "pred": round(p["pred"], 2),
                                                    "actual": T, "valid": p["valid"]})
            self.evals[name] = self.evals[name][-30:]
            self.pending.pop(name, None)

    # ---------- Bedienung aus der Oberfläche ----------
    def set_auto(self, on):
        self.cmds.put(("auto", bool(on)))
        self.auto_ui = bool(on)
        self._patch_status()

    def set_ruhe(self, name, minutes):
        until = time.time() + minutes * 60 if minutes > 0 else 0
        self.cmds.put(("ruhe", name, until))
        self.ruhe_ui[name] = until
        self._patch_status()

    def get_settings(self):
        return cfg.view(cfg.effective(self.base, self.settings))

    def set_settings(self, data):
        new = cfg.merge(self.settings, data)  # wirft ValueError bei ungültigen Werten
        self.cmds.put(("settings", new))
        return cfg.view(cfg.effective(self.base, new))

    def apply_cmds(self):
        changed = False
        while not self.cmds.empty():
            c = self.cmds.get()
            if c[0] == "auto":
                on = c[1]
                if on != self.auto:
                    self.auto = on
                    if not on and self.owned:
                        self.owned = {}
                        self.note("Laufende Anlagen bleiben, wie sie sind")
                    self.note("Automatik " + ("an" if on else "aus (nur beobachten)"))
            elif c[0] == "settings":
                self.settings = c[1]
                save_json("settings.json", self.settings)
                self.o = cfg.effective(self.base, self.settings)
                self.rooms = sorted(self.o["rooms"], key=lambda r: r.get("priority", 9))
                for r in self.rooms:
                    self.models.setdefault(r["name"], RoomModel())
                    self.rs.setdefault(r["name"], {})
                self.forecast_at = 0
                self.force_ctrl = True
                self.note("Einstellungen gespeichert")
            elif c[0] == "ruhe":
                _, name, until = c
                if until:
                    self.ruhe[name] = until
                    self.note(f"{name}: Schlafpause bis {datetime.fromtimestamp(until, TZ):%H:%M}")
                elif name in self.ruhe:
                    self.ruhe.pop(name, None)
                    self.note(f"{name}: Schlafpause beendet")
            changed = True
        if changed:
            self.auto_ui = None
            self.ruhe_ui = {}
            self._patch_status()
            self.save()

    def _patch_status(self):
        """Bedienung sofort in der Anzeige sichtbar machen, nicht erst nach der nächsten Regelrunde."""
        if not self.status.get("ready"):
            return
        now = time.time()
        auto = self.auto if self.auto_ui is None else self.auto_ui
        st = dict(self.status, auto=auto, log=list(reversed(self.log[-30:])))
        rooms = []
        for r in st.get("rooms", []):
            until = self.ruhe_ui.get(r["name"], self.ruhe.get(r["name"], 0))
            rooms.append(dict(r, ruhe_until=until if until > now else None))
        st["rooms"] = rooms
        self.status = st

    def run(self):
        with self.lock:
            if not self.status.get("ready"):
                self.status = {"ready": False, "msg": "Lese Verlauf aus Home Assistant …"}
            try:
                self.bootstrap()
            except Exception as e:  # noqa: BLE001
                log.exception("Verlauf: %s", e)
            self.refit()
            self.save()
        last_ctrl = last_fit = last_live = 0
        while True:
            try:
                now = time.time()
                with self.lock:
                    self.apply_cmds()
                    if now - last_ctrl >= CONTROL_EVERY or self.force_ctrl:
                        self.force_ctrl = False
                        self.record(now)
                        if now - last_fit > 3600:
                            self.refit()
                            last_fit = now
                        self.control()
                        self.apply_cmds()
                        self._patch_status()
                        last_ctrl = last_live = now
                        self.save()
                    elif now - last_live >= LIVE_EVERY:
                        self.record(now)
                        self.live()
                        last_live = now
            except Exception as e:  # noqa: BLE001
                log.exception("Fehler in der Schleife: %s", e)
            time.sleep(2)

def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _round_half(v):
    return round(v * 2) / 2


def _interp(pts, t):
    for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
        if t0 <= t <= t1:
            return v0 + (v1 - v0) * (t - t0) / (t1 - t0) if t1 > t0 else v1
    return pts[-1][1]


def _utcoff(ts):
    return datetime.fromtimestamp(ts, TZ).utcoffset().total_seconds()


def main():
    opts = load_json("options.json", None)
    if not opts:
        raise SystemExit("Keine Optionen gefunden (/data/options.json)")
    ctl = Controller(opts)
    web.start(ctl, int(os.environ.get("PORT", "8099")))
    ctl.run()


if __name__ == "__main__":
    main()
