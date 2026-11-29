"""Lernendes Raummodell erster Ordnung.

Ohne Klimaanlage gilt pro Raum:
    dT/dt = p0*T_aussen + p1*Strahlung[kW/m²] + p2 + p3*T_raum      (K pro Stunde)
p3 ist negativ; -1/p3 ist die Zeitkonstante (wie träge der Raum ist), p2 fasst
Wärme aus dem restlichen Haus zusammen. Läuft die Anlage, kommt ein gelernter
Effekt in K/h dazu, solange der Raum noch nicht am Sollwert ist.
"""
import math

PRIOR = [0.02, 1.0, 0.6, -0.05]  # entspricht ~20 h Zeitkonstante, Haus ~20 °C
PRIOR_SCALE = [10.0, 0.5, 1.0, 20.0]  # typische Größe der Merkmale
PRIOR_WEIGHT = 20.0  # zählt wie 20 Messpunkte
EFF_PRIOR = {"cool": -1.5, "heat": 1.5}
EFF_PRIOR_WEIGHT = 6.0
HALF_LIFE_DAYS = 14.0
SLOT = 900  # 15 min


def _solve(a, b):
    """Gauß-Elimination für kleine Systeme."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[piv][c]) < 1e-12:
            return None
        m[c], m[piv] = m[piv], m[c]
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                for k in range(c, n + 1):
                    m[r][k] -= f * m[c][k]
    return [m[i][n] / m[i][i] for i in range(n)]


class RoomModel:
    def __init__(self, d=None):
        d = d or {}
        self.p = list(d.get("p", PRIOR))
        self.eff = dict(d.get("eff", EFF_PRIOR))
        self.offset = dict(d.get("offset", {"cool": 0.0, "heat": 0.0}))
        self.n_off = d.get("n_off", 0)
        self.n_eff = dict(d.get("n_eff", {"cool": 0, "heat": 0}))
        self.rmse = d.get("rmse")

    def to_dict(self):
        return {"p": self.p, "eff": self.eff, "offset": self.offset,
                "n_off": self.n_off, "n_eff": self.n_eff, "rmse": self.rmse}

    # ---------- Physik ----------
    def drift(self, T, tout, g):
        p = self.p
        return p[0] * tout + p[1] * (g or 0.0) / 1000.0 + p[2] + p[3] * T

    @property
    def tau_h(self):
        return -1.0 / self.p[3] if self.p[3] < 0 else None

    def simulate(self, T0, t0, t1, tout_fn, g_fn, ac=None, step=600):
        """Temperaturverlauf bis t1. ac=(modus, ziel_raumtemperatur) oder None."""
        T, t = T0, t0
        while t < t1:
            h = min(step, t1 - t) / 3600.0
            d = self.drift(T, tout_fn(t), g_fn(t))
            free = T + d * h
            if ac:
                mode, target = ac
                cand = T + (d + self.eff[mode]) * h
                if mode == "cool":
                    T = max(cand, min(free, target))
                else:
                    T = min(cand, max(free, target))
            else:
                T = free
            t += step
        return T

    def required_start(self, t0, t1, aim, tout_fn, g_fn):
        """Welche Temperatur muss der Raum jetzt haben, damit er ohne Anlage bei t1 auf aim landet?
        Das Modell ist linear in T, deshalb reichen zwei Läufe."""
        a, b = 10.0, 30.0
        fa = self.simulate(a, t0, t1, tout_fn, g_fn)
        fb = self.simulate(b, t0, t1, tout_fn, g_fn)
        if abs(fb - fa) < 1e-9:
            return aim
        return a + (aim - fa) * (b - a) / (fb - fa)

    # ---------- Lernen ----------
    def fit(self, rows, env, now):
        """rows/env: {slot: dict}. Nutzt 30-min-Differenzen."""
        xtx = [[0.0] * 4 for _ in range(4)]
        xty = [0.0] * 4
        samples = []
        eff_rows = {"cool": [], "heat": []}
        off_rows = {"cool": [], "heat": []}
        for s, r in rows.items():
            r1, r2 = rows.get(s + SLOT), rows.get(s + 2 * SLOT)
            e = env.get(s)
            if not (r1 and r2 and e) or r.get("T") is None or r2.get("T") is None:
                continue
            mode = r.get("mode")
            if mode is None or r1.get("mode") != mode or r2.get("mode") != mode:
                continue
            if e.get("Tout") is None:
                continue
            y = (r2["T"] - r["T"]) / 0.5
            if abs(y) > 8:
                continue
            w = 0.5 ** (((now - s) / 86400.0) / HALF_LIFE_DAYS)
            x = [e["Tout"], (e.get("G") or 0.0) / 1000.0, 1.0, r["T"]]
            if mode == "off":
                for i in range(4):
                    xty[i] += w * x[i] * y
                    for j in range(4):
                        xtx[i][j] += w * x[i] * x[j]
                samples.append((x, y, w))
            elif mode in ("cool", "heat"):
                sp, tin = r.get("sp"), r.get("Tin")
                ref = tin if tin is not None else r["T"]
                if sp is not None:
                    pulling = ref > sp + 0.7 if mode == "cool" else ref < sp - 0.7
                    if pulling:
                        eff_rows[mode].append((r["T"], e, y, w))
                    elif abs(ref - sp) <= 0.5:
                        off_rows[mode].append((r["T"] - sp, w))

        lam = [PRIOR_WEIGHT * sc * sc for sc in PRIOR_SCALE]
        a = [[xtx[i][j] + (lam[i] if i == j else 0.0) for j in range(4)] for i in range(4)]
        b = [xty[i] + lam[i] * PRIOR[i] for i in range(4)]
        p = _solve(a, b) or list(PRIOR)
        if p[3] > -0.005:  # instabil -> Trägheit begrenzen
            p[3] = -0.005
        self.p = p
        self.n_off = len(samples)
        if samples:
            sw = sum(w for _, _, w in samples)
            se = sum(w * (y - sum(pi * xi for pi, xi in zip(p, x))) ** 2 for x, y, w in samples)
            self.rmse = math.sqrt(se / sw) if sw else None

        for mode in ("cool", "heat"):
            num = EFF_PRIOR[mode] * EFF_PRIOR_WEIGHT
            den = EFF_PRIOR_WEIGHT
            for T, e, y, w in eff_rows[mode]:
                num += w * (y - self.drift(T, e["Tout"], e.get("G")))
                den += w
            v = num / den
            self.eff[mode] = max(-6.0, min(-0.2, v)) if mode == "cool" else min(6.0, max(0.2, v))
            self.n_eff[mode] = len(eff_rows[mode])
            if off_rows[mode]:
                sw = sum(w for _, w in off_rows[mode])
                self.offset[mode] = max(-4.0, min(4.0, sum(o * w for o, w in off_rows[mode]) / sw))
