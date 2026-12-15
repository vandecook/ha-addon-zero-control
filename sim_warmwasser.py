"""Replay der CSV-Entnahmen gegen ein Speichermodell: Festzeit-Fenster vs. Vorregelung.

Aufruf: python -I sim_warmwasser.py [csv] [volumen_l]
"""
import csv, sys, datetime as dt
from zero_control.app.warmwasser import (WWConfig, DemandProfile, HeatRateEstimator, decide,
                            liters_to_dt, heat_energy_kwh)

CSV = r"C:/Users/kh/Downloads/warmwassersimulation.csv"
VOL = 200.0
if __name__ == "__main__":
    CSV = sys.argv[1] if len(sys.argv) > 1 else CSV
    VOL = float(sys.argv[2]) if len(sys.argv) > 2 else VOL
RATE = 9.0            # K/h Aufheizrate der WP im Modell
LOSS_K = 0.02         # 1/h: Verlust = LOSS_K * (T - 20)
SURPLUS = (10.5, 14.5)  # ANNAHME: Stand-in für PV-Überschuss (echtes Signal kommt später aus dem Add-on)


def load():
    rows = {"T": [], "P": []}
    for x in csv.DictReader(open(CSV)):
        e = x["entity_id"]
        t = int(dt.datetime.fromisoformat(x["last_changed"].replace("Z", "+00:00")).timestamp() // 60)
        if e.endswith("isttemperatur"):
            try: rows["T"].append((t, float(x["state"])))
            except ValueError: pass
        elif e.endswith("warmwasserpumpe"):
            rows["P"].append((t, 1 if x["state"] == "on" else 0))
    t0 = min(t for t, _ in rows["T"]); t1 = max(t for t, _ in rows["T"])
    out = {}
    for k, l in rows.items():
        l.sort(); arr = []; i = 0; cur = l[0][1] if k == "P" else None
        for m in range(t0, t1 + 1):
            while i < len(l) and l[i][0] <= m: cur = l[i][1]; i += 1
            arr.append(cur)
        f = next(v for v in arr if v is not None)
        out[k] = [f if v is None else v for v in arr]
    return t0, out["T"], out["P"]


def detect_draws(T, P, thr=0.08, mind=0.5):
    n = len(T)
    Ts = [sum(T[max(0, i - 1):i + 2]) / len(T[max(0, i - 1):i + 2]) for i in range(n)]
    mark = [i >= 3 and (Ts[i] - Ts[i - 3]) / 3 <= -thr and not P[i] for i in range(n)]
    ev, i = [], 0
    while i < n:
        if not mark[i]: i += 1; continue
        a = b = i; gap = 0
        while i < n and gap <= 4:
            if mark[i]: b = i; gap = 0
            else: gap += 1
            i += 1
        s, e = max(0, a - 3), min(n - 1, b + 2)
        dT = max(Ts[s:e + 1]) - min(Ts[s:e + 1])
        if dT >= mind: ev.append((s, dT))
    return ev


def local_hour(t0, i):
    d = dt.datetime.fromtimestamp((t0 + i) * 60, dt.timezone.utc) + dt.timedelta(hours=1)
    return d.hour + d.minute / 60, d.date()


def run(strategy, t0, n, draws, cfg):
    T = 45.0; on = False; soll = 44.0; charging = False
    prof = DemandProfile(); est = HeatRateEstimator()
    day_h = [0.0] * 24; cur_day = None
    ph_start = None
    m = dict(kwh=0.0, kwh_surplus=0.0, cycles=0, short_ev=0, short_l=0.0, draws=0, lsum=0.0, tsum=0.0, loss=0.0)
    byday = {}
    for i in range(n):
        h, day = local_hour(t0, i)
        if cur_day is None: cur_day = day
        if day != cur_day:
            prof.add_day(day_h); day_h = [0.0] * 24; cur_day = day
        sur = SURPLUS[0] <= h < SURPLUS[1]
        # Entnahme
        if i in draws:
            dT = draws[i]; L = dT * 200 / 30 if False else dT * VOL / (cfg.t_mix - cfg.t_cold)
            m["draws"] += 1; day_h[int(h)] += L; m["lsum"] += L
            if T - dT < cfg.t_min:
                m["short_ev"] += 1; m["short_l"] += (cfg.t_min - (T - dT)) * VOL / (cfg.t_mix - cfg.t_cold)
            T -= dT
        # Soll
        if strategy == "fest":
            soll = 47.0 if 9 + 22 / 60 <= h < 14 + 32 / 60 else 44.0
        else:
            d = decide(T, h, est.rate(cfg.default_rate_k_per_h), prof, sur and strategy == "dyn+pv", charging, cfg)
            soll, charging = d.soll, d.charging
        # WP-Hysterese
        if not on and T < soll - cfg.hyst_start_k: on = True; ph_start = (i, T); m["cycles"] += 1
        if on and T >= soll + cfg.hyst_stop_k:
            on = False
            est.add_phase(ph_start[1], T, i - ph_start[0])
        loss = LOSS_K * (T - 20) / 60
        if on:
            T += RATE / 60
            e = RATE / 60 * VOL * 1.163 / 1000
            m["kwh"] += e
            if sur: m["kwh_surplus"] += e
        T -= loss; m["loss"] += loss * VOL * 1.163 / 1000
        m["tsum"] += T
        k = str(day); b = byday.setdefault(k, [0, 0]); b[0] += 1
    m["tavg"] = m["tsum"] / n
    return m


def main():
    t0, T, P = load(); n = len(T)
    cfg = WWConfig(volume_l=VOL)
    ev = detect_draws(T, P)
    draws = {}
    for s, dT in ev: draws[s] = draws.get(s, 0) + dT
    days = n / 1440
    print(f"{n} min = {days:.1f} Tage, {len(ev)} Entnahmen, Σ {sum(draws.values()) * VOL / 30:.0f} L @ {VOL:.0f} L Speicher\n")
    print(f"{'Strategie':<22}{'kWh/Tag':>9}{'Zyklen/Tag':>12}{'Fehl-Ereign.':>14}{'Fehl-L':>8}{'kWh im PV-Fenster':>19}{'Ø T [°C]':>10}{'Verlust kWh/Tag':>17}")
    for name, key in [("Festzeit 47/44", "fest"), ("Vorregelung", "dyn"), ("Vorregelung + PV", "dyn+pv")]:
        r = run(key, t0, n, draws, cfg)
        share = r["kwh_surplus"] / r["kwh"] * 100 if r["kwh"] else 0
        print(f"{name:<22}{r['kwh']/days:>9.2f}{r['cycles']/days:>12.1f}{r['short_ev']:>14}{r['short_l']:>8.0f}{r['kwh_surplus']/days:>12.2f} ({share:>3.0f}%){r['tavg']:>10.1f}{r['loss']/days:>17.2f}")


if __name__ == "__main__":
    main()
