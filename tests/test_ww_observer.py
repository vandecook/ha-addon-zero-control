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


def _ww_only_with_overrun(o, t0, overrun_s):
    """Reiner WW-Lauf: T erreicht Soll + 1.9 (45.9) und die Pumpe läuft noch overrun_s weiter."""
    run(o, t0, t0 + 300, 42.0, 0, False, False, 40)
    reach = t0 + 300 + 300 + 3.9 / 10 * 3600                       # Totzeit 300 s, 10 K/h
    run(o, t0 + 300, reach + overrun_s, 42.0, 10, True, True, 1300, dead_s=300)
    run(o, reach + overrun_s, reach + overrun_s + 300, 46.0, 0, False, False, 40)
    return reach


def test_overrun_after_threshold_is_learned():
    o = WWObserver()
    t = 0
    for _ in range(3):
        _ww_only_with_overrun(o, t, 90)
        t += 4000
    assert all(90 <= p["overrun_s"] <= 110 for p in o.phases)
    L = o.learned()
    assert L["overrun_n"] == 3 and 90 <= L["overrun_s"] <= 110


def test_estimator_stays_on_during_overrun_with_learned_value():
    o = WWObserver()
    t = 0
    for _ in range(3):
        _ww_only_with_overrun(o, t, 90)
        t += 4000
    # vierte Phase: kurz nach Erreichen der Schwelle muss der Schätzer noch 'läuft' melden
    run(o, t, t + 300, 42.0, 0, False, False, 40)
    reach = t + 300 + 300 + 3.9 / 10 * 3600
    run(o, t + 300, reach + 60, 42.0, 10, True, True, 1300, dead_s=300)
    s = o.snapshot(reach + 60)
    assert s["est_running"] is True and 0 < s["phase"]["remaining_min"] <= 1


def test_overrun_default_used_without_history():
    o = WWObserver()
    assert o.learned()["overrun_s"] == ObsConfig().overrun_default_s and o.learned()["overrun_n"] == 0



def _with_err60(errs):
    o = WWObserver()
    o.phases = [{"start": i, "pred_err_s": ({"60": e} if e is not None else {})} for i, e in enumerate(errs)]
    return o


def test_warn_bias_from_late_predictions():
    o = _with_err60([-21, -5, -29, -34, -30, -38, -66, None])
    L = o.learned()
    assert L["warn_bias_n"] == 7 and L["warn_bias_s"] == 30


def test_warn_bias_needs_three_phases_only_extends_and_is_capped():
    assert _with_err60([-40, -50]).warn_bias_s() == 0                   # zu wenig Daten
    assert _with_err60([20, 30, 25]).warn_bias_s() == 0                 # Prognose zu früh: nicht verkürzen
    assert _with_err60([-900, -800, -700]).warn_bias_s() == ObsConfig().warn_bias_max_s
    assert _with_err60([-90] * 10 + [0] * 10).warn_bias_s() == 0        # nur die letzten 10 Phasen zählen


def test_warn_rated_before_compressor_stop_in_tail():
    o = WWObserver()
    run(o, 0, 300, 42.0, 0, False, True, 1200)                      # gemischt: Verdichter läuft schon
    run(o, 300, 1500, 42.0, 10, True, True, 1300, dead_s=300)
    o.mark_warn(1450)
    o.mark_warn(1490)                                               # nur der erste Auslöser zählt
    run(o, 1500, 1560, 46.0, 0, False, True, 1200)                  # 60 s Nachlauf
    run(o, 1560, 1700, 46.0, 0, False, False, 40)
    p = o.phases[0]
    assert p["warn_ts"] == 1450 and p["comp_stop_ts"] == 1560 and p["warn_lead_s"] == 110


def test_warn_in_tail_rated_after_and_missing_warn():
    o = WWObserver()
    run(o, 0, 600, 42.0, 0, False, False, 40)                       # WW-only: Verdichter stoppt mit der Pumpe
    run(o, 600, 2100, 42.0, 10, True, True, 1300, dead_s=300)
    run(o, 2100, 2200, 46.0, 0, False, False, 40)
    o.mark_warn(2150)                                               # nach Phasenende ohne Nachlauf: ignoriert
    p = o.phases[0]
    assert p["warn_lead_s"] is None and p["comp_stop_ts"] == 2100
    L = o.learned()
    assert L["warn_eval_n"] == 1 and L["warn_none_n"] == 1 and L["warn_before_n"] == 0

    o = WWObserver()
    run(o, 0, 600, 42.0, 0, False, False, 40)
    run(o, 600, 2100, 42.0, 10, True, True, 1300, dead_s=300)
    o.mark_warn(2095)
    run(o, 2100, 2200, 46.0, 0, False, False, 40)
    assert o.phases[0]["warn_lead_s"] == 5


def test_warn_after_stop_is_negative():
    o = WWObserver()
    run(o, 0, 300, 42.0, 0, False, True, 1200)
    run(o, 300, 1500, 42.0, 10, True, True, 1300, dead_s=300)
    run(o, 1500, 1560, 46.0, 0, False, True, 1200)
    o.mark_warn(1500)                                               # im Nachlauf, Stopp bei 1560
    run(o, 1560, 1700, 46.0, 0, False, False, 40)
    assert o.phases[0]["warn_lead_s"] == 60
    o.phases[0]["warn_lead_s"] = -12
    L = o.learned()
    assert L["warn_after_n"] == 1 and L["warn_lead_median_s"] == -12

# ---------------------------------------------------------------- Energiezähler je Phase
class Counters:
    """Gesamtzähler Wärme / Strom (kWh), integriert mit konstanter Leistung, 0.01 kWh Auflösung wie HPP."""

    def __init__(self, heat=1000.0, el=500.0):
        self.heat, self.el = heat, el


def run_e(obs, c, t_from, t_to, T0, rate_k_h, pump, comp, power, heat_kw, el_kw,
          soll=44.0, dt=5, dead_s=0, missing=False):
    t = t_from
    while t < t_to:
        el = t - t_from
        T = T0 + (max(el - dead_s, 0) / 3600) * rate_k_h
        c.heat += heat_kw * dt / 3600
        c.el += el_kw * dt / 3600
        h, e = (None, None) if missing else (round(c.heat, 2), round(c.el, 2))
        obs.update(t, round(T, 1), soll, pump, comp, power, h, e)
        t += dt
    return T0 + (max(t_to - t_from - dead_s, 0) / 3600) * rate_k_h


def test_phase_energy_and_cop_from_counters():
    o, c = WWObserver(), Counters()
    run_e(o, c, 0, 600, 42.0, 0, False, False, 40, 0, 0.04)
    Tend = run_e(o, c, 600, 2100, 42.0, 10, True, True, 1300, 4.0, 1.3, dead_s=300)   # 25 min
    run_e(o, c, 2100, 2400, Tend, 0, False, False, 40, 0, 0.04)
    p = o.phases[0]
    assert abs(p["heat_kwh"] - 4.0 * 25 / 60) < 0.05            # ca. 1.67 kWh
    assert abs(p["el_kwh"] - 1.3 * 25 / 60) < 0.05
    assert abs(p["cop"] - 4.0 / 1.3) < 0.15
    L = o.learned()
    assert L["heat_n"] == 1 and L["cop_n"] == 1 and abs(L["cop"] - p["cop"]) < 1e-9


def test_tail_energy_booked_at_compressor_stop():
    o, c = WWObserver(), Counters()
    run_e(o, c, 0, 300, 42.0, 0, False, True, 1200, 3.0, 1.2)
    run_e(o, c, 300, 1500, 42.0, 10, True, True, 1300, 4.0, 1.3, dead_s=300)
    run_e(o, c, 1500, 1560, 46.0, 0, False, True, 1200, 3.0, 1.2)        # 60 s Nachlauf
    run_e(o, c, 1560, 1700, 46.0, 0, False, False, 40, 0, 0.04)
    p = o.phases[0]
    assert p["tail_s"] == 60
    assert abs(p["heat_kwh"] - 4.0 * 20 / 60) < 0.05
    assert abs(p["heat_tail_kwh"] - 3.0 * 60 / 3600) < 0.02
    assert "el_tail_kwh" in p and "cop_tail" not in p


def test_missing_counters_leave_fields_empty_but_keep_phase():
    o, c = WWObserver(), Counters()
    run_e(o, c, 0, 600, 42.0, 0, False, False, 40, 0, 0.04, missing=True)
    Tend = run_e(o, c, 600, 2100, 42.0, 10, True, True, 1300, 4.0, 1.3, dead_s=300, missing=True)
    run_e(o, c, 2100, 2400, Tend, 0, False, False, 40, 0, 0.04, missing=True)
    p = o.phases[0]
    assert len(o.phases) == 1 and "heat_kwh" not in p and "cop" not in p
    assert o.learned()["heat_kwh"] is None and o.learned()["heat_n"] == 0


def test_stale_counter_at_boundary_is_ignored():
    o, c = WWObserver(), Counters()
    run_e(o, c, 0, 600, 42.0, 0, False, False, 40, 0, 0.04)
    # Zähler fällt 10 min vor dem Phasenende aus -> Stand bei Pumpe-aus zu alt
    Tend = run_e(o, c, 600, 1500, 42.0, 10, True, True, 1300, 4.0, 1.3, dead_s=300)
    Tend = run_e(o, c, 1500, 2100, Tend, 10, True, True, 1300, 4.0, 1.3, missing=True)
    run_e(o, c, 2100, 2400, Tend, 0, False, False, 40, 0, 0.04, missing=True)
    assert len(o.phases) == 1 and "heat_kwh" not in o.phases[0]


def test_counter_reset_is_not_booked():
    o, c = WWObserver(), Counters()
    run_e(o, c, 0, 600, 42.0, 0, False, False, 40, 0, 0.04)
    Tend = run_e(o, c, 600, 1200, 42.0, 10, True, True, 1300, 4.0, 1.3, dead_s=300)
    c.heat, c.el = 0.0, 0.0                                              # Zähler zurückgesetzt
    Tend = run_e(o, c, 1200, 2100, Tend, 10, True, True, 1300, 4.0, 1.3)
    run_e(o, c, 2100, 2400, Tend, 0, False, False, 40, 0, 0.04)
    p = o.phases[0]
    assert "heat_kwh" not in p and "el_kwh" not in p and "cop" not in p


def test_energy_fields_survive_history_reload():
    o, c = WWObserver(), Counters()
    run_e(o, c, 0, 600, 42.0, 0, False, False, 40, 0, 0.04)
    Tend = run_e(o, c, 600, 2100, 42.0, 10, True, True, 1300, 4.0, 1.3, dead_s=300)
    run_e(o, c, 2100, 2400, Tend, 0, False, False, 40, 0, 0.04)
    o2 = WWObserver(history=o.history())
    assert o2.phases[0]["heat_kwh"] == o.phases[0]["heat_kwh"] and o2.learned()["cop_n"] == 1


def _phase(o, soll=44.0):
    run(o, 0, 600, 42.0, 0, False, False, 40)
    Tend = run(o, 600, 600 + 1500, 42.0, 10, True, True, 1300, soll=soll, dead_s=300)
    return Tend


def test_live_snapshot_has_curve_with_projection():
    o = WWObserver()
    _phase(o)                                    # Phase läuft noch (Pumpe an)
    s = o.snapshot(2100)
    cv = s["phase"]["curve"]
    assert cv["start"] == 600 and cv["now"] == 1500
    assert cv["stop_t"] == round(44.0 + o.bcfg.stop_k, 1) and cv["soll"] == 44.0
    assert cv["T"][0][0] == 0 and cv["T"][-1][0] >= 1480
    assert all(b[0] - a[0] >= 10 for a, b in zip(cv["T"], cv["T"][1:]))
    assert cv["P"] and cv["P"][-1][1] == 1300
    assert cv["pred"] and len(cv["pred"][0]) == 3
    assert cv["proj"][0][0] == 1500
    assert cv["proj"][1][1] == cv["stop_t"] and cv["proj"][1][0] >= 1500
    assert cv["comp_stop"] >= cv["pump_off"] >= 1500


def test_finished_phase_keeps_thinned_curve_and_is_retrievable():
    o = WWObserver()
    Tend = _phase(o)
    run(o, 2100, 2400, Tend, 0, False, False, 40)
    p = o.phases[0]
    cv = p["curve"]
    assert cv["end"] == 1500
    assert all(b[0] - a[0] >= 30 for a, b in zip(cv["T"][:-1], cv["T"][1:-1]))
    assert cv["T"][-1][0] >= 1480                # letzter Punkt bleibt erhalten
    assert len(cv["T"]) <= 1500 / 30 + 2
    d = o.phase_detail(p["start"])
    assert d["curve"] == cv and not any(k.startswith("_") for k in d)
    assert o.phase_detail(12345) is None
    last = o.snapshot(2400)["last_phases"][0]
    assert "curve" not in last and last["has_curve"] is True
    assert "curve" in o.history()["phases"][0]


def test_old_history_without_curve_still_loads():
    o = WWObserver(history={"phases": [{"start": 1, "dur_min": 20, "klass": "WW-only", "dead_min": 5,
                                        "rate_k_h": 12, "soll": 44.0, "pred_err_s": {}}]})
    assert o.snapshot(10)["last_phases"][0]["has_curve"] is False


def test_soll_change_after_pump_start_is_used():
    # Sollwert springt 6 s nach Pumpe-an von 44 auf 47 (Messung 22.12.): Schwelle 48,9 statt 45,9
    o = WWObserver()
    run(o, 0, 600, 44.5, 0, False, False, 40)
    run(o, 600, 606, 44.5, 0, True, True, 1300, soll=44.0)
    run(o, 610, 2400, 44.5, 10, True, True, 1300, soll=47.0)    # T am Ende rund 49,5
    assert o.phases == [] and o.phase["soll"] == 47.0
    assert o.phase["reach"] > 2000                              # nicht schon bei 45,9
    run(o, 2400, 2700, 49.5, 0, False, False, 40, soll=47.0)
    assert o.phases[0]["soll"] == 47.0 and o.phases[0]["curve"]["stop_t"] == 48.9


def test_late_soll_drop_keeps_phase_class():
    # Zeitfenster endet: Sollwert fällt spät auf 44, die Phase bleibt eine 47er-Phase, kein Überlauf gelernt
    o = WWObserver()
    run(o, 0, 600, 44.5, 0, False, False, 40)
    run(o, 600, 1800, 44.5, 10, True, True, 1300, soll=47.0)
    run(o, 1800, 1860, 47.8, 0, True, True, 1300, soll=44.0)
    run(o, 1860, 2200, 47.8, 0, False, False, 40, soll=44.0)
    p = o.phases[0]
    assert p["soll"] == 47.0 and p["overrun_s"] is None


# ---------------------------------------------------------------- Hysterese der WP
def test_thresholds_follow_hysteresis_and_bad_values_are_ignored():
    o = WWObserver()
    o.set_hysteresis(3.0)
    run(o, 0, 300, 45.0, 0, False, False, 40)
    s = o.snapshot(300)
    assert (s["start_threshold"], s["stop_threshold"]) == (40.9, 46.9)
    for bad in (None, 0.0, 99.0):
        o.set_hysteresis(bad)
    assert o.hyst_k == 3.0
    assert WWObserver(history=o.history()).hyst_k == 3.0            # überlebt einen Neustart


def test_overrun_and_estimate_use_3k_threshold():
    o = WWObserver()
    o.set_hysteresis(3.0)
    run(o, 0, 600, 41.0, 0, False, False, 40)
    end = 600 + 300 + 5.9 / 20 * 3600 + 55                          # 46,9 erreicht, dann 55 s Überlauf
    mid = end - 45                                                  # 46,9 gerade erreicht: weit über 45,9, läuft noch
    T = run(o, 600, mid, 41.0, 20, True, True, 1400, dead_s=300)
    assert o.snapshot(mid)["est_running"] is True
    T = run(o, mid, end, T, 20, True, True, 1400)
    run(o, end, end + 100, T, 0, False, False, 40)
    p = o.phases[0]
    assert 45 <= p["overrun_s"] <= 75 and p["hyst_k"] == 3.0


def test_hysteresis_change_during_phase_is_not_learned():
    o = WWObserver()
    run(o, 0, 600, 42.0, 0, False, False, 40)
    T = run(o, 600, 2100, 42.0, 12, True, True, 1300, dead_s=300)   # über 45,9
    assert o.phase["reach"] is not None
    o.set_hysteresis(3.0)
    assert o.phase["reach"] is None
    T = run(o, 2100, 2500, T, 12, True, True, 1300)
    run(o, 2500, 2600, T, 0, False, False, 40)
    p = o.phases[0]
    assert p["overrun_s"] is None and p["hyst_fix"] is True


def _old_phase(t_end, curve=True):
    p = {"start": 0, "end": 1000, "dur_min": 16.7, "soll": 44.0, "t_start": 41.0, "t_end": t_end, "dead_min": 8.0,
         "rate_k_h": 18.0, "klass": "WW-only", "tail_s": 0, "pred_err_s": {"60": -66}, "overrun_s": 240}
    if curve:
        p["curve"] = {"soll": 44.0, "stop_t": 45.9, "reach": 760, "end": 1000,
                      "T": [[0, 41.0], [760, 45.9], [930, 46.8], [960, 47.0], [1000, 47.1]], "P": [], "pred": []}
    return p


def test_old_phases_with_larger_hysteresis_are_restated_once():
    o = WWObserver(history={"phases": [_old_phase(47.1), _old_phase(47.1, curve=False), _old_phase(46.1)]})
    a, b, c = o.phases
    assert a["overrun_s"] == 55 and a["curve"]["stop_t"] == 46.9 and a["curve"]["reach"] == 945
    assert b["overrun_s"] is None and a["hyst_fix"] and b["hyst_fix"]
    assert c["overrun_s"] == 240 and "hyst_fix" not in c            # normale 2-K-Phase bleibt
    assert o._warn_bias_samples() == [-66]                          # nur die 2-K-Phase
    assert WWObserver(history=o.history()).phases == o.phases


def test_warn_counts_only_if_active_until_stop():
    def phase(marks):
        o = WWObserver()
        run(o, 0, 600, 42.0, 0, False, False, 40)
        run(o, 600, 2100, 42.0, 10, True, True, 1300, dead_s=300)
        for t in marks:
            o.mark_warn(t)
        run(o, 2100, 2200, 46.0, 0, False, False, 40)
        return o.learned(), o.snapshot(2200)["last_phases"][0]

    L, p = phase(range(1700, 1821, 3))                              # nach 120 s abgelaufen, Stopp bei 2100
    assert (L["warn_before_n"], L["warn_expired_n"]) == (0, 1) and p["warn_held"] is False
    L, p = phase(range(2000, 2100, 3))
    assert (L["warn_before_n"], L["warn_expired_n"]) == (1, 0) and p["warn_held"] is True


def test_old_warn_rating_is_derived_from_max_duration():
    o = WWObserver(history={"phases": [dict(_old_phase(46.1), warn_lead_s=v) for v in (100, 300)]})
    assert (o.learned()["warn_before_n"], o.learned()["warn_expired_n"]) == (1, 1)


def _rated(hyst, t_end, overrun):
    return dict(_old_phase(t_end), hyst_k=hyst, overrun_s=overrun)


def test_corrected_hysteresis_restates_only_wrongly_rated_phases():
    # WP lief mit 3 K, eingestellt waren 2 K: Endtemperatur passt nur zu 3 K
    o = WWObserver(history={"hyst_k": 2.0, "phases": [_rated(2.0, 47.1, 240), _rated(2.0, 46.1, 40)]})
    o.set_hysteresis(3.0)
    wrong, real = o.phases
    assert wrong["hyst_k"] == 3.0 and wrong["overrun_s"] == 55 and wrong["hyst_fix"]
    assert real["hyst_k"] == 2.0 and real["overrun_s"] == 40 and "hyst_fix" not in real    # WP wurde verstellt
    assert o._warn_bias_samples() == [-66]
    o.set_hysteresis(2.0)                                            # zurück: beide Phasen passen schon
    assert wrong["hyst_k"] == 3.0 and real["hyst_k"] == 2.0


def test_too_large_hysteresis_is_corrected_downwards():
    p = _rated(3.0, 46.1, None)                                      # 46,9 nie erreicht, WP stoppte mit 2 K
    p["curve"].update(stop_t=46.9, reach=None, T=[[0, 41.0], [940, 45.8], [970, 46.0], [1000, 46.1]])
    o = WWObserver(history={"hyst_k": 3.0, "phases": [p]})
    o.set_hysteresis(2.0)
    p = o.phases[0]
    assert (p["hyst_k"], p["overrun_s"], p["curve"]["stop_t"], p["hyst_fix"]) == (2.0, 45, 45.9, True)


def test_phase_with_changed_soll_is_not_restated():
    p = _rated(2.0, 47.1, None)
    p["curve"]["soll"] = 42.0
    o = WWObserver(history={"hyst_k": 2.0, "phases": [p]})
    o.set_hysteresis(3.0)
    assert o.phases[0]["hyst_k"] == 2.0 and "hyst_fix" not in o.phases[0]
