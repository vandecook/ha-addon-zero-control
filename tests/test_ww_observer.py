import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "zero_control", "app"))
from ww_observer import ObsConfig, WWObserver  # noqa: E402


def run(obs, t_from, t_to, T0, rate_k_h, pump, comp, power, soll=44.0, dt=5, dead_s=0):
    """Synthetischer Verlauf: T steigt (nach Totzeit) mit rate_k_h."""
    t = t_from
    while t < t_to:
        el = t - t_from
        T = T0 + (max(el - dead_s, 0) / 3600) * rate_k_h
        obs.update(t, round(T, 1), soll, pump, comp, power)
        t += dt
    return T0 + (max(t_to - t_from - dead_s, 0) / 3600) * rate_k_h


def test_ww_only_phase_is_detected_and_learned():
    o = WWObserver()
    run(o, 0, 600, 42.0, 0, False, False, 40)                       # Bereitschaft
    Tend = run(o, 600, 600 + 1500, 42.0, 10, True, True, 1300, dead_s=300)   # 25 min Heizen
    run(o, 2100, 2400, Tend, 0, False, False, 40)
    assert len(o.phases) == 1
    p = o.phases[0]
    assert p["klass"] == "WW-only" and p["tail_s"] == 0
    assert 24 <= p["dur_min"] <= 26 and abs(p["rate_k_h"] - 10) < 1.5
    assert p["p_mean_w"] == 1300


def test_mixed_phase_measures_tail():
    o = WWObserver()
    run(o, 0, 300, 42.0, 0, False, True, 1200)                      # Verdichter läuft (Heizen)
    run(o, 300, 300 + 1200, 42.0, 10, True, True, 1300, dead_s=300) # Pumpe startet 5 min später
    run(o, 1500, 1560, 46.0, 0, False, True, 1200)                  # 60 s Nachlauf
    run(o, 1560, 1700, 46.0, 0, False, False, 40)
    p = o.phases[0]
    assert p["klass"] == "gemischt" and p["tail_s"] == 60


def test_snapshot_remaining_decreases_and_expected_total():
    o = WWObserver()
    run(o, 0, 600, 42.0, 0, False, False, 40)
    run(o, 600, 1500, 42.0, 10, True, True, 1300, dead_s=300)
    s1 = o.snapshot(1500)
    run(o, 1500, 1800, 44.0, 10, True, True, 1300)
    s2 = o.snapshot(1800)
    assert s1["state"] == "WW-Bereitung" and s2["phase"]["remaining_min"] < s1["phase"]["remaining_min"]
    assert s2["phase"]["comp_stop_ts"] >= s2["phase"]["pump_off_ts"]
    assert "expected_total_min" in s2["phase"]


def test_idle_snapshot_has_expected_duration_and_thresholds():
    o = WWObserver()
    run(o, 0, 300, 45.0, 0, False, False, 40)
    s = o.snapshot(300)
    assert s["state"] == "Bereitschaft" and s["start_threshold"] == 41.9 and s["stop_threshold"] == 45.9
    assert s["expected_total_min"] > 0


def test_unknown_values_do_not_break():
    o = WWObserver()
    o.update(0, None, None, None, None, None)
    o.update(5, 45.0, 44.0, None, None, None)
    assert o.snapshot(5)["T"] == 45.0


def test_estimator_sensor_goes_off_once_per_phase_and_not_before_start():
    o = WWObserver()
    run(o, 0, 600, 42.0, 0, False, False, 40)
    assert o.snapshot(600)["est_running"] is False
    run(o, 600, 1500, 42.0, 10, True, True, 1300, dead_s=300)
    assert o.snapshot(1500)["est_running"] is True
    # weit nach dem erwarteten Ende, Pumpe noch an -> Schätzer meldet 'läuft nicht' und bleibt dabei
    run(o, 1500, 11000, 45.0, 0, True, True, 1300, dt=20)   # T steigt nicht mehr, Vorhersage weicht aus
    assert o.snapshot(11000)["est_running"] is False
    assert o.snapshot(11020)["est_running"] is False


def test_estimator_falls_back_when_compressor_power_drops_and_recovers():
    o = WWObserver()
    run(o, 0, 600, 42.0, 0, False, False, 40)
    run(o, 600, 1200, 42.0, 10, True, True, 1300, dead_s=300)
    assert o.snapshot(1200)["est_running"] is True
    run(o, 1200, 1230, 44.0, 0, True, False, 60)                 # Leistung weg, Pumpe noch an (30 s)
    s = o.snapshot(1230)
    assert s["est_running"] is False and s["est_reason"] == "Verdichter-Leistung weg"
    run(o, 1230, 1300, 44.0, 6, True, True, 1300)                # Leistung kommt zurück
    assert o.snapshot(1300)["est_running"] is True


def test_short_power_dip_within_grace_is_ignored():
    o = WWObserver()
    run(o, 0, 600, 42.0, 0, False, False, 40)
    run(o, 600, 1200, 42.0, 10, True, True, 1300, dead_s=300)
    run(o, 1200, 1210, 44.0, 0, True, False, 60)                 # nur 10 s
    assert o.snapshot(1210)["est_running"] is True
