"""Boost-Ende gegen die gemessene Verdichterleistung (E10) validieren.

Wahrheit: Verdichter-Stopp = Leistung < 300 W. Vorhersage: StopEstimator (T-basiert) + Nachlauf.
Aufruf: python sim_boost.py [data/leistung_5s.json]   (5-s-Raster Gesamtleistung L1+L2+L3, Pumpe, Verdichter)
"""
import json, statistics as st, sys
sys.path.insert(0, "zero_control/app")
from warmwasser import BoostConfig, StopEstimator

PW = sys.argv[1] if len(sys.argv) > 1 else "data/leistung_5s.json"
D = json.load(open(PW)); W, P, t0w = D["W"], D["P"], D["t0"]
TD = json.load(open("data/temperatur_1min.json"))   # 1-min-Raster: T, S (Soll), t0 in Minuten
T, tT, SOLL = TD["T"], TD["t0"], TD["S"]


def soll_at(m):
    v = SOLL[min(max(int(m - tT), 0), len(SOLL) - 1)]
    return v if v > 20 else 44.0


def tidx(k):  # 5-s-Index -> T-Index (Minute)
    return int((t0w + k * 5) // 60 - tT)


def slope(i, Wd=6):
    xs = range(max(0, i - Wd), i + 1); ys = [T[j] for j in xs]
    mx = sum(xs) / len(xs); my = sum(ys) / len(ys); d = sum((x - mx) ** 2 for x in xs)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / d * 60 if d else 0.0


def runs():
    out, i, n = [], 0, len(W)
    while i < n:
        if W[i] < 500: i += 1; continue
        a = i
        while i < n and W[i] >= 300: i += 1
        out.append((a, i))
    return out


def evaluate(lead_s, tail_mode):
    cfg = BoostConfig(off_lead_s=lead_s); est = StopEstimator(cfg); res = {"WW-only": [], "gemischt": []}
    for a, b in runs():
        pk = [k for k in range(a, b) if P[k]]
        if not pk or a < 12: continue
        pa, pb = pk[0], pk[-1] + 1
        lag = (pa - a) * 5
        kind = "WW-only" if lag <= 30 else "gemischt"
        tail = (60 if kind == "gemischt" else 0) if tail_mode else 0
        ia = tidx(pa); sol = soll_at(tT + ia); ts = T[ia]
        truth = b * 5.0                                # Verdichter-Stopp (s)
        end = None
        for k in range(pa, b + 24):
            j = tidx(k)
            if k * 5 - pa * 5 < 8 * 60: continue
            rem = est.remaining_min(T[j], sol, (k - pa) * 5 / 60, slope(j), ts)
            if rem * 60 + tail <= lead_s:
                end = k * 5.0; break
        if end is None: end = pb * 5.0 + max(tail - lead_s, 0)   # Signal kam zuerst
        end = min(end, pb * 5.0 + max(tail - lead_s, 0))   # Pumpe-aus-Signal begrenzt (Nachlauf bekannt)
        res[kind].append(end - (truth - lead_s))       # 0 = ideal (Lead vor wahrem Stopp), + = zu spät
        rise = next((j for j in range(ia, ia + 200) if T[j] >= ts + 0.5), None)
        if rise: est.add_phase(rise - ia, (T[tidx(pb) - 1] - T[rise]) / max(tidx(pb) - 1 - rise, 1) * 60)
    return res


def fmt(v):
    v = sorted(v); n = len(v)
    late = [x for x in v if x > 0]; early = [-x for x in v if x < 0]
    return (f"n={n:2d} Median {st.median(v):+5.0f} s  p10 {v[n // 10]:+5.0f}  p90 {v[n * 9 // 10]:+5.0f}  "
            f"zu spät {len(late)}x (max {max(late) if late else 0:.0f} s)  zu früh {len(early)}x (max {max(early) if early else 0:.0f} s)")


if __name__ == "__main__":
    print("Fehler Boost-Ende vs. (wahrer Verdichter-Stopp - Lead); + = zu spät (Einspeise-Risiko)")
    for lead in (30, 60, 90):
        for tm in (False, True):
            r = evaluate(lead, tm)
            print(f"Lead {lead:>2} s, Nachlauf-Regel {'an ' if tm else 'aus'}:")
            for k, v in r.items(): print(f"   {k:<9}", fmt(v))
    print("\nNaiv: Boost endet mit Pumpe-aus-Signal -> gemischte Läufe enden ~60 s zu früh (Verdichter läuft weiter), WW-only ~0 s")
