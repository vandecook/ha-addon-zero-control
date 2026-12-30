import json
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


def _announce(monkeypatch, st, t, run, rem, comp, o=dict(main.DEFAULTS, ww_warn_max_s=120)):
    for k, v in dict(ts=float(t), est_running=run, est_remaining_min=rem, comp_on=comp).items():
        monkeypatch.setitem(main.ww_status, k, v)
    return main.ww_announced(o, float(t), st)


def test_ww_announced_holds_until_compressor_stops(monkeypatch):
    st = {}
    assert _announce(monkeypatch, st, 0, True, 0.8, True)
    assert _announce(monkeypatch, st, 50, False, 0.0, True)             # Prognose abgelaufen, WP läuft noch
    assert _announce(monkeypatch, st, 70, False, 0.0, True)
    assert not _announce(monkeypatch, st, 75, False, 0.0, False)        # WP aus
    assert not _announce(monkeypatch, st, 80, False, 0.0, True)         # neuer Heizlauf löst nichts aus


def test_ww_announced_hold_is_limited_and_needs_a_trigger(monkeypatch):
    assert not _announce(monkeypatch, {}, 0, False, 0.0, True)          # nie angekündigt
    st = {}
    assert _announce(monkeypatch, st, 0, True, 0.8, True)
    assert _announce(monkeypatch, st, 110, False, 0.0, True)
    assert not _announce(monkeypatch, st, 130, False, 0.0, True)        # Absenkung längstens
    assert not _announce(monkeypatch, st, 500, False, 0.0, True)        # und kein erneutes Auslösen
    assert not _announce(monkeypatch, st, 900, True, 20.0, True)        # nächste Phase
    assert _announce(monkeypatch, st, 2000, True, 0.8, True)


def test_ww_announced_is_withdrawn_when_remaining_grows(monkeypatch):
    st = {}
    assert _announce(monkeypatch, st, 0, True, 0.8, True)
    assert not _announce(monkeypatch, st, 10, True, 3.0, True)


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


def run_loop(monkeypatch, ticks, fail_sends=(), opts=None, age=None):
    """control_loop taktweise (5 s) laufen lassen; ticks = [(online, AMIS In, AMIS Out)].
    Liefert (je Takt gesendete Werte, je Takt angezeigtes Limit). fail_sends = Nummern scheiternder Sendeversuche,
    opts = Takt -> abweichende Einstellungen, age = Takt -> Alter der Meldungen (In, Out) in s."""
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

    def get_w_ts(e):
        ages = age(i[0]) if age else (0, 0)
        return get_w(e), clock[0] - ages[0 if e == o["sensor_grid_in"] else 1]

    monkeypatch.setattr(main, "load_config", lambda: dict(o, **(opts(i[0]) if opts else {})))
    monkeypatch.setattr(main, "get_w", get_w)
    monkeypatch.setattr(main, "get_w_ts", get_w_ts)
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


def test_emergency_brake_sends_even_at_minimum(monkeypatch):
    # Limit rechnerisch am Minimum, der WR speist trotzdem 1400 W ein: in jedem Takt senden
    sent, _ = run_loop(monkeypatch, [(True, 0, 0)] + [(True, 0, 1400)] * 3)
    assert sent == [[100]] * 4
    assert main.status["msg"].startswith("NOTBREMSE")


def test_limit_is_repeated_without_restarting_ramp_delay(monkeypatch):
    sent, _ = run_loop(monkeypatch, [(True, 100, 0)] * 26, opts=lambda n: {"limit_resend_s": 60})
    assert [n for n, x in enumerate(sent) if x] == [0, 12, 24]      # alle 60 s
    sent, _ = run_loop(monkeypatch, [(True, 100, 0)] * 26, opts=lambda n: {"limit_resend_s": 0})
    assert [n for n, x in enumerate(sent) if x] == [0]
    # Wiederholung in jedem Takt: die Rampe (10 s Verzögerung) läuft trotzdem weiter
    sent, _ = run_loop(monkeypatch, [(True, 900, 0)] * 5, opts=lambda n: {"limit_resend_s": 5})
    assert sent == [[100], [100], [300], [300], [500]]


def test_switch_from_dry_run_to_live_sends_minimum(monkeypatch):
    sent, shown = run_loop(monkeypatch, [(True, 300, 0)] * 8, opts=lambda n: {"dry_run": n < 6})
    assert shown[5] == 300 and sent == [[]] * 6 + [[100], []]


def test_limit_in_force_reaches_the_cap_only_for_sent_limits(monkeypatch):
    seen, real = [], main.decide
    monkeypatch.setattr(main, "decide", lambda m, *a: seen.append(m.limit_in_force_w) or real(m, *a))
    up = [(True, 900, 0)] * 6
    run_loop(monkeypatch, up)                               # sendet 100, -, 300, -, 500, -
    assert seen == [None, 100, 100, 300, 300, 500]
    seen.clear()
    run_loop(monkeypatch, up, age=lambda n: (5, 600))       # In 5 s alt, Out steht: jüngste Meldung zählt
    assert seen == [None, None, 100, 100, 300, 300]
    seen.clear()
    run_loop(monkeypatch, up, opts=lambda n: {"dry_run": True})
    assert seen == [None] * 6                               # Dry-Run: der WR kennt diese Werte nicht
    seen.clear()
    run_loop(monkeypatch, up[:3] + [(False, 900, 0)] + up[:2])
    assert seen == [None, 100, 100, None, None, 100]        # nach WR-Ausfall neu beginnen


def test_changed_topic_sends_minimum(monkeypatch):
    sent, _ = run_loop(monkeypatch, [(True, 300, 0)] * 8, opts=lambda n: {"mqtt_topic": "a" if n < 6 else "b"})
    assert sent[6] == [100]


def test_stale_amis_triggers_failsafe(monkeypatch):
    sent, shown = run_loop(monkeypatch, [(True, 1000, 0)] * 6, age=lambda n: (0, 0) if n < 5 else (130, 500))
    assert shown[4] > 100 and sent[5] == [100]
    assert "nichts Neues" in main.status["msg"]


def test_one_constant_amis_sensor_is_not_stale(monkeypatch):
    # Out steht seit Stunden auf 0 W, In meldet laufend
    _, shown = run_loop(monkeypatch, [(True, 1000, 0)] * 6, age=lambda n: (3, 60000))
    assert shown[-1] > 100
    _, shown = run_loop(monkeypatch, [(True, 1000, 0)] * 6, age=lambda n: (900, 900), opts=lambda n: {"amis_max_age_s": 0})
    assert shown[-1] > 100


def test_failsafe_is_sent_on_entry_and_repeated(monkeypatch):
    sent, _ = run_loop(monkeypatch, [(True, 0, 0)] * 2 + [(True, None, None)] * 14)
    assert [n for n, x in enumerate(sent) if x] == [0, 2, 14]


def test_unexpected_error_keeps_loop_alive(monkeypatch, capsys):
    real, n = main.decide, [0]

    def decide(*a):
        n[0] += 1
        if n[0] == 4:
            raise ValueError("kaputt")
        return real(*a)
    monkeypatch.setattr(main, "decide", decide)
    sent, shown = run_loop(monkeypatch, [(True, 600, 0)] * 6)
    assert sent[3] == [100] and shown[3] == 100          # Fail-safe
    assert sent[5] == [300]                              # danach normal weiter
    assert "kaputt" in capsys.readouterr().out


def test_get_w_ts_reads_timestamp_and_rejects_nan(monkeypatch):
    def state(**j):
        return lambda *a, **k: types.SimpleNamespace(status_code=200, ok=True, raise_for_status=lambda: None, json=lambda: j)
    monkeypatch.setattr(main.requests, "get", state(state="5.5", last_updated="1970-01-01T00:00:10+00:00",
                                                    last_reported="1970-01-01T01:00:20+01:00"))
    assert main.get_w_ts("sensor.x") == (5.5, 20.0) and main.get_w("sensor.x") == 5.5
    for bad in ("nan", "inf", "unavailable"):
        monkeypatch.setattr(main.requests, "get", state(state=bad, last_updated="1970-01-01T00:00:10+00:00"))
        assert main.get_w("sensor.x") is None


def test_stop_sends_minimum_and_blocks_later_sends(monkeypatch):
    calls = collect(monkeypatch)
    monkeypatch.setattr(main, "_stopping", main.threading.Event())
    monkeypatch.setattr(main, "status", {"inverter_online": True})
    o = dict(main.DEFAULTS, dry_run=False, mqtt_topic="t")
    monkeypatch.setattr(main, "load_config", lambda: o)
    main.set_limit(o, 900)
    main.stop_limit()
    main.set_limit(o, 1200)                              # Regelthread läuft noch: darf nichts mehr senden
    assert [c["payload"] for c in calls] == ["900", "100"]
    for cfg, st in ((dict(o, dry_run=True), True), (o, False)):
        monkeypatch.setattr(main, "load_config", lambda cfg=cfg: cfg)
        monkeypatch.setattr(main, "status", {"inverter_online": st})
        main.stop_limit()
    assert len(calls) == 2                               # Dry-Run oder WR offline: nichts senden


def test_live_mode_needs_topic_and_default_is_not_dpl():
    assert "power_limiter" not in main.DEFAULTS["limit_entity"]
    main.validate(dict(main.DEFAULTS))                   # Dry-Run ohne Topic ist erlaubt
    with pytest.raises(ValueError, match="MQTT-Topic"):
        main.validate(dict(main.DEFAULTS, dry_run=False))
    main.validate(dict(main.DEFAULTS, dry_run=False, limit_mode="entity"))
    main.validate(dict(main.DEFAULTS, dry_run=False, mqtt_topic="solar/1/cmd/limit_nonpersistent_absolute"))


def test_ww_history_is_saved_beyond_max_phases_and_after_tail(monkeypatch):
    """ww_loop mit vollem Verlauf (100 Phasen): neue Phase und ihr Nachlauf müssen gespeichert werden."""
    old = [{"start": n, "klass": "gemischt", "dur_min": 30} for n in range(100)]
    clock, saves = [1e6], []
    # Pumpe 10 min an, danach 60 s Nachlauf des Verdichters, dann aus
    pump = lambda: clock[0] < 1e6 + 600
    power = lambda: 1200.0 if clock[0] < 1e6 + 660 else 50.0
    o = dict(main.DEFAULTS, ww_publish=False, ww_entities_power=["sensor.p"])

    def sleep(s):
        clock[0] += s
        if clock[0] > 1e6 + 800:
            raise StopIteration

    monkeypatch.setattr(main, "load_config", lambda: o)
    monkeypatch.setattr(main, "_load_ww_history", lambda: {"phases": old})
    monkeypatch.setattr(main, "_save_ww_history", lambda obs: saves.append(obs.history()["phases"]))
    monkeypatch.setattr(main, "get_w", lambda e: {"sensor.p": power(), o["ww_entity_temp"]: 45.0, o["ww_entity_soll"]: 47.0}.get(e))
    monkeypatch.setattr(main, "_bin", lambda e: pump() if e == o["ww_entity_pump"] else True)
    monkeypatch.setattr(main, "ww_status", {})
    monkeypatch.setattr(main, "ww_obs", {"obs": None})
    monkeypatch.setattr(main, "time", types.SimpleNamespace(time=lambda: clock[0], sleep=sleep))
    with pytest.raises(StopIteration):
        main.ww_loop()
    assert len(saves) == 2 and all(len(p) == 100 for p in saves)
    assert saves[0][-1]["start"] == 1000000 and saves[0][-1]["tail_s"] is None
    assert saves[1][-1]["tail_s"] == 60 and "warn_lead_s" in saves[1][-1]
    assert not any(k.startswith("_") for p in saves for k in p[-1])


def test_version_comes_from_config_yaml_and_is_in_the_image():
    root = os.path.join(os.path.dirname(__file__), "..", "zero_control")
    with open(os.path.join(root, "config.yaml"), encoding="utf-8") as f:
        assert f'version: "{main.VERSION}"' in f.read() and main.VERSION
    with open(os.path.join(root, "Dockerfile"), encoding="utf-8") as f:
        assert "COPY config.yaml /app/config.yaml" in f.read()


def test_status_has_amis_values_and_limit(monkeypatch):
    run_loop(monkeypatch, [(True, 870, 850)] * 2)
    assert (main.status["grid_in_w"], main.status["grid_out_w"], main.status["grid_limit_w"]) == (870, 850, 800)
    run_loop(monkeypatch, [(True, 870, 850), (True, None, 850)])           # Ausfall: keine alten Werte zeigen
    assert main.status["grid_in_w"] is None and main.status["grid_w"] is None and main.status["house_load_w"] is None


# ---------------------------------------------------------------- Quelle der WW-Hysterese
def test_hysteresis_source_validated():
    ok = main.validate(dict(main.DEFAULTS, ww_hyst_mode="manual", ww_hyst_k=2.5, ww_entity_hyst=""))
    assert (ok["ww_hyst_mode"], ok["ww_hyst_k"]) == ("manual", 2.5)
    assert main.validate(dict(main.DEFAULTS, ww_hyst_mode="entity", ww_entity_hyst="number.p32"))
    for bad in ({"ww_hyst_mode": "auto"}, {"ww_hyst_mode": "entity", "ww_entity_hyst": ""},
                {"ww_hyst_mode": "entity", "ww_entity_hyst": "P32"}, {"ww_hyst_mode": "manual", "ww_hyst_k": 0.4},
                {"ww_hyst_mode": "manual", "ww_hyst_k": 11}, {"ww_hyst_mode": "manual", "ww_hyst_k": "3"}):
        with pytest.raises(ValueError):
            main.validate(dict(main.DEFAULTS, **bad))


def test_hysteresis_from_entity_reports_problems(monkeypatch):
    o = dict(main.DEFAULTS, ww_hyst_mode="entity", ww_entity_hyst="number.p32")
    for value, k, problem in ((3.0, 3.0, None), (None, None, "nicht lesbar"), (99.0, None, "99 K")):
        monkeypatch.setattr(main, "get_w", lambda e, v=value: v)
        got = main.ww_hysteresis(o)
        assert got[0] == k and (problem in got[1] if problem else got[1] is None)


def _ww_ticks(monkeypatch, tmp_path, ticks):
    """ww_loop mit einem (Einstellungen, Wert der Hysterese-Entität) je Takt; liefert (Status je Takt, gelesene Entitäten)."""
    monkeypatch.setattr(main, "WW_FILE", str(tmp_path / "ww.json"))
    monkeypatch.setattr(main, "ww_status", {})
    monkeypatch.setattr(main, "ww_obs", {"obs": None})
    i, out, reads, clock = [0], [], [], [1000.0]

    def get_w(e):
        reads.append(e)
        return ticks[i[0]][1] if e == "number.p32" else 44.0

    def sleep(_):
        out.append(dict(main.ww_status))
        i[0] += 1
        clock[0] += 5
        if i[0] == len(ticks):
            raise SystemExit
    monkeypatch.setattr(main, "load_config", lambda: dict(main.DEFAULTS, ww_publish=False, ww_entity_hyst="number.p32",
                                                          **ticks[i[0]][0]))
    monkeypatch.setattr(main, "get_w", get_w)
    monkeypatch.setattr(main, "get_state", lambda e: "off")
    monkeypatch.setattr(main, "time", types.SimpleNamespace(time=lambda: clock[0], sleep=sleep))
    with pytest.raises(SystemExit):
        main.ww_loop()
    return out, reads


def test_manual_hysteresis_never_reads_the_entity(monkeypatch, tmp_path):
    st, reads = _ww_ticks(monkeypatch, tmp_path, [({"ww_hyst_mode": "manual", "ww_hyst_k": 2.5}, 9.0)] * 2)
    assert "number.p32" not in reads
    assert (st[1]["hyst_k"], st[1]["hyst_mode"], st[1]["hyst_problem"]) == (2.5, "manual", None)
    assert st[1]["stop_threshold"] == 46.4


def test_entity_hysteresis_keeps_last_value_even_after_restart(monkeypatch, tmp_path):
    e = {"ww_hyst_mode": "entity"}
    st, _ = _ww_ticks(monkeypatch, tmp_path, [(e, None), (e, 3.0), (e, None), (e, 99.0)])
    assert [s["hyst_k"] for s in st] == [2.0, 3.0, 3.0, 3.0]
    assert [bool(s["hyst_problem"]) for s in st] == [True, False, True, True]
    st, _ = _ww_ticks(monkeypatch, tmp_path, [(e, None)])            # ohne Phase dazwischen
    assert st[0]["hyst_k"] == 3.0


def test_stored_settings_keep_their_hysteresis_after_update(monkeypatch, tmp_path):
    f, w = tmp_path / "cfg.json", tmp_path / "ww.json"
    monkeypatch.setattr(main, "CONFIG_FILE", str(f))
    monkeypatch.setattr(main, "WW_FILE", str(w))
    main.migrate_config()                                            # ohne Datei: nichts anlegen
    assert not f.exists()

    def after(cfg):
        f.write_text(json.dumps(cfg), encoding="utf-8")
        main.migrate_config()
        c = main.load_config()
        main.validate(c)
        return c["ww_hyst_mode"], c["ww_hyst_k"], c["ww_entity_hyst"]
    assert after({"ww_entity_hyst": "number.p32"}) == ("entity", 2.0, "number.p32")
    assert after({"interval_s": 5}) == ("entity", 2.0, main.DEFAULTS["ww_entity_hyst"])
    assert after({"ww_entity_hyst": ""}) == ("manual", 2.0, "")      # leer = letzter Wert, anfangs 2 K
    w.write_text(json.dumps({"hyst_k": 3.0, "phases": []}), encoding="utf-8")
    assert after({"ww_entity_hyst": ""}) == ("manual", 3.0, "")
    assert after({"ww_entity_hyst": "", "ww_hyst_mode": "manual", "ww_hyst_k": 2.5}) == ("manual", 2.5, "")
