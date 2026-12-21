"""Parameter-Sweep für den kombi-Regler (nutzt sim_phasen.py).

Aufruf
  python sim_sweep.py cache simdata/ <cachedir>      # Tagesdaten + WP-Abwürfe einmal aufbereiten
  python sim_sweep.py sweep <cachedir> <out.csv>     # alle Varianten, parallel über Tage
  python sim_sweep.py robust <cachedir> <out.csv>    # ausgewählte Settings mit verschiedenen Vorwarnungen

Takt 3 s (Regeln und Lesen), Totzeit 10 s. Vorwarnung nur für WW-Abwürfe; der Schätzer meldet
zufällig 10..60 s vorher (fester Seed je Abwurf), Heizungsabwürfe kommen unangekündigt.
"""
import csv, datetime as dt, os, pickle, random, sys
from array import array
from multiprocessing import Pool

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("SIM_INTERVAL_S", "3")
os.environ.setdefault("SIM_POLL_S", "3")
import sim_phasen as S

ARR = ("L1", "L2", "L3", "A", "B", "wp1", "wp2", "wp3")


def cache(src, dst):
    os.makedirs(dst, exist_ok=True)
    offs, start = S.load_ww_off(src)
    for day, d in S.days(src):
        t0 = dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc).timestamp()
        drops = S.wp_drops(d)
        S.label_ww(drops, t0, offs, start)
        c = {k: array("d", d[k]) for k in ARR}
        c.update(n=d["n"], ok=bytes(d["ok"]), drops=drops)
        with open(os.path.join(dst, day + ".pkl"), "wb") as f:
            pickle.dump(c, f, protocol=pickle.HIGHEST_PROTOCOL)
        print(day, file=sys.stderr)


def load(path):
    with open(path, "rb") as f:
        c = pickle.load(f)
    d = {k: list(c[k]) for k in ARR}
    d.update(n=c["n"], ok=[bool(x) for x in c["ok"]])
    return d, c["drops"], os.path.basename(path)[:10]


def warn_list(drops, day, lead="zufall", miss=0.0):
    rng = random.Random(day)
    out = []
    for x in drops:
        r_lead, r_miss = rng.randint(10, 60), rng.random()
        if not x["ww"] or r_miss < miss:
            continue
        out.append(dict(x, lead=r_lead if lead == "zufall" else lead))
    return out


# ---------------------------------------------------------------- Varianten
def ramp_variants():
    v = []
    for dly in (5, 10, 20, 30):
        v.append((f"200 W, je Schritt {dly} s warten", dict(ramp_w=200, delay_after="jede", delay_s=dly)))
    for r in (100, 200, 400):
        for dly in (10, 30, 60):
            v.append((f"{r} W/Takt, {dly} s nach Absenkung", dict(ramp_w=r, delay_after="runter", delay_s=dly)))
    for dly in (30, 60, 120):
        v.append((f"Sprung, {dly} s nach Absenkung", dict(ramp_w=None, delay_after="runter", delay_s=dly)))
    return v


HOLDS = (("keine", dict()), ("60 s immer", dict(hold_s=60)), ("180 s immer", dict(hold_s=180)),
         ("60 s adaptiv", dict(hold_s=60, hold_mode="adaptiv")),
         ("180 s adaptiv", dict(hold_s=180, hold_mode="adaptiv")),
         ("300 s adaptiv", dict(hold_s=300, hold_mode="adaptiv")))


def sweep_configs():
    cfgs = [("fest 900 W", "-", dict(static=900))]
    for rn, rk in ramp_variants():
        for hn, hk in HOLDS:
            cfgs.append((rn, hn, dict(rk, **hk)))
    return cfgs


def run_day(args):
    path, cfgs, warn_opts = args
    d, drops, day = load(path)
    res = {}
    for wname, wkw in warn_opts:
        warn = warn_list(drops, day, **wkw)
        for i, (rn, hn, kw) in enumerate(cfgs):
            for pk in ("A", "B"):
                kw2 = dict(kw)
                if "static" not in kw2:
                    kw2["warn"] = warn
                res[(wname, i, pk)] = S.simulate(d, pk, **kw2)
    return day, res


def run(cachedir, cfgs, warn_opts, out_csv):
    files = sorted(os.path.join(cachedir, f) for f in os.listdir(cachedir) if f.endswith(".pkl"))
    tot = {}
    with Pool(max(1, (os.cpu_count() or 2) - 1)) as pool:
        for day, res in pool.imap_unordered(run_day, [(f, cfgs, warn_opts) for f in files]):
            for key, m in res.items():
                S.add(tot.setdefault(key, {}), m)
            print(day, file=sys.stderr)
    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Vorwarnung", "Rampe", "Pendel-Sperre", "Szenario", "s_ueber_800", "Ereignisse",
                    "max_W", "Erzeugt_kWh", "Potenzial_kWh", "Limitwechsel"])
        for (wname, i, pk), t in sorted(tot.items()):
            rn, hn, _ = cfgs[i]
            w.writerow([wname, rn, hn, pk, t["gt800"], t["events"], round(t["max_out"]),
                        round(t["e_prod"], 1), round(t["e_pot"], 1), t["changes"]])


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "cache":
        cache(sys.argv[2], sys.argv[3])
    elif cmd == "sweep":
        run(sys.argv[2], sweep_configs(), (("zufällig 10-60 s", dict()),), sys.argv[3])
    elif cmd == "robust":
        picks = [tuple(x.split("|")) for x in os.environ["SIM_PICKS"].split(";")]
        allc = {(rn, hn): kw for rn, hn, kw in sweep_configs()}
        cfgs = [(rn, hn, allc[(rn, hn)]) for rn, hn in picks]
        warn_opts = (("zufällig 10-60 s", dict()), ("immer 10 s", dict(lead=10)), ("immer 60 s", dict(lead=60)),
                     ("30 % verpasst", dict(miss=0.3)), ("keine", dict(miss=1.0)))
        run(sys.argv[2], cfgs, warn_opts, sys.argv[3])
