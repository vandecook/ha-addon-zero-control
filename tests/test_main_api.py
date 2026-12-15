import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "zero_control", "app"))
import main  # noqa: E402


def resp(code):
    return types.SimpleNamespace(status_code=code, ok=200 <= code < 300)


def test_401_is_reported_and_cleared_on_success(monkeypatch):
    monkeypatch.setattr(main, "TOKEN", "")
    main._note(resp(401))
    assert "Token fehlt" in main._api["auth_fail"]
    monkeypatch.setattr(main, "TOKEN", "abc")
    main._note(resp(401))
    assert "ungültig" in main._api["auth_fail"]
    main._note(resp(200))
    assert main._api["auth_fail"] is None


def test_404_does_not_count_as_auth_problem():
    main._api["auth_fail"] = None
    main._note(resp(404))
    assert main._api["auth_fail"] is None


def test_publish_errors_are_throttled(monkeypatch, capsys):
    import requests

    def boom(*a, **k):
        raise requests.RequestException("401")
    monkeypatch.setattr(main.requests, "post", boom)
    o = {"ww_out_running": "binary_sensor.x", "ww_out_remaining": "sensor.y"}
    last = {}
    for _ in range(5):
        main.publish_ww(o, {"est_running": True, "est_remaining_min": 3.0}, last)
    assert capsys.readouterr().out.count("nicht veröffentlicht") == 2   # je Entität nur einmal
