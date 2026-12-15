"""Beobachter auf den aufgezeichneten Daten laufen lassen (5-s-Takt) und Ergebnis zusammenfassen.
python replay_observer.py"""
import json, sys, statistics as st
sys.path.insert(0, "zero_control/app")
from ww_observer import WWObserver, ObsConfig

pw = json.load(open("data/leistung_5s.json")); td = json.load(open("data/temperatur_1min.json"))
obs = WWObserver(ObsConfig())
t0 = pw["t0"]
for k, w in enumerate(pw["W"]):
    ts = t0 + k * 5
    m = int(ts // 60 - td["t0"])
    T = td["T"][min(max(m, 0), len(td["T"]) - 1)]
    soll = td["S"][min(max(m, 0), len(td["S"]) - 1)]
    obs.update(ts, T, soll, bool(pw["P"][k]), bool(pw["C"][k]), w)
ph = obs.phases
print(len(ph), "Phasen; Dauer:", obs.snapshot(ts)["durations"])
print("gelernt:", obs.learned())
print("Genauigkeit Pumpe-aus-Vorhersage:", obs.accuracy())
for k in ("WW-only", "gemischt"):
    t = [p["tail_s"] for p in ph if p["klass"] == k and p["tail_s"] is not None]
    n = len([p for p in ph if p["klass"] == k])
    if t: print(f"Nachlauf {k}: {n} Phasen, Median {st.median(t):.0f} s, min {min(t)} max {max(t)}")
