import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "zero_control", "app"))
import main  # noqa: E402


def test_get_runs_reads_attribute(monkeypatch):
    runs = [{"start": "2026-12-16T06:00:00+01:00", "heat_kwh": 1.2}]
    resp = types.SimpleNamespace(status_code=200, ok=True, raise_for_status=lambda: None,
                                 json=lambda: {"attributes": {"runs": runs}})
    monkeypatch.setattr(main.requests, "get", lambda *a, **k: resp)
    assert main.get_runs("sensor.wp_heizkreis_wärme_letzter_lauf") == runs


def test_get_runs_empty_when_not_configured(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("no request expected")
    monkeypatch.setattr(main.requests, "get", boom)
    assert main.get_runs("") == []
