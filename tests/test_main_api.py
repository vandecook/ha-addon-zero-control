import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "zero_control", "app"))
import main  # noqa: E402


def resp(code):
    return types.SimpleNamespace(status_code=code, ok=200 <= code < 300, raise_for_status=lambda: None)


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


def collect(monkeypatch):
    calls = []

    def post(url, headers=None, timeout=None, json=None):
        calls.append(json)
        return resp(200)
    monkeypatch.setattr(main.requests, "post", post)
    return calls


def test_discovery_puts_entities_into_one_device(monkeypatch):
    import json as j
    calls = collect(monkeypatch)
    main.publish_ww({}, {"est_running": True, "est_remaining_min": 12.34}, {})
    disc = [c for c in calls if c["topic"].startswith("homeassistant/")]
    assert len(disc) == 2 and all(c["retain"] for c in calls)
    pl = [j.loads(c["payload"]) for c in disc]
    assert {p["device"]["identifiers"][0] for p in pl} == {"zero_control"}
    assert {p["device"]["name"] for p in pl} == {"ZeroExporterPlus"}
    assert {p["unique_id"] for p in pl} == {"zero_control_ww_laeuft", "zero_control_ww_restzeit"}
    states = {c["topic"]: c["payload"] for c in calls if c["topic"].startswith("zero_control/ww/") and "avail" not in c["topic"]}
    assert states == {"zero_control/ww/laeuft": "ON", "zero_control/ww/restzeit": "12"}


def test_states_only_published_on_change_and_discovery_hourly(monkeypatch):
    calls = collect(monkeypatch)
    last = {}
    main.publish_ww({}, {"est_running": True, "est_remaining_min": 5.0}, last)
    n = len(calls)
    main.publish_ww({}, {"est_running": True, "est_remaining_min": 5.0}, last)
    assert len(calls) == n                                   # nichts geändert
    main.publish_ww({}, {"est_running": False, "est_remaining_min": 0.0}, last)
    assert [c["payload"] for c in calls[n:]] == ["OFF", "0"]
    assert all("." not in c["payload"] for c in calls if c["topic"].endswith("restzeit"))   # ganze Minuten
    last["_disc_ts"] -= 3700                                  # Stunde vorbei -> Discovery + Zustände erneut
    m = len(calls)
    main.publish_ww({}, {"est_running": False, "est_remaining_min": 0.0}, last)
    assert any(c["topic"].startswith("homeassistant/") for c in calls[m:])


def test_publish_errors_are_throttled(monkeypatch, capsys):
    import requests

    def boom(*a, **k):
        raise requests.RequestException("401")
    monkeypatch.setattr(main.requests, "post", boom)
    last = {}
    for _ in range(5):
        main.publish_ww({}, {"est_running": True, "est_remaining_min": 3.0}, last)
    out = capsys.readouterr().out
    assert out.count("nicht veröffentlicht") <= 5 and out.count("nicht veröffentlicht") >= 2
    assert out.count("zero_control/ww/laeuft nicht") == 1    # je Topic nur einmal


def test_energy_counter_entities_are_optional():
    cfg = dict(main.DEFAULTS, ww_entity_heat="", ww_entity_el="")
    out = main.validate(cfg)
    assert out["ww_entity_heat"] == "" and out["ww_entity_el"] == ""
    try:
        main.validate(dict(main.DEFAULTS, ww_entity_heat="kein sensor"))
    except ValueError as e:
        assert "ww_entity_heat" in str(e)
    else:
        raise AssertionError("ungültige Entity-ID muss abgelehnt werden")
