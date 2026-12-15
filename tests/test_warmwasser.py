import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "zero_control", "app"))
from warmwasser import (WWConfig, DemandProfile, HeatRateEstimator, decide,  # noqa: E402
                        reserve_liters, liters_to_dt, time_to_heat_min)

C = WWConfig()


def test_reserve_and_draw_are_consistent():
    r = reserve_liters(48, C)                 # 200 L * 10 K / 30 K
    assert round(r) == 67
    assert round(liters_to_dt(r, C), 1) == 10.0


def test_heat_rate_median_ignores_short_phases():
    e = HeatRateEstimator()
    e.add_phase(41, 46, 30)                   # 10 K/h
    e.add_phase(41, 42, 5)                    # zu kurz -> ignoriert
    e.add_phase(41, 46, 60)                   # 5 K/h
    assert e.rate(8) == 7.5
    assert HeatRateEstimator().rate(8) == 8


def test_time_to_heat():
    assert time_to_heat_min(42, 46, 8) == 30
    assert time_to_heat_min(47, 46, 8) == 0


def test_profile_expected_wraps_midnight():
    p = DemandProfile(prior_l_per_day=24, prior_weight_days=1)
    tot = p.expected(22.5, 3)
    assert tot > 0
    assert abs(p.expected(0, 24) - 24) < 1e-6


def test_decide_holds_when_full_and_no_surplus():
    p = DemandProfile()
    d = decide(49, 12.0, 8, p, False, False, C)
    assert d.reason == "halten" and d.soll == C.soll_low and not d.charging


def test_decide_charges_when_below_need_and_keeps_charging_to_target():
    p = DemandProfile()
    d = decide(38.5, 17.0, 8, p, False, False, C)
    assert d.charging and d.soll > 38.5 + C.hyst_start_k   # WP startet sicher
    d2 = decide(d.t_need + 1, 17.0, 8, p, False, True, C)    # über Bedarf, aber unter Ziel
    assert d2.charging
    d3 = decide(d.t_need + C.charge_step_k + 0.1, 17.0, 8, p, False, True, C)
    assert not d3.charging


def test_decide_uses_surplus_up_to_cap():
    p = DemandProfile()
    d = decide(46, 12.0, 8, p, True, False, C)
    assert d.charging and d.reason == "laden (Überschuss)" and d.soll == C.soll_high
    assert not decide(C.soll_high + C.hyst_stop_k, 12.0, 8, p, True, False, C).charging


from warmwasser import BoostConfig, StopEstimator, PowerLearner, boost_w  # noqa: E402

BC = BoostConfig()


def test_stop_estimator_prior_then_live():
    e = StopEstimator(BC)
    for _ in range(3):
        e.add_phase(12, 10)
    # Fühler noch nicht gestiegen: Dauer = Totzeit + dT/Rate (42 -> 45.9 bei 10 K/h = 23 min + 12)
    assert abs(e.remaining_min(42.0, 44, 2, 0.0, 42.0) - (12 + 3.9 / 10 * 60 - 2)) < 0.5
    # live: 0.9 K fehlen bei 9 K/h -> 6 min
    assert abs(e.remaining_min(45.0, 44, 25, 9.0, 42.0) - 6.0) < 0.1
    assert e.remaining_min(46.0, 44, 30, 9.0, 42.0) == 0.0


def test_power_learner_ignores_implausible_jumps():
    p = PowerLearner()
    p.add(300, 350)       # zu klein
    p.add(300, 1100)
    assert p.power(500) == 800


def test_boost_rules():
    # reiner WW-Lauf (Pumpe <=30 s nach Verdichter): Ende = Pumpensignal
    assert boost_w(True, True, None, 10, 5, BC, 1300) == 1300
    assert boost_w(True, True, None, 0.5, 5, BC, 1300) == 0          # <= off_lead
    # gemischter Lauf: Verdichter läuft 60 s nach Pumpe-aus weiter
    assert boost_w(True, True, None, 0.5, 180, BC, 1300) == 1300     # 30 s + 60 s Nachlauf > Lead
    bc30 = BoostConfig(off_lead_s=30)
    assert boost_w(True, False, 20, 0, 180, bc30, 1300) == 1300      # noch 40 s > 30
    assert boost_w(True, False, 40, 0, 180, bc30, 1300) == 0         # noch 20 s <= 30
    assert boost_w(True, False, 10, 0, 180, BC, 1300) == 0           # Lead 60 s = Nachlauf: sofort aus
    # Heizlauf ohne WW / Verdichter aus
    assert boost_w(True, False, None, 0, 0, BC, 1300) == 1300
    assert boost_w(False, True, None, 10, 0, BC, 1300) == 0
