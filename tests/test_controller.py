import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "zero_control", "app"))
from controller import Config, Measurements, decide, house_load, limit_in_force  # noqa: E402

CFG = Config(target_feed_in_w=750, ramp_up_w_per_step=100, ramp_up_delay_s=30)  # altes Verhalten
ZERO = Config(ramp_up_delay_s=0)


def test_house_load_balance():
    # WR 900 W, Netz-Out 300 W -> Last 600 W
    assert house_load(Measurements(300, 0, 900)) == 600
    # WR 0, Bezug 561 W -> Last 561 W
    assert house_load(Measurements(0, 561, 0)) == 561


def test_limit_follows_load():
    # Last 600 W -> erlaubt 750 + 600 = 1350 W
    d = decide(Measurements(300, 0, 900), CFG, 900, 999)
    assert d.limit_w == 1000  # Rampe +100


def test_down_is_immediate():
    # Last sinkt auf 100 W -> Ziel 850 W, sofort runter
    d = decide(Measurements(0, 0, 100), CFG, 1300, 0)
    assert d.limit_w == 850


def test_up_delay():
    d = decide(Measurements(300, 0, 900), CFG, 900, 5)
    assert d.limit_w == 900


def test_emergency_brake():
    d = decide(Measurements(900, 0, 1500), CFG, 1500, 0)
    assert d.limit_w <= 1500 - (900 - 750)


def test_emergency_brake_uses_out_not_net():
    # Out 1217 W auf einer Phase, gleichzeitig 1286 W Bezug: Saldo +69 W, Out aber über der Grenze -> Notbremse
    d = decide(Measurements(1217, 1286, 1071, 25), ZERO, 1466, 999)
    assert d.reason.startswith("NOTBREMSE") and d.limit_w == 1071 + 750 - 1217
    # Auch der Saldo über 800 W: zusätzlich um die Überschreitung unter das letzte Limit
    d = decide(Measurements(1286, 81, 1508, 26), ZERO, 1600, 999)
    assert d.reason.startswith("NOTBREMSE") and d.limit_w <= 1600 - (1205 - 0)


def test_limit_capped_by_amis_out_with_import_on_other_phases():
    # 23.12. 10:23: Out 215 W, Bezug 856 W, WR 756 W bei Limit 1474 W. Fährt der WR hoch, darf Out nur bis 750 W steigen
    d = decide(Measurements(215, 856, 756, 89), ZERO, 1474, 999)
    assert d.limit_w == 756 + 750 - 215 and "AMIS Out" in d.reason
    # Rampe nach oben endet ebenfalls dort
    assert decide(Measurements(700, 1300, 900), ZERO, 900, 999).limit_w == 950


def test_grid_w_is_import_positive():
    # 300 W Einspeisung -> Saldo -300 W; 200 W Bezug -> Saldo +200 W
    assert decide(Measurements(300, 0, 900), ZERO, 900, 999).grid_w == -300
    assert decide(Measurements(0, 200, 300), ZERO, 300, 999).grid_w == 200


def test_clamped_to_min():
    d = decide(Measurements(0, 0, 0), Config(grid_limit_w=0, safety_margin_w=0), 500, 99)
    assert d.limit_w == 100


def test_zero_feed_in_follows_load():
    # Last 600 W, WR 600 W, Einspeisung 0 -> Ziel = Last = 600 (kein Anstieg nötig)
    assert decide(Measurements(0, 0, 600), ZERO, 600, 99).limit_w == 600


def test_zero_feed_in_cuts_when_feeding():
    # WR 500 W, Einspeisung 200 W -> Last 300 W -> sofort auf 300 W
    assert decide(Measurements(200, 0, 500), ZERO, 500, 0).limit_w == 300


def test_zero_feed_in_raises_on_import():
    # WR bei Limit 300 W, Bezug 200 W -> Last 500 W -> rauf (Rampe max 200)
    assert decide(Measurements(0, 200, 300), ZERO, 300, 99).limit_w == 500


def test_target_capped_below_hard_limit():
    c = Config(target_feed_in_w=2000, grid_limit_w=800, safety_margin_w=50)
    assert decide(Measurements(0, 0, 0), c, 100, 99).limit_w <= 100 + c.ramp_up_w_per_step
    d = decide(Measurements(0, 0, 600), Config(target_feed_in_w=2000, ramp_up_delay_s=0, ramp_up_w_per_step=5000), 600, 99)
    assert d.limit_w == 600 + 750


def test_uncontrolled_inverter_is_subtracted():
    # HMS-400 liefert 400 W, Last 600 W, keine Einspeisung -> HMS-1600 darf nur 200 W
    m = Measurements(0, 0, 200, uncontrolled_ac_w=400)
    assert house_load(m) == 600
    assert decide(m, ZERO, 500, 0).limit_w == 200


def test_announced_wp_stop_cuts_weighted_share():
    # Last 1500 W (davon WP 1300 W), WR deckt sie, keine Einspeisung; WP-Abschaltung angekündigt
    m = Measurements(0, 0, 1500, announced_drop_w=1300)
    d = decide(m, Config(ww_reduce_pct=75), 1500, 0)
    assert d.limit_w == 1500 - 0.75 * 1300
    assert "angekündigt" in d.reason
    assert decide(m, Config(ww_reduce_pct=100), 1500, 0).limit_w == 200
    assert decide(m, Config(ww_reduce_pct=0), 1500, 99).limit_w == 1500


def test_announced_wp_stop_blocks_ramp_up():
    # Bezug 400 W würde anheben, aber die WP schaltet gleich ab: Limit halten
    m = Measurements(0, 400, 600, announced_drop_w=100)
    d = decide(m, Config(ww_reduce_pct=75, ramp_up_delay_s=0), 600, 99)
    assert d.limit_w == 600
    assert d.reason.startswith("halten")


def test_limit_never_allows_out_above_hard_limit():
    import random
    rnd = random.Random(1)
    for _ in range(5000):
        c = Config(target_feed_in_w=rnd.choice([0, 300, 700]), ramp_up_delay_s=0, deadband_w=rnd.choice([0, 10]),
                   ramp_up_w_per_step=rnd.choice([50, 200, 1000]))
        inv, out = rnd.uniform(0, 1600), rnd.uniform(0, 1300)
        m = Measurements(out, rnd.uniform(0, 1500), inv, rnd.uniform(0, 400))
        new = decide(m, c, rnd.uniform(100, 1600), 99).limit_w
        if new > c.inverter_min_w:  # Worst Case: der WR springt sofort auf das Limit, Out steigt um die volle Mehrleistung
            assert out + (new - inv) <= c.grid_limit_w - c.safety_margin_w + c.deadband_w + 1e-6


def test_cap_uses_limit_in_force_when_inverter_reading_is_stale():
    # 29.12.2026 11:47:24: WR-Messung noch 1472 W, bei Out 705 W wirkten aber schon 1318 W
    m = dict(grid_out_w=705, grid_in_w=880, inverter_ac_w=1472)
    c = Config(ramp_up_delay_s=0, ramp_up_w_per_step=1000)
    assert decide(Measurements(**m), c, 1318, 99).limit_w == 1517
    assert decide(Measurements(**m, limit_in_force_w=1318), c, 1318, 99).limit_w == 1363
    # WR liefert weniger als das Limit (Wolke): die WR-Messung bleibt maßgeblich
    m["inverter_ac_w"] = 1000
    assert decide(Measurements(**m, limit_in_force_w=1318), c, 900, 99).limit_w == 1045


def test_limit_in_force_never_loosens_the_cap():
    import random
    rnd = random.Random(2)
    for _ in range(5000):
        a = (rnd.uniform(0, 1300), rnd.uniform(0, 1500), rnd.uniform(0, 1600), rnd.uniform(0, 400))
        prev, c = rnd.uniform(100, 1600), Config(ramp_up_delay_s=0, deadband_w=0)
        assert (decide(Measurements(*a, limit_in_force_w=rnd.uniform(100, 1600)), c, prev, 99).limit_w
                <= decide(Measurements(*a), c, prev, 99).limit_w)


def test_limit_in_force_takes_smallest_possible_limit():
    sent = [(0, 1500), (10, 900), (13, 1200), (16, 1400)]
    assert limit_in_force([], 20) is None
    assert limit_in_force(sent, 1) is None          # noch nichts wirksam
    assert limit_in_force(sent, 10) == 1500         # 900 W eben erst gesendet
    assert limit_in_force(sent, 11.5) == 900
    assert limit_in_force(sent, 17) == 900          # 1200 W wirkt vielleicht noch nicht
    assert limit_in_force(sent, 18) == 1200         # 900 W ist sicher abgelöst
    assert limit_in_force(sent, 100) == 1400


def test_negative_target_keeps_grid_import():
    # Ziel -50 W: Last 600 W (WR 600, Saldo 0) -> Limit 550 W, sofort runter
    c = Config(target_feed_in_w=-50, ramp_up_delay_s=0)
    d = decide(Measurements(0, 0, 600), c, 600, 999)
    assert d.limit_w == 550 and d.reason.startswith("runter")
    # ungeregelter WR wird abgezogen
    assert decide(Measurements(0, 0, 500, 100), c, 900, 999).limit_w == 450


def test_deadband_holds_small_changes():
    c = Config(ramp_up_delay_s=0, deadband_w=10)
    for load in (590, 610):                       # bis 10 W Abweichung: nichts ändern
        d = decide(Measurements(0, 0, load), c, 600, 99)
        assert d.limit_w == 600 and d.reason == "halten (Totband)"
    assert decide(Measurements(0, 0, 589), c, 600, 99).limit_w == 589
    assert decide(Measurements(0, 0, 611), c, 600, 99).limit_w == 611


def test_deadband_zero_sends_every_change():
    c = Config(ramp_up_delay_s=0, deadband_w=0)
    assert decide(Measurements(0, 0, 599), c, 600, 99).limit_w == 599
    assert decide(Measurements(0, 0, 600), c, 600, 99).reason == "unverändert"


def test_deadband_does_not_block_emergency_brake():
    # 805 W Einspeisung: Überschreitung der harten Grenze wird trotz großem Totband sofort gesenkt
    c = Config(target_feed_in_w=750, deadband_w=100)
    d = decide(Measurements(805, 0, 1500), c, 1500, 0)
    assert d.reason.startswith("NOTBREMSE") and d.limit_w < 1500
