import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "zero_control", "app"))
import main  # noqa: E402

TOWERS = [{"name": "Turm 1", "soc_entity": "sensor.t1_total",
           "units": [{"name": "Speicher 1", "soc_entity": "sensor.t1_bat1"},
                     {"name": "Speicher 2", "soc_entity": "sensor.t1_bat2"}]}]


@pytest.fixture
def fresh(monkeypatch):
    monkeypatch.setattr(main, "soc_hist", main.deque(maxlen=4000))
    monkeypatch.setattr(main, "soc_last", {})


def check(towers):
    return main.validate(dict(main.DEFAULTS, storage_towers=towers))["storage_towers"]


def test_towers_validated():
    assert check([]) == []
    assert check(TOWERS) == [dict(TOWERS[0], zero_missing=True, count_entity="")]   # Ergänzung alter Konfigurationen
    for extra in ({"zero_missing": "ja"}, {"count_entity": "kein sensor"}):
        with pytest.raises(ValueError):
            check([dict(TOWERS[0], **extra)])
    assert check([{"name": " T ", "soc_entity": "", "units": TOWERS[0]["units"], "x": 1}])[0]["name"] == "T"
    for bad in ("x", [{"name": "", "soc_entity": "sensor.a", "units": []}],
                [{"name": "T", "soc_entity": "", "units": []}],
                [{"name": "T", "soc_entity": "kein sensor", "units": []}],
                [{"name": "T", "soc_entity": "sensor.a", "units": [{"name": "U", "soc_entity": ""}]}],
                [{"name": "T", "soc_entity": "sensor.a", "units": [{"name": "U", "soc_entity": "sensor.a"}]}]):
        with pytest.raises(ValueError):
            check(bad)


def test_unavailable_keeps_last_valid_value(monkeypatch, fresh):
    values = {"sensor.t1_total": 18.0, "sensor.t1_bat1": 27.0, "sensor.t1_bat2": None}
    monkeypatch.setattr(main, "get_w", lambda e: values[e])
    assert main.sample_soc(TOWERS, 100.0) is True
    assert main.soc_hist[-1][1] == {"sensor.t1_total": [18.0, 0], "sensor.t1_bat1": [27.0, 0],
                                     "sensor.t1_bat2": [None, 1]}                                   # nie gültig
    values.update({"sensor.t1_total": None, "sensor.t1_bat1": float("nan"), "sensor.t1_bat2": 140.0})
    assert main.sample_soc(TOWERS, 105.0) is False
    assert main.soc_hist[-1][1] == {"sensor.t1_total": [18.0, 1], "sensor.t1_bat1": [27.0, 1],
                                     "sensor.t1_bat2": [None, 1]}
    assert main.soc_last["sensor.t1_total"] == [18.0, 100.0]                                       # Zeit des letzten gültigen Werts


def test_last_values_survive_restart(monkeypatch, tmp_path, fresh):
    monkeypatch.setattr(main, "SOC_FILE", str(tmp_path / "soc.json"))
    assert main.load_soc_last() == {}
    main.save_soc_last({"sensor.t1_total": [18.0, 100.0]})
    assert main.load_soc_last() == {"sensor.t1_total": [18.0, 100.0]}


def test_history_contains_soc(monkeypatch, fresh):
    monkeypatch.setattr(main, "load_config", lambda: dict(main.DEFAULTS, storage_towers=TOWERS))
    monkeypatch.setattr(main, "get_w", lambda e: 50.0)
    monkeypatch.setattr(main.time, "time", lambda: 5000.0)
    main.sample_soc(TOWERS, 1000.0)          # älter als eine Stunde -> fällt beim nächsten Takt weg
    main.sample_soc(TOWERS, 5000.0)
    code, h = main.history("/api/history?min=10")
    assert code == 200 and h["towers"] == TOWERS and len(h["soc_pts"]) == 1
    assert h["soc_last"]["sensor.t1_bat2"] == [50.0, 5000.0]


def test_zero_and_missing_battery_count_as_unavailable(monkeypatch, fresh):
    towers = [dict(TOWERS[0], zero_missing=True, count_entity="sensor.cnt")]
    values = {"sensor.t1_total": 18.0, "sensor.t1_bat1": 27.0, "sensor.t1_bat2": 9.0, "sensor.cnt": 2.0}
    monkeypatch.setattr(main, "get_w", lambda e: values[e])
    main.sample_soc(towers, 100.0)
    values.update({"sensor.t1_total": 27.0, "sensor.t1_bat2": 0.0, "sensor.cnt": 1.0})     # wie bei Growatt
    main.sample_soc(towers, 105.0)
    assert main.soc_hist[-1][1] == {"sensor.t1_total": [18.0, 1], "sensor.t1_bat1": [27.0, 0],
                                    "sensor.t1_bat2": [9.0, 1]}
    values["sensor.cnt"] = None                                  # Anzahl unbekannt: Turm-Wert gilt
    main.sample_soc(towers, 110.0)
    assert main.soc_hist[-1][1]["sensor.t1_total"] == [27.0, 0]
    main.sample_soc([dict(towers[0], zero_missing=False, count_entity="")], 115.0)          # Optionen aus
    assert main.soc_hist[-1][1]["sensor.t1_bat2"] == [0.0, 0]


def test_count_changing_during_sample_marks_tower(monkeypatch, fresh):
    towers = [dict(TOWERS[0], count_entity="sensor.cnt")]
    counts = iter([1.0, 2.0])                                    # Batterie kommt während des Lesens zurück
    monkeypatch.setattr(main, "get_w", lambda e: next(counts) if e == "sensor.cnt" else 27.0)
    main.sample_soc(towers, 100.0)
    assert main.soc_hist[-1][1]["sensor.t1_total"] == [None, 1]
