"""Regelalgorithmus (controller.decide) offline gegen aufgezeichnete Netz-/PV-Daten testen.

Eingabe: 1-s-Raster mit amis_main_active_power_in/out und pv_output_gesamt (HMS-1600 + HMS-400).
Aufruf:  python sim_regler.py <may_1s.json>

Modell
  Hauslast L      = PV - Einspeisung + Bezug (aus den Aufzeichnungen, exakt bis auf Zeitversatz)
  PV-Potenzial    = A: aufgezeichnete PV (untere Schranke, damals evtl. schon begrenzt)
                    B: gleitendes Maximum ±10 min (obere Schranke, "Sonne ohne Begrenzung")
  HMS-400         = 20 % des Potenzials (1 von 5 Modulen), max. 400 W, ungeregelt
  HMS-1600        = min(Potenzial-Anteil, Limit von vor D Sekunden)   (Totzeit OpenDTU + WR)
  Messung         = AMIS 2 s alt; WR-Leistung nur alle POLL s aktualisiert (OpenDTU-Abfrage)
  Regler          = alle 5 s decide(), last_change wie in main.py (jede Änderung setzt die Uhr)
"""
import json, sys
from collections import deque
sys.path.insert(0, "zero_control/app")
from controller import Config, Measurements, decide

D = json.load(open(sys.argv[1]))
PV, OUT, IN = D["pv_output_gesamt"], D["amis_main_active_power_out"], D["amis_main_active_power_in"]
N = len(PV)
ok = [PV[k] is not None and OUT[k] is not None and IN[k] is not None for k in range(N)]
LOAD = [max(PV[k] - OUT[k] + IN[k], 0.0) if ok[k] else 0.0 for k in range(N)]
POT_A = [PV[k] if ok[k] else 0.0 for k in range(N)]


def rolling_max(a, w):
    out, dq = [0.0] * len(a), deque()
    for k in range(len(a) + w):
        if k < len(a):
            while dq and a[dq[-1]] <= a[k]: dq.pop()
            dq.append(k)
        c = k - w
        if 0 <= c < len(a):
            while dq[0] < c - w: dq.popleft()
            out[c] = a[dq[0]]
    return out


POT_B = [min(x, 2000.0) for x in rolling_max(POT_A, 600)]


def simulate(pot, cfg=None, dead_s=10, poll_s=5, interval_s=5, fixed_limit=None):
    cfg = cfg or Config()
    limit_hist = deque([cfg.inverter_min_w] * (dead_s + 1), maxlen=dead_s + 1)
    prev, last_change = float(cfg.inverter_min_w), -1e9
    inv_meas = unc_meas = 0.0
    hist = deque(maxlen=3)  # (out, in) der letzten Sekunden für AMIS-Verzug
    m = dict(day_s=0, gt800=0, gt750=0, max_out=0.0, e_out=0.0, e_in=0.0, e_prod=0.0, e_pot=0.0,
             e_load=0.0, cmds=0, notbremse=0, events800=0)
    above = False
    for k in range(N):
        if not ok[k]: continue
        p = pot[k]; unc = min(0.2 * p, 400.0); ctrl_pot = min(p - unc, cfg.inverter_max_w)
        applied = fixed_limit if fixed_limit is not None else limit_hist[0]
        inv = min(ctrl_pot, applied)
        net = inv + unc - LOAD[k]
        out, inn = max(net, 0.0), max(-net, 0.0)
        hist.append((out, inn))
        if k % poll_s == 0: inv_meas, unc_meas = inv, unc
        if fixed_limit is None and k % interval_s == 0:
            go, gi = hist[0]
            d = decide(Measurements(go, gi, inv_meas, unc_meas), cfg, prev, k - last_change)
            new = int(round(d.limit_w))
            if new != int(prev):
                prev, last_change = float(new), k; m["cmds"] += 1
                if d.reason.startswith("NOTBREMSE"): m["notbremse"] += 1
        limit_hist.append(prev)
        if p > 30:
            m["day_s"] += 1
            m["gt800"] += out > cfg.grid_limit_w; m["gt750"] += out > cfg.grid_limit_w - cfg.safety_margin_w
            if out > cfg.grid_limit_w and not above: m["events800"] += 1
            above = out > cfg.grid_limit_w
            m["max_out"] = max(m["max_out"], out)
            m["e_out"] += out; m["e_in"] += inn; m["e_prod"] += inv + unc; m["e_pot"] += p; m["e_load"] += LOAD[k]
    for e in ("e_out", "e_in", "e_prod", "e_pot", "e_load"): m[e] /= 3.6e6
    m["self"] = m["e_prod"] - m["e_out"]
    return m


def row(name, m):
    return (f"{name:<34} >800W {m['gt800']:5d}s ({m['events800']:3d}x) >750W {m['gt750']:5d}s  max {m['max_out']:5.0f}W | "
            f"Erzeugt {m['e_prod']:5.2f} von {m['e_pot']:5.2f} kWh, Eigenverbr. {m['self']:5.2f}, "
            f"Einsp. {m['e_out']:5.2f}, Bezug {m['e_in']:5.2f} kWh | Befehle {m['cmds']:5d} (Notbr. {m['notbremse']})")


if __name__ == "__main__":
    print(f"Daten: {sum(ok)/3600:.1f} h, Hauslast-Energie bei Tag siehe unten\n")
    for pname, pot in (("A: PV wie aufgezeichnet", POT_A), ("B: PV-Potenzial (Hüllkurve)", POT_B)):
        print("=" * 30, pname, "=" * 30)
        print(row("ohne Regler (Limit 1600)", simulate(pot, fixed_limit=1600)))
        print(row("statisch Limit 900 W", simulate(pot, fixed_limit=900)))
        for tgt in (0, 750):
            for dead in (3, 10, 20):
                cfg = Config(target_feed_in_w=tgt)
                print(row(f"Regler Ziel {tgt:>3} W, Totzeit {dead:>2} s", simulate(pot, cfg, dead_s=dead)))
        print()
