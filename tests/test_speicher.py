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
    assert check(TOWERS) == TOWERS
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
    assert main.soc_hist[-1][1] == {"sensor.t1_total": [18.0, 0], "sensor.t1_bat1": [27.0, 0]}   # bat2 nie gültig
    values.update({"sensor.t1_total": None, "sensor.t1_bat1": float("nan"), "sensor.t1_bat2": 140.0})
    assert main.sample_soc(TOWERS, 105.0) is False
    assert main.soc_hist[-1][1] == {"sensor.t1_total": [18.0, 1], "sensor.t1_bat1": [27.0, 1]}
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
