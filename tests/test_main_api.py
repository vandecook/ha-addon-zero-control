import os
import sys
import types

import pytest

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


def test_ww_warning_settings_validated():
    out = main.validate(dict(main.DEFAULTS))
    assert out["ww_reduce_pct"] == 75 and out["ww_warn_enabled"] is True
    with pytest.raises(ValueError):
        main.validate(dict(main.DEFAULTS, ww_reduce_pct=120))
    with pytest.raises(ValueError):
        main.validate(dict(main.DEFAULTS, ww_warn_enabled="ja"))


def test_negative_target_feed_in_allowed():
    assert main.validate(dict(main.DEFAULTS, target_feed_in_w=-50))["target_feed_in_w"] == -50
    with pytest.raises(ValueError):
        main.validate(dict(main.DEFAULTS, target_feed_in_w=-1500))


def test_ww_announced_only_for_fresh_estimate_within_lead(monkeypatch):
    o = dict(main.DEFAULTS)
    st = {}
    monkeypatch.setitem(main.ww_status, "ts", 1000.0)
    monkeypatch.setitem(main.ww_status, "est_running", True)
    monkeypatch.setitem(main.ww_status, "est_remaining_min", 0.5)      # 30 s
    assert main.ww_announced(o, 1001.0, st)
    monkeypatch.setitem(main.ww_status, "est_remaining_min", 2.0)      # 120 s > 60 s Vorlauf
    assert not main.ww_announced(o, 1002.0, st)
    monkeypatch.setitem(main.ww_status, "est_remaining_min", 0.5)
    assert not main.ww_announced(o, 2000.0, st)                        # Schätzung veraltet
    assert not main.ww_announced(dict(o, ww_warn_enabled=False), 1001.0, st)



def test_ww_announced_lead_extended_by_learned_bias(monkeypatch):
    o = dict(main.DEFAULTS)                                            # 60 s Vorlauf
    monkeypatch.setitem(main.ww_status, "ts", 1000.0)
    monkeypatch.setitem(main.ww_status, "est_running", True)
    monkeypatch.setitem(main.ww_status, "est_remaining_min", 1.4)      # 84 s
    monkeypatch.setitem(main.ww_status, "learned", {})
    assert not main.ww_announced(o, 1001.0, {})
    monkeypatch.setitem(main.ww_status, "learned", {"warn_bias_s": 30})
    assert main.ww_announced(o, 1001.0, {})

def test_ww_announced_gives_up_after_max_duration(monkeypatch):
    o = dict(main.DEFAULTS, ww_warn_max_s=120)
    st = {}
    monkeypatch.setitem(main.ww_status, "est_running", True)
    monkeypatch.setitem(main.ww_status, "est_remaining_min", 0.2)
    for t, exp in ((0, True), (100, True), (130, False)):
        monkeypatch.setitem(main.ww_status, "ts", float(t))
        assert main.ww_announced(o, float(t), st) is exp


def test_ww_phase_endpoint():
    from ww_observer import WWObserver
    o = WWObserver(history={"phases": [{"start": 100, "dur_min": 20, "klass": "WW-only", "pred_err_s": {},
                                        "curve": {"T": [[0, 42.0]]}, "_end": 5}]})
    main.ww_obs["obs"] = None
    assert main.ww_phase("/api/ww_phase?start=100")[0] == 404
    main.ww_obs["obs"] = o
    code, body = main.ww_phase("/x/api/ww_phase?start=100")
    assert code == 200 and body["curve"]["T"] == [[0, 42.0]] and "_end" not in body
    assert main.ww_phase("/api/ww_phase?start=7")[0] == 404
    assert main.ww_phase("/api/ww_phase")[0] == 400
    main.ww_obs["obs"] = None


def test_history_keeps_last_hour_and_filters_by_minutes(monkeypatch):
    monkeypatch.setattr(main, "reg_hist", main.deque(maxlen=4000))
    monkeypatch.setitem(main.ww_status, "power_w", 1300.4)
    for t in range(0, 4000, 5):
        main.record_hist(float(t), 10.2, 900, 850, 200, 1040.6, main.HIST_FLAG_WARN if t == 3995 else 0, 510.4, 500.2)
    assert main.reg_hist[0][0] >= 4000 - 5 - main.HIST_S
    assert main.reg_hist[-1] == [3995.0, 10, 900, 850, 200, 1041, 1300, main.HIST_FLAG_WARN, 510, 500]
    monkeypatch.setattr(main.time, "time", lambda: 4000.0)
    code, h = main.history("/api/history?min=10")
    assert code == 200 and len(h["pts"]) == 120 and len(h["cols"]) == len(h["pts"][0]) and h["grid_limit_w"] == main.DEFAULTS["grid_limit_w"]
    assert h["ceiling_w"] == min(main.DEFAULTS["target_feed_in_w"],
                                 main.DEFAULTS["grid_limit_w"] - main.DEFAULTS["safety_margin_w"])
    assert main.history("/api/history?min=abc")[0] == 400
    assert main.history("/api/history?min=999")[1]["min"] == 60


def test_inverter_online_optional(monkeypatch):
    assert main.inverter_online(dict(main.DEFAULTS)) is True                     # leer = immer senden
    o = dict(main.DEFAULTS, inverter_online_entity="binary_sensor.hms_1600_reachable")
    for st, exp in (("on", True), ("off", False), ("unavailable", False), ("?", False)):
        monkeypatch.setattr(main, "get_state", lambda e, st=st: st)
        assert main.inverter_online(o) is exp
    assert main.validate(o)["inverter_online_entity"] == "binary_sensor.hms_1600_reachable"
    with pytest.raises(ValueError, match="'kein entity'"):
        main.validate(dict(o, inverter_online_entity="kein entity"))


def test_should_send_only_online_and_resends_after_reconnect():
    assert main.should_send(500, 400.0, True, False)
    assert not main.should_send(500, 400.0, False, False)       # offline: nicht senden
    assert not main.should_send(400, 400.0, True, False)        # unverändert
    assert main.should_send(400, 400.0, True, True)             # wieder online: neu senden


def run_loop(monkeypatch, ticks, fail_sends=()):
    """control_loop taktweise (5 s) laufen lassen; ticks = [(online, AMIS In, AMIS Out)].
    Liefert (je Takt gesendete Werte, je Takt angezeigtes Limit). fail_sends = Nummern scheiternder Sendeversuche."""
    clock, i, attempts = [1000.0], [0], [0]
    sent, shown = [[] for _ in ticks], []
    o = dict(main.DEFAULTS, dry_run=False, inverter_online_entity="binary_sensor.wr", inverter_min_w=100,
             ww_warn_enabled=False, sensors_observed_loads=[], sensors_observed_states=[])

    def get_w(e):
        on, gin, gout = ticks[i[0]]
        return {o["sensor_grid_in"]: gin, o["sensor_grid_out"]: gout}.get(e, 0.0)

    def set_limit(_, w):
        attempts[0] += 1
        if attempts[0] in fail_sends:
            raise main.requests.RequestException("weg")
        sent[i[0]].append(w)

    def sleep(s):
        shown.append(main.status["limit_w"])
        clock[0] += s
        i[0] += 1
        if i[0] == len(ticks):
            raise StopIteration

    monkeypatch.setattr(main, "load_config", lambda: o)
    monkeypatch.setattr(main, "get_w", get_w)
    monkeypatch.setattr(main, "get_state", lambda e: "on" if ticks[i[0]][0] else "off")
    monkeypatch.setattr(main, "set_limit", set_limit)
    monkeypatch.setattr(main, "status", {})
    monkeypatch.setattr(main, "reg_hist", main.deque(maxlen=4000))
    monkeypatch.setattr(main, "time", types.SimpleNamespace(time=lambda: clock[0], sleep=sleep))
    with pytest.raises(StopIteration):
        main.control_loop()
    return sent, shown


def test_offline_limit_is_calculated_but_not_sent(monkeypatch):
    sent, shown = run_loop(monkeypatch, [(False, 600, 0)] * 12 + [(False, 250, 0)])
    assert not any(sent)
    assert shown[-2] == 600 and shown[-1] == 250            # folgt der Last, auch nach unten
    assert "250 W nicht gesendet (WR offline)" in main.status["msg"]


def test_reconnect_sends_minimum_immediately_then_ramps(monkeypatch):
    sent, shown = run_loop(monkeypatch, [(False, 600, 0)] * 12 + [(True, 600, 0)] * 3)
    assert sent[12:] == [[100], [], [300]] and shown[12] == 100


def test_reconnect_minimum_is_retried_after_send_error(monkeypatch):
    sent, _ = run_loop(monkeypatch, [(False, 600, 0)] * 12 + [(True, 600, 0)] * 2, fail_sends=(1,))
    assert sent[12:] == [[], [100]]


def test_reconnect_minimum_with_missing_amis(monkeypatch):
    sent, _ = run_loop(monkeypatch, [(False, None, None)] + [(True, None, None)] * 3, fail_sends=(1,))
    assert sent == [[], [], [100], []]
