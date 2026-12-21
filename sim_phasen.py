"""Phasensaubere Regelsimulation gegen aufgezeichnete Daten (nur HMS-1600 wird geregelt).

Aufruf
  python sim_phasen.py simdata/          # alle Tagesdateien JJJJ-MM-TT.csv.gz (aus fetch_influx.py)
  python sim_phasen.py export.csv        # eine HA-History-CSV (entity_id,state,last_changed)

Anlage
  Shelly A/B/C = Phase 1/2/3, positiv = Bezug, negativ = Einspeisung.
  HMS-400 (ungeregelt) an Phase 1, HMS-1600 (geregelt) an Phase 2.

AMIS (je Phase, ohne Verrechnung zwischen den Phasen)
  AMIS Out = max(-P1,0) + max(-P2,0) + max(-P3,0)
  AMIS In  = max(P1,0)  + max(P2,0)  + max(P3,0)

Regler 'kombi'
  Ziel Nulleinspeisung (saldiert): P1+P2+P3 = 0      ->  W_ziel = W_ist + P1 + P2 + P3
  Harte Grenze: AMIS Out <= G = 800 - Sicherheit    ->  Limit_max = P2 + W_ist + G - max(-P1,0) - max(-P3,0)
  Limit = min(W_ziel, Limit_max), begrenzt auf [WR-Min, WR-Max]; runter sofort, rauf mit Verzögerung/Rampe.
  Optional Sofortkorrektur je Sekunde: AMIS Out >= G  ->  Limit = W_ist - (AMIS Out - G)
Regler 'netto': bisheriges controller.decide() mit AMIS Out/In.

Modell
  1-s-Raster mit Letztwert-Halt; Werte gelten über Tagesgrenzen weiter.
  Phasenlast: L1 = Shelly A + HMS-400, L2 = Shelly B + HMS-1600, L3 = Shelly C, jeweils >= 0
  (der HMS-1600-Sensor läuft dem Shelly nach; ohne Begrenzung entstehen negative Lasten).
  PV-Potenzial  A: aufgezeichnet, B: gleitendes Maximum ±10 min (Hüllkurve, max. 2000 W)
  HMS-400 = 20 % des Potenzials (max. 400 W); HMS-1600 = min(Rest, Limit von vor 10 s).
  Messung 2 s alt, WR-Leistung alle 5 s, Regler alle 5 s.
"""
import csv, datetime as dt, gzip, os, sys
from collections import deque
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "zero_control", "app"))
from controller import Config, Measurements, decide

KEYS = {
    "sensor.amis_main_active_power_out": "amis_out", "sensor.amis_main_active_power_in": "amis_in",
    "sensor.hoymiles_1600_4t_power": "pv1600", "sensor.hoymiles_400_1t_power": "pv400",
    "sensor.shellyem3_e8db84d68986_channel_a_power": "ph_a",
    "sensor.shellyem3_e8db84d68986_channel_b_power": "ph_b",
    "sensor.shellyem3_e8db84d68986_channel_c_power": "ph_c",
    "sensor.e10_lwz303_active_power_in_l1": "wp1",
    "sensor.e10_lwz303_active_power_in_l2": "wp2",
    "sensor.e10_lwz303_active_power_in_l3": "wp3",
}


# ---------------------------------------------------------------- Daten
def read_events(path):
    """Ereignisse (Schlüssel, Sekunde seit Epoche, Wert) aus HA-History-CSV (auch .gz)."""
    op = gzip.open if path.endswith(".gz") else open
    ev = []
    with op(path, "rt", encoding="utf-8", errors="replace") as f:
        r = csv.reader(f)
        next(r, None)
        for row in r:
            if len(row) < 3 or row[0] not in KEYS:
                continue
            try:
                v = float(row[1])
            except ValueError:
                v = None                      # unavailable/unknown
            t = dt.datetime.fromisoformat(row[2].replace("Z", "+00:00")).timestamp()
            ev.append((KEYS[row[0]], t, v))
    ev.sort(key=lambda x: x[1])
    return ev


def build_grid(ev, t0, n, carry):
    """1-s-Raster ab t0 (n Sekunden) mit Letztwert-Halt; carry = letzte Werte vom Vortag."""
    cur = dict(carry)
    out = {k: [None] * n for k in KEYS.values()}
    i = 0
    for s in range(n):
        ts = t0 + s
        while i < len(ev) and ev[i][1] <= ts:
            k, _, v = ev[i]
            if v is not None or k.startswith("pv"):
                cur[k] = v                    # WR unavailable = 0 W, sonst letzten gültigen Wert halten
            i += 1
        for k in out:
            out[k][s] = cur.get(k)
    for k in ("pv1600", "pv400"):
        out[k] = [0.0 if x is None else x for x in out[k]]
    return out, cur


def rolling_max(a, w):
    out, dq = [0.0] * len(a), deque()
    for k in range(len(a) + w):
        if k < len(a):
            while dq and a[dq[-1]] <= a[k]:
                dq.pop()
            dq.append(k)
        c = k - w
        if 0 <= c < len(a):
            while dq[0] < c - w:
                dq.popleft()
            out[c] = a[dq[0]]
    return out


def prepare(g):
    n = len(g["pv1600"])
    ok = [g["ph_a"][k] is not None and g["ph_b"][k] is not None and g["ph_c"][k] is not None for k in range(n)]
    d = dict(n=n, ok=ok,
             L1=[max(g["ph_a"][k] + g["pv400"][k], 0.0) if ok[k] else 0.0 for k in range(n)],
             L2=[max(g["ph_b"][k] + g["pv1600"][k], 0.0) if ok[k] else 0.0 for k in range(n)],
             L3=[max(g["ph_c"][k], 0.0) if ok[k] else 0.0 for k in range(n)],
             A=[g["pv1600"][k] + g["pv400"][k] if ok[k] else 0.0 for k in range(n)])
    d["B"] = [min(x, 2000.0) for x in rolling_max(d["A"], 600)]
    for i in (1, 2, 3):
        d[f"wp{i}"] = [max(x or 0.0, 0.0) for x in g[f"wp{i}"]]
    # Realität: AMIS Out laut Sensor und laut Shelly-Phasen
    d["real_amis"] = [x or 0.0 for x in g["amis_out"]]
    d["real_phase"] = [(max(-g["ph_a"][k], 0) + max(-g["ph_b"][k], 0) + max(-g["ph_c"][k], 0)) if ok[k] else 0.0
                       for k in range(n)]
    return d


def days(path):
    """Liefert (Tag, Daten) je Kalendertag (UTC)."""
    if os.path.isdir(path):
        files = sorted(f for f in os.listdir(path) if f.endswith(".csv.gz") and f[:4].isdigit())
        carry = {}
        for f in files:
            t0 = dt.datetime.fromisoformat(f[:10]).replace(tzinfo=dt.timezone.utc).timestamp()
            g, carry = build_grid(read_events(os.path.join(path, f)), t0, 86400, carry)
            yield f[:10], prepare(g)
    else:
        ev = read_events(path)
        t0 = int(ev[0][1]) // 86400 * 86400
        t_end = ev[-1][1]
        carry = {}
        while t0 < t_end:
            part = [e for e in ev if t0 <= e[1] < t0 + 86400]
            g, carry = build_grid(part, t0, 86400, carry)
            yield dt.datetime.fromtimestamp(t0, dt.timezone.utc).date().isoformat(), prepare(g)
            t0 += 86400


# ---------------------------------------------------------------- Simulation
def amis(p1, p2, p3):
    return (max(-p1, 0) + max(-p2, 0) + max(-p3, 0), max(p1, 0) + max(p2, 0) + max(p3, 0))


def wp_drops(d):
    """Lastabwürfe der WP: Sekunde k, ab der die LWZ-Summe um > 400 W fällt; dazu Restleistung je Phase."""
    tot = [d["wp1"][k] + d["wp2"][k] + d["wp3"][k] for k in range(d["n"])]
    out, k, last = [], 25, -999
    while k < d["n"] - 25:
        if tot[k - 1] - tot[k] > 300 and k - last > 60:
            if sum(tot[k - 20:k - 5]) / 15 - sum(tot[k + 3:k + 18]) / 15 > 400:
                j = k - 1
                while j > 0 and tot[j] > 400:
                    j -= 1
                post = [sum(d[f"wp{i}"][k + 3:k + 18]) / 15 for i in (1, 2, 3)]
                out.append(dict(k=k, run=k - j, pre=sum(tot[k - 20:k - 5]) / 15, post=post))
                last = k
        k += 1
    return out


def load_ww_off(path):
    """Ausschaltflanken der Warmwasserpumpe (Sekunden seit Epoche) und Beginn der Aufzeichnung."""
    p = os.path.join(path, "ww.csv.gz")
    if not os.path.exists(p):
        return [], float("inf")
    with gzip.open(p, "rt", encoding="utf-8") as f:
        rows = [(dt.datetime.fromisoformat(r[3].replace("Z", "+00:00")).timestamp(), r[2])
                for r in csv.reader(f) if r[1] == "value" and r[0].endswith("warmwasserpumpe")]
    offs = [t for (t, v), (_, v0) in zip(rows[1:], rows) if v == "0" and v0 == "1"]
    return offs, (rows[0][0] if rows else float("inf"))


def label_ww(drops, t0, offs, start):
    """WW-Ende: ab Aufzeichnungsbeginn laut Pumpe (±150 s), davor geschätzt (Laufzeit < 60 min oder >= 1300 W)."""
    for x in drops:
        t = t0 + x["k"]
        if t >= start:
            x["ww"], x["src"] = any(abs(t - o) < 150 for o in offs), "Sensor"
        else:
            x["ww"], x["src"] = x["run"] < 3600 or x["pre"] >= 1300, "geschätzt"


INTERVAL_S = int(os.environ.get("SIM_INTERVAL_S", "5"))   # Regeltakt (WR-Ansteuerung)
POLL_S = int(os.environ.get("SIM_POLL_S", "5"))           # Lesetakt WR-Leistung


def simulate(d, pot_key, mode="kombi", safety_w=50, dead_s=10, poll_s=None, interval_s=None, instant=False,
             static=None, warn=None, lead_s=10, near=None, ramp_w=200, delay_s=10, delay_after="jede",
             hold_s=0, hold_mode="immer", warn_mode="voll", warn_w=1.0):
    """warn: Liste angekündigter WP-Abwürfe (aus wp_drops). lead_s Sekunden vorher rechnet der Regler,
    als wäre die WP schon aus: P_i - (LWZ_i - Rest_i), sofort und jede Sekunde bis 20 s nach dem Abwurf.
    Rampe: ramp_w W je Regeltakt (None = Sprung aufs Ziel); delay_s Wartezeit nach jeder Änderung
    (delay_after="jede", wie controller.py) oder nur nach einer Absenkung (delay_after="runter").
    Vorlauf je Abwurf: x["lead"] (Schätzer) statt lead_s, wenn vorhanden.
    Pendel-Sperre: rauf höchstens bis zum kleinsten Ziel der letzten hold_s Sekunden;
    hold_mode="adaptiv": nur wenn in den letzten 180 s mindestens 2 Absenkungen >= 100 W waren.
    Senkung bei Vorwarnung (warn_mode):
      "voll"      Nulleinspeisung nach dem Abwurf (Ziel und Grenze mit vorhergesagten Phasen)
      "kappung"   nur die Phasengrenze mit vorhergesagten Phasen, Ziel mit echten Werten
      "gewichtet" Ziel = Nullziel mit echten Werten - warn_w * wegfallende WP-Leistung, Grenze wie kappung
      "zeit"      wie gewichtet, Gewicht steigt linear von 0 auf 1 in warn_w Sekunden ab der Meldung"""
    interval_s = interval_s or INTERVAL_S
    poll_s = poll_s or POLL_S
    cfg = Config(target_feed_in_w=0, safety_margin_w=safety_w)
    G = cfg.grid_limit_w - safety_w
    pot, L1, L2, L3, ok = d[pot_key], d["L1"], d["L2"], d["L3"], d["ok"]
    win = {}
    for x in warn or ():
        for s in range(x["k"] - x.get("lead", lead_s), x["k"] + 20):
            win[s] = (x["post"], x["k"] - x.get("lead", lead_s))
    lh = deque([cfg.inverter_min_w] * (dead_s + 1), maxlen=dead_s + 1)
    prev, lc, ld = float(cfg.inverter_min_w), -1e9, -1e9
    w_m, meas = 0.0, deque(maxlen=3)
    m = dict(gt800=0, events=0, max_out=0.0, e_prod=0.0, e_pot=0.0, e_out=0.0, changes=0)
    tq, downs = deque(), deque()               # Ziele (k, tgt) für Pendel-Sperre, Zeitpunkte großer Absenkungen
    above = False
    for k in range(d["n"]):
        if not ok[k]:
            continue
        p = pot[k]
        unc = min(0.2 * p, 400.0)
        w = min(min(p - unc, cfg.inverter_max_w), static if static else lh[0])
        p1, p2, p3 = L1[k] - unc, L2[k] - w, L3[k]
        out, inn = amis(p1, p2, p3)
        meas.append((p1, p2, p3, out, inn, d["wp1"][k], d["wp2"][k], d["wp3"][k]))
        if k % poll_s == 0:
            w_m = w
        if static is None:
            m1, m2, m3, mo, mi, q1, q2, q3 = meas[0]
            warned = k in win
            if warned:                        # WP-Anteil, der gleich wegfällt, schon jetzt abziehen
                (r1, r2, r3), k_w = win[k]
                drop = max(q1 - r1, 0) + max(q2 - r2, 0) + max(q3 - r3, 0)
                real = (m1, m2, m3)
                m1, m2, m3 = m1 - max(q1 - r1, 0), m2 - max(q2 - r2, 0), m3 - max(q3 - r3, 0)
                mo, mi = amis(m1, m2, m3)
            if instant and mo >= G:
                t = max(w_m - (mo - G), cfg.inverter_min_w)
                if t < prev:
                    prev, lc, ld = float(round(t)), k, k
            if k % interval_s == 0 or warned:
                if mode == "netto":
                    new = decide(Measurements(mo, mi, w_m, unc), cfg, prev, k - lc).limit_w
                else:
                    ziel = w_m + m1 + m2 + m3
                    lmax = m2 + w_m + G - max(-m1, 0) - max(-m3, 0)
                    if warned and warn_mode != "voll":
                        ziel = w_m + sum(real)
                        if warn_mode in ("gewichtet", "zeit"):
                            wt = warn_w if warn_mode == "gewichtet" else min(1.0, (k - k_w) / warn_w)
                            ziel -= wt * drop          # Nullziel minus gewichteter WP-Anteil
                    tgt = min(max(min(ziel, lmax), cfg.inverter_min_w), cfg.inverter_max_w)
                    up = tgt
                    if hold_s:
                        tq.append((k, tgt))
                        while tq[0][0] < k - hold_s:
                            tq.popleft()
                        while downs and downs[0] < k - 180:
                            downs.popleft()
                        if hold_mode == "immer" or len(downs) >= 2:
                            up = min(t for _, t in tq)
                    if tgt < prev:
                        new = tgt
                    elif warned or k % interval_s or k - (lc if delay_after == "jede" else ld) < delay_s:
                        new = prev
                    else:
                        new = max(prev, up if ramp_w is None else min(up, prev + ramp_w))
                if int(round(new)) != int(prev):
                    if new < prev:
                        ld = k
                        if prev - new >= 100:
                            downs.append(k)
                    m["changes"] += abs(new - prev) >= 20      # WR-Befehle mit spürbarer Änderung
                    prev, lc = float(int(round(new))), k
            lh.append(prev)
        if p > 30:
            m["gt800"] += out > cfg.grid_limit_w
            m["gt800_wp"] = m.get("gt800_wp", 0) + (out > cfg.grid_limit_w and k in (near or ()))
            m["events"] += out > cfg.grid_limit_w and not above
            above = out > cfg.grid_limit_w
            m["max_out"] = max(m["max_out"], out)
            m["e_prod"] += (w + unc) / 3.6e6
            m["e_pot"] += p / 3.6e6
            m["e_out"] += out / 3.6e6
    return m


VARIANTS = (("fest 900 W", dict(static=900)),
            ("WW, 200 W/12 s (heute)", dict(warn="ww")),
            ("WW, 100 W/Takt", dict(warn="ww", delay_after="runter", ramp_w=100)),
            ("WW, 200 W/Takt", dict(warn="ww", delay_after="runter", ramp_w=200)),
            ("WW, 400 W/Takt", dict(warn="ww", delay_after="runter", ramp_w=400)),
            ("WW, Sprung nach 10 s", dict(warn="ww", delay_after="runter", ramp_w=None)),
            ("WW, Sprung nach 30 s", dict(warn="ww", delay_after="runter", ramp_w=None, delay_s=30)))


def add(tot, m):
    for k, v in m.items():
        tot[k] = max(tot.get(k, 0), v) if k == "max_out" else tot.get(k, 0) + v


if __name__ == "__main__":
    path = sys.argv[1]
    offs, ww_start = load_ww_off(path) if os.path.isdir(path) else ([], float("inf"))
    totals, cnt = {}, dict(ww_s=0, ww_g=0, heiz_s=0, heiz_g=0)
    real = dict(amis_s=0, phase_s=0, amis_max=0.0, phase_max=0.0, wp_s=0)
    bad_days = {}
    n_days = 0
    for day, d in days(path):
        n_days += 1
        t0 = dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc).timestamp()
        drops = wp_drops(d)
        label_ww(drops, t0, offs, ww_start)
        for x in drops:
            cnt[("ww_" if x["ww"] else "heiz_") + ("s" if x["src"] == "Sensor" else "g")] += 1
        warn = {"ww": [x for x in drops if x["ww"]], "all": drops}
        near = {s for x in drops for s in range(x["k"], x["k"] + 30)}
        ra = sum(1 for x in d["real_amis"] if x > 800)
        rp = sum(1 for x in d["real_phase"] if x > 800)
        real["amis_s"] += ra
        real["phase_s"] += rp
        real["wp_s"] += sum(1 for k in near if k < d["n"] and d["real_amis"][k] > 800)
        real["amis_max"] = max(real["amis_max"], max(d["real_amis"]))
        real["phase_max"] = max(real["phase_max"], max(d["real_phase"]))
        line = []
        for pk in ("A", "B"):
            for name, kw in VARIANTS:
                kw = dict(kw, near=near)
                if "warn" in kw:
                    kw["warn"] = warn[kw["warn"]]
                m = simulate(d, pk, **kw)
                add(totals.setdefault((pk, name), {}), m)
                if m["gt800"]:
                    line.append(f"{pk}/{name}: {m['gt800']} s, max {m['max_out']:.0f} W")
        if line or ra or rp:
            bad_days[day] = (ra, rp, line)
        print(f"{day} fertig", file=sys.stderr)
    print(f"Tage: {n_days}")
    print(f"WP-Lastabwürfe: WW {cnt['ww_s']} (Sensor) + {cnt['ww_g']} (geschätzt), "
          f"Heizung {cnt['heiz_s']} (Sensor) + {cnt['heiz_g']} (geschätzt)\n")
    print(f"Realität: AMIS Out > 800 W laut Sensor {real['amis_s']} s (max {real['amis_max']:.0f} W), "
          f"davon {real['wp_s']} s binnen 30 s nach WP-Abwurf; "
          f"laut Shelly-Phasen {real['phase_s']} s (max {real['phase_max']:.0f} W)\n")
    for pk, pname in (("A", "A gemessen"), ("B", "B Hüllkurve")):
        for name, _ in VARIANTS:
            t = totals[(pk, name)]
            print(f"{pname:12s} {name:28s} >800 W: {t['gt800']:5d} s ({t['events']:4d}x, nach WP-Abwurf {t.get('gt800_wp', 0):5d} s)"
                  f"  max {t['max_out']:5.0f} W  Erzeugt {t['e_prod']:6.1f} von {t['e_pot']:6.1f} kWh")
        print()
    print("Tage mit Überschreitung:")
    for day, (ra, rp, line) in bad_days.items():
        print(f"  {day}: real Sensor {ra} s, real Phasen {rp} s | " + "; ".join(line))
