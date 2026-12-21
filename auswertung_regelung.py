"""Regelgüte des Add-ons aus aufgezeichneten Daten bewerten (Tageskennzahlen).

Voraussetzung: Tagesdateien simdata/JJJJ-MM-TT.csv.gz (python fetch_influx.py fetch <von> <bis>).
Das WR-Limit holt das Skript selbst aus InfluxDB (influx.env).

Aufruf:  python auswertung_regelung.py 2026-12-14 2026-12-21

Saldo = AMIS In − Out: Bezug positiv, Einspeisung negativ (Out und In sind je Phase nicht saldiert).
Nur Zeiten mit Produktion (HMS-1600 > 15 W) zählen. Raster 5 s, Zeitzone UTC+1.
"""
import bisect, csv, datetime as dt, gzip, os, sys
from collections import defaultdict

import fetch_influx as F

HERE = os.path.dirname(os.path.abspath(__file__))
TZ = dt.timezone(dt.timedelta(hours=1))
STEP = 5
LIMIT_ENTITY = "hoymiles_1600_1_limit_nonpersistent_absolute"
GRID_LIMIT_W = 800


def ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


class Series:
    def __init__(self, pts):
        pts.sort()
        self.t, self.v = [p[0] for p in pts], [p[1] for p in pts]

    def __call__(self, t):
        i = bisect.bisect_right(self.t, t) - 1
        return self.v[i] if i >= 0 else None


def load(start, end):
    ser = defaultdict(list)
    day = dt.date.fromisoformat(start)
    while day <= dt.date.fromisoformat(end):
        p = os.path.join(HERE, "simdata", f"{day}.csv.gz")
        if not os.path.exists(p):
            sys.exit(f"fehlt: {p} (erst fetch_influx.py fetch ausführen)")
        for r in csv.DictReader(gzip.open(p, "rt")):
            try:
                ser[r["entity_id"].split(".", 1)[1]].append((ts(r["last_changed"]), float(r["state"])))
            except ValueError:
                pass
        day += dt.timedelta(days=1)
    cfg = F.load_env()
    flux = f'''from(bucket: "{cfg['INFLUX_BUCKET']}")
  |> range(start: {start}T00:00:00Z, stop: {(dt.date.fromisoformat(end) + dt.timedelta(days=1))}T00:00:00Z)
  |> filter(fn: (r) => r._field == "value" and r.entity_id == "{LIMIT_ENTITY}")
  |> keep(columns: ["entity_id", "_value", "_time"])'''
    for r in F.query(cfg, flux):
        if r.get("entity_id"):
            ser[LIMIT_ENTITY].append((ts(r["_time"]), float(r["_value"])))
    return ser


def main(start, end):
    ser = load(start, end)
    OUT, IN = Series(ser["amis_main_active_power_out"]), Series(ser["amis_main_active_power_in"])
    INV, UNC = Series(ser["hoymiles_1600_4t_power"]), Series(ser["hoymiles_400_1t_power"])
    lim = ser[LIMIT_ENTITY]
    print("Tag         Prod-h  WR-kWh  Einsp-Wh  Bezug-Wh  |Saldo|Ø  P5/P50/P95 W     Saldo<0  "
          "Saldo<-800 s  Out>800 s  min Saldo  Limit-Upd.  davon <=10W")
    day = dt.date.fromisoformat(start)
    while day <= dt.date.fromisoformat(end):
        a = dt.datetime.combine(day, dt.time(), TZ).timestamp()
        nets, e_inv, s800, o800 = [], 0.0, 0, 0
        t, stop = a, min(a + 86400, OUT.t[-1], IN.t[-1])   # nicht über das Datenende hinaus fortschreiben
        while t < stop:
            o, i, inv = OUT(t), IN(t), INV(t) or 0.0
            if o is not None and i is not None and inv > 15:
                n = i - o                      # Bezug +, Einspeisung −
                nets.append(n)
                e_inv += (inv + (UNC(t) or 0.0)) * STEP / 3600
                s800 += STEP if n < -GRID_LIMIT_W else 0
                o800 += STEP if o > GRID_LIMIT_W else 0
            t += STEP
        lv = [v for tt, v in sorted(lim) if a <= tt < a + 86400]
        small = sum(abs(lv[k] - lv[k - 1]) <= 10 for k in range(1, len(lv)))
        if nets:
            s, n = sorted(nets), len(nets)
            p = lambda q: s[int(q * (n - 1))]
            w = STEP / 3600
            print(f"{day}  {n * STEP / 3600:5.1f}  {e_inv / 1000:6.2f}  {sum(max(-x, 0) for x in nets) * w:8.0f}  "
                  f"{sum(max(x, 0) for x in nets) * w:8.0f}  {sum(map(abs, nets)) / n:8.0f}  "
                  f"{p(.05):5.0f}/{p(.5):4.0f}/{p(.95):4.0f}  {100 * sum(x < 0 for x in nets) / n:6.0f}%  "
                  f"{s800:12d}  {o800:9d}  {min(nets):9.0f}  {len(lv):10d}  {small:11d}")
        else:
            print(f"{day}  keine Produktion")
        day += dt.timedelta(days=1)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
