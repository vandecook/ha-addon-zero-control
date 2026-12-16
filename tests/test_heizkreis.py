import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "zero_control", "app"))
from heizkreis import HeizkreisStatus  # noqa: E402


def test_pump_on_means_running_and_off_is_debounced():
    s = HeizkreisStatus()
    assert s.update(0, True) is True
    assert s.update(30, False) is True            # Entprellung läuft noch
    assert s.reason == "läuft (Entprellung)"
    assert s.update(80, False) is True            # erst 50 s ohne Bedingung
    assert s.update(90, False) is False           # 60 s ab erstem Ausfall -> läuft nicht
    assert s.reason == "Pumpe aus"


def test_defrost_and_valve_exclude_running():
    s = HeizkreisStatus()
    assert s.update(0, True, defrost=True) is False and s.reason == "Abtauen"
    assert s.update(0, True, valve_heat=False) is False and s.reason == "Ventil nicht auf Heizen"


def test_unknown_valve_does_not_block():
    s = HeizkreisStatus()
    assert s.update(0, True, valve_heat=None) is True


def test_unknown_pump_keeps_state():
    s = HeizkreisStatus()
    s.update(0, True)
    assert s.update(10, None) is True
