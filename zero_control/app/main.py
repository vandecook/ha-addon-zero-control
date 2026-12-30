"""Add-on-Einstiegspunkt: Regelschleife (Thread) + Ingress-Weboberfläche."""
import json
import math
import os
import re
import signal
import threading
import time
import types
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import requests

from controller import Config, Measurements, decide, limit_in_force
from heizkreis import HeizkreisStatus
from ww_observer import ObsConfig, WWObserver

API = "http://supervisor/core/api"


def _read_token() -> str:
    """Supervisor-Token: Umgebungsvariable, sonst s6-Container-Umgebung (bei s6 ohne with-contenv fehlt die Variable)."""
    tok = os.environ.get("SUPERVISOR_TOKEN", "")
    if not tok:
        for path in ("/run/s6/container_environment/SUPERVISOR_TOKEN", "/var/run/s6/container_environment/SUPERVISOR_TOKEN"):
            try:
                with open(path, encoding="utf-8") as f:
                    tok = f.read().strip()
                if tok:
                    break
            except OSError:
                pass
    return tok


TOKEN = _read_token()
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}
_api = {"auth_fail": None}   # letzte Auth-Störung (Text) oder None, wenn der letzte Aufruf ok war


def _note(r=None, err=None) -> None:
    """Merkt sich 401/403 für die Anzeige; jeder erfolgreiche Aufruf löscht die Meldung."""
    if r is not None and r.status_code in (401, 403):
        _api["auth_fail"] = (f"HA-API verweigert Zugriff ({r.status_code}): "
                             + ("Supervisor-Token fehlt im Add-on" if not TOKEN else "Supervisor-Token ungültig/keine Berechtigung"))
    elif r is not None and r.ok:
        _api["auth_fail"] = None
CONFIG_FILE = os.environ.get("DYN_CONFIG_FILE", "/data/ui_config.json")
WW_FILE = os.environ.get("DYN_WW_FILE", "/data/ww_history.json")
SOC_FILE = os.environ.get("DYN_SOC_FILE", "/data/soc_last.json")
UI_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui.html")


def read_version() -> str:
    """Add-on-Version aus config.yaml (einzige Quelle; das Dockerfile kopiert sie neben main.py); leer = unbekannt."""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "config.yaml"), os.path.join(here, "..", "config.yaml")):
        try:
            with open(path, encoding="utf-8") as f:
                m = re.search(r'^version:\s*["\']?([^"\'\s#]+)', f.read(), re.M)
            if m:
                return m.group(1)
        except OSError:
            pass
    return ""


VERSION = read_version()
ENTITY_RE = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")

DEFAULTS = {
    "dry_run": True,
    "interval_s": 5,
    "grid_limit_w": 800,
    "safety_margin_w": 50,
    "target_feed_in_w": 0,
    "inverter_min_w": 100,
    "inverter_max_w": 1600,
    "ramp_up_w_per_step": 200,
    "ramp_up_delay_s": 10,
    "deadband_w": 10,           # Totband: kleinere Änderungen nicht senden (0 = aus)
    "limit_mode": "mqtt",
    # nicht-persistentes WR-Limit, z. B. <Präfix>/<Seriennummer>/cmd/limit_nonpersistent_absolute (nicht der DPL);
    # leer = noch nicht eingerichtet, dann ist mit limit_mode mqtt nur Dry-Run möglich
    "mqtt_topic": "",
    "limit_entity": "number.hoymiles_1600_1_limit_nonpersistent_absolute",
    "limit_resend_s": 60,       # gültiges Limit spätestens nach dieser Zeit erneut senden (0 = aus)
    "amis_max_age_s": 120,      # melden AMIS In und Out so lange nichts Neues -> Fail-safe (0 = nicht prüfen)
    # optional: Limit nur senden, wenn diese Entität "on" ist (z. B. OpenDTU binary_sensor ..._reachable); leer = immer
    "inverter_online_entity": "",
    "sensor_grid_out": "sensor.amis_main_active_power_out",
    "sensor_grid_in": "sensor.amis_main_active_power_in",
    "sensor_inverter_ac": ["sensor.hoymiles_1600_4t_power"],
    "sensor_inverter_uncontrolled": ["sensor.hoymiles_400_1t_power"],
    "sensors_observed_loads": ["sensor.e10_lwz303_active_power_in",
                               "sensor.galerie_samsung_klima_outdoor_instantaneous_power"],
    "sensors_observed_states": ["binary_sensor.erdgeschoss_technikraum_lwz303_verdichter",
                                "binary_sensor.erdgeschoss_technikraum_lwz303_abtauen",
                                "binary_sensor.wp_heizen_aktiv",
                                "binary_sensor.wp_warmwasser_aktiv"],
    # Warmwasser-Beobachtung (Stufe 1, nur lesend)
    "ww_enabled": True,
    "ww_interval_s": 5,
    "ww_entity_temp": "sensor.erdgeschoss_technikraum_lwz303_warmwasser_isttemperatur",
    "ww_entity_soll": "sensor.erdgeschoss_technikraum_lwz303_warmwasser_sollwert_aktuell",
    "ww_entity_pump": "binary_sensor.erdgeschoss_technikraum_lwz303_warmwasserpumpe",
    # Hysterese der WW-Bereitung: "manual" = fester Wert ww_hyst_k, "entity" = laufend aus ww_entity_hyst (LWZ: P32);
    # Entität nicht lesbar oder unplausibel = letzter gültiger Wert, anfangs 2 K
    "ww_hyst_mode": "entity",
    "ww_hyst_k": 2.0,
    "ww_entity_hyst": "number.erdgeschoss_technikraum_lwz303_p32_warmwasser_hysterese",
    "ww_entity_comp": "binary_sensor.erdgeschoss_technikraum_lwz303_verdichter",
    "ww_publish": True,
    "ww_entities_power": ["sensor.e10_lwz303_active_power_in_l1", "sensor.e10_lwz303_active_power_in_l2",
                          "sensor.e10_lwz303_active_power_in_l3"],
    # Energiezähler je WW-Phase, z. B. aus heat-pump-performance (optional, leer = aus)
    "ww_entity_heat": "sensor.wp_lwz303_hp_calc_thermal_energy",
    "ww_entity_el": "sensor.wp_lwz303_hp_electrical_energy",
    # Vorwarnung: meldet der WW-Schätzer das Verdichter-Ende, senkt die Regelung vorher ab
    "ww_warn_enabled": True,
    "ww_reduce_pct": 75,         # Senkung um diesen Anteil der aktuellen WP-Leistung (E10)
    "ww_warn_lead_s": 60,        # ab dieser Restzeit (Prognose Verdichter-Stopp) gilt die Abschaltung als angekündigt
    "ww_warn_max_s": 120,        # längstens so lange absenken, falls die WP doch weiterläuft
    "ww_warn_rest_w": 75,        # WP-Leistung nach dem Abschalten (Standby), wird nicht abgezogen
    # Fußbodenheizung: nur Statusgeber läuft / läuft nicht (keine Energieberechnung)
    "hk_enabled": True,
    "hk_interval_s": 5,
    "hk_publish": True,
    "hk_entity_pump": "",        # Heizkreispumpe (binary), leer = nicht vorhanden
    "hk_entity_defrost": "binary_sensor.erdgeschoss_technikraum_lwz303_abtauen",
    "hk_entity_last_run": "",    # Sensor „Wärme letzter Lauf“ der Integration (Attribut runs), optional
    # Speichertürme für das SOC-Diagramm (nur lesend):
    # [{"name": "Turm 1", "soc_entity": "sensor.…", "units": [{"name": "Speicher 1", "soc_entity": "sensor.…"}],
    #   "zero_missing": true (0 % = nicht verfügbar), "count_entity": "" (Anzahl gemeldeter Batterien, optional)}]
    "storage_towers": [],
}
NUM_RANGES = {"interval_s": (1, 60), "grid_limit_w": (0, 5000), "safety_margin_w": (0, 1000), "target_feed_in_w": (-1000, 5000),
              "inverter_min_w": (0, 5000), "inverter_max_w": (0, 5000),
              "ramp_up_w_per_step": (10, 1000), "ramp_up_delay_s": (0, 600),
              "deadband_w": (0, 100), "limit_resend_s": (0, 3600), "amis_max_age_s": (0, 3600),
              "ww_interval_s": (1, 60), "hk_interval_s": (1, 60),
              "ww_reduce_pct": (0, 100), "ww_warn_lead_s": (10, 600), "ww_warn_max_s": (10, 1800),
              "ww_warn_rest_w": (0, 1000), "ww_hyst_k": (ObsConfig.hyst_min_k, ObsConfig.hyst_max_k)}
ENTITY_KEYS = ["sensor_grid_out", "sensor_grid_in", "limit_entity", "ww_entity_temp", "ww_entity_soll",
               "ww_entity_pump", "ww_entity_comp"]
HK_ENTITY_KEYS = ["hk_entity_pump", "hk_entity_defrost", "hk_entity_last_run"]   # optional, leer erlaubt
OPT_ENTITY_KEYS = HK_ENTITY_KEYS + ["ww_entity_hyst", "ww_entity_heat", "ww_entity_el", "inverter_online_entity"]
LIST_KEYS = ["sensor_inverter_ac", "sensor_inverter_uncontrolled", "sensors_observed_loads", "sensors_observed_states",
             "ww_entities_power"]
MAX_TOWERS, MAX_UNITS = 8, 16

lock = threading.Lock()
status = {"ts": None, "msg": "startet ...", "dry_run": True}
ww_status = {"enabled": False, "msg": "startet ..."}
hk_status = {"enabled": False, "msg": "startet ..."}
# Verlauf der Regelung für das Live-Diagramm (nur im Speicher, nach Neustart leer)
HIST_S = 3600
HIST_FLAG_WARN, HIST_FLAG_BRAKE, HIST_FLAG_FAILSAFE, HIST_FLAG_OFFLINE = 1, 2, 4, 8
reg_hist = deque(maxlen=4000)   # [ts, Netz-Saldo (Bezug +, Einspeisung −), Limit, WR geregelt, WR ungeregelt, Hauslast, WP, Flags, AMIS In, AMIS Out]
# SOC-Verlauf, gleiche Dauer wie reg_hist: [ts, {Entität: [SOC, 1 = nicht verfügbar (letzter gültiger Wert)]}]
soc_hist = deque(maxlen=4000)
soc_last = {}                    # Entität -> [letzter gültiger SOC, ts]; überlebt Neustarts (SOC_FILE)
_entity_cache = {"ts": 0, "data": []}


# ---------- Konfiguration ----------
def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            cfg.update({k: v for k, v in json.load(f).items() if k in DEFAULTS})
    except (OSError, ValueError, AttributeError):
        pass
    return cfg


def validate(new: dict) -> dict:
    """Prüft UI-Eingabe; wirft ValueError mit lesbarer Meldung."""
    out = {}
    for k in DEFAULTS:
        if k not in new:
            raise ValueError(f"Feld fehlt: {k}")
        v = new[k]
        if k in ("dry_run", "ww_enabled", "ww_publish", "hk_enabled", "hk_publish", "ww_warn_enabled"):
            if not isinstance(v, bool):
                raise ValueError(f"{k} muss ein Schalter sein")
        elif k in NUM_RANGES:
            lo, hi = NUM_RANGES[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                raise ValueError(f"{k}: Wert zwischen {lo} und {hi} nötig")
        elif k == "limit_mode":
            if v not in ("mqtt", "entity"):
                raise ValueError("limit_mode: mqtt oder entity")
        elif k == "ww_hyst_mode":
            if v not in ("manual", "entity"):
                raise ValueError("ww_hyst_mode: manual oder entity")
        elif k == "mqtt_topic":
            if not isinstance(v, str) or len(v) > 200:
                raise ValueError("mqtt_topic ungültig")
        elif k in OPT_ENTITY_KEYS:
            if not isinstance(v, str) or (v and not ENTITY_RE.match(v)):
                raise ValueError(f"{k}: ungültige Entity-ID {v!r} – erwartet z. B. binary_sensor.name "
                                 "(Kleinbuchstaben, Ziffern, _; leer = nicht vorhanden)")
        elif k in ENTITY_KEYS:
            if not isinstance(v, str) or not ENTITY_RE.match(v):
                raise ValueError(f"{k}: ungültige Entity-ID {v!r}")
        elif k == "storage_towers":
            v = _validate_towers(v)
        elif k in LIST_KEYS:
            if not isinstance(v, list) or not all(isinstance(e, str) and ENTITY_RE.match(e) for e in v):
                raise ValueError(f"{k}: ungültige Entity-ID in Liste")
            if k == "sensor_inverter_ac" and not v:
                raise ValueError("Mindestens ein WR-Sensor nötig")
        out[k] = v
    if not out["dry_run"] and out["limit_mode"] == "mqtt" and not out["mqtt_topic"].strip():
        raise ValueError("MQTT-Topic nötig, bevor der Live-Modus aktiv sein kann")
    if out["ww_hyst_mode"] == "entity" and not out["ww_entity_hyst"]:
        raise ValueError("WW-Hysterese: Entität wählen oder auf manuell umstellen")
    if out["inverter_min_w"] > out["inverter_max_w"]:
        raise ValueError("WR-Minimum darf nicht über dem Maximum liegen")
    if out["safety_margin_w"] >= out["grid_limit_w"] and out["grid_limit_w"] > 0:
        raise ValueError("Sicherheitsbereich muss kleiner als das Netz-Limit sein")
    if out["target_feed_in_w"] > out["grid_limit_w"] - out["safety_margin_w"]:
        raise ValueError("Ziel-Einspeisung darf höchstens Netz-Limit minus Sicherheitsbereich sein")
    return out


def _validate_towers(v) -> list:
    """Speichertürme mit zugeordneten Subspeichern prüfen und auf die bekannten Felder reduzieren."""
    def name(d):
        n = d.get("name") if isinstance(d, dict) else None
        if not isinstance(n, str) or not n.strip() or len(n.strip()) > 40:
            raise ValueError("Speicher: jeder Turm und Subspeicher braucht einen Namen (höchstens 40 Zeichen)")
        return n.strip()

    def entity(d, label, optional=False):
        e = d.get("soc_entity", "")
        if optional and e == "":
            return e
        if not isinstance(e, str) or not ENTITY_RE.match(e):
            raise ValueError(f"{label}: ungültige SOC-Entität {e!r}")
        return e

    if not isinstance(v, list) or len(v) > MAX_TOWERS:
        raise ValueError(f"Höchstens {MAX_TOWERS} Speichertürme")
    out = []
    for t in v:
        tn = name(t)
        units = t.get("units", [])
        if not isinstance(units, list) or len(units) > MAX_UNITS:
            raise ValueError(f"{tn}: höchstens {MAX_UNITS} Subspeicher")
        zero = t.get("zero_missing", True)
        if not isinstance(zero, bool):
            raise ValueError(f"{tn}: „0 % = nicht verfügbar“ muss ein Schalter sein")
        count = t.get("count_entity", "")
        if not isinstance(count, str) or (count and not ENTITY_RE.match(count)):
            raise ValueError(f"{tn}: ungültige Anzahl-Entität {count!r}")
        tower = {"name": tn, "soc_entity": entity(t, tn, optional=True), "zero_missing": zero, "count_entity": count,
                 "units": [{"name": name(u), "soc_entity": entity(u, f"{tn} / {name(u)}")} for u in units]}
        if not tower["soc_entity"] and not tower["units"]:
            raise ValueError(f"{tn}: SOC-Entität des Turms oder mindestens ein Subspeicher nötig")
        out.append(tower)
    ids = [e for t in out for e in [t["soc_entity"]] + [u["soc_entity"] for u in t["units"]] if e]
    if len(ids) != len(set(ids)):
        raise ValueError("Speicher: jede SOC-Entität darf nur einmal zugeordnet sein")
    return out


def save_config(cfg: dict) -> None:
    tmp = CONFIG_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, CONFIG_FILE)


def migrate_config() -> None:
    """Einstellungen vor ww_hyst_mode mit leerer Hysterese-Entität ("letzter Wert gilt") auf manuell mit
    genau diesem Wert umstellen. Alle anderen lesen weiter die Entität (Vorgabe von ww_hyst_mode)."""
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            cfg = json.load(f)
        if not isinstance(cfg, dict) or "ww_hyst_mode" in cfg or cfg.get("ww_entity_hyst") != "":
            return
        k = _load_ww_history().get("hyst_k")
        save_config(dict(cfg, ww_hyst_mode="manual", ww_hyst_k=DEFAULTS["ww_hyst_k"] if k is None else k))
    except (OSError, ValueError) as e:
        if not isinstance(e, FileNotFoundError):
            print(f"Einstellungen nicht umgestellt: {e}", flush=True)


# ---------- Home Assistant ----------
def get_w_ts(entity_id: str):
    """(Sensorwert, Zeitpunkt der letzten Meldung in s); Wert None wenn unavailable/unknown oder keine endliche Zahl."""
    try:
        r = requests.get(f"{API}/states/{entity_id}", headers=HEADERS, timeout=5)
        _note(r)
        r.raise_for_status()
        j = r.json()
        v = float(j["state"])
    except (requests.RequestException, ValueError, KeyError):
        return None, None
    if not math.isfinite(v):
        return None, None
    try:
        ts = datetime.fromisoformat(j.get("last_reported") or j["last_updated"]).timestamp()
    except (ValueError, KeyError, TypeError):
        ts = None
    return v, ts


def get_w(entity_id: str):
    """Sensorwert als float, None wenn unavailable/unknown."""
    return get_w_ts(entity_id)[0]


def get_state(entity_id: str) -> str:
    try:
        r = requests.get(f"{API}/states/{entity_id}", headers=HEADERS, timeout=5)
        _note(r)
        r.raise_for_status()
        return r.json()["state"]
    except (requests.RequestException, KeyError):
        return "?"


_send_lock = threading.Lock()
_stopping = threading.Event()    # Add-on wird beendet: nur noch das Minimum aus stop_limit() senden


def _post_limit(o: dict, watts: int, timeout: float = 5) -> None:
    if o["limit_mode"] == "mqtt":
        requests.post(f"{API}/services/mqtt/publish", headers=HEADERS, timeout=timeout,
                      json={"topic": o["mqtt_topic"], "payload": str(watts)}).raise_for_status()
    else:
        requests.post(f"{API}/services/number/set_value", headers=HEADERS, timeout=timeout,
                      json={"entity_id": o["limit_entity"], "value": watts}).raise_for_status()


def set_limit(o: dict, watts: int) -> None:
    with _send_lock:
        if not _stopping.is_set():
            _post_limit(o, watts)


def stop_limit() -> None:
    """Beim Beenden das Minimum senden: ohne Regelung darf kein hohes Limit am WR stehen bleiben."""
    _stopping.set()
    o = load_config()
    if o["dry_run"] or status.get("inverter_online") is False:
        return
    got = _send_lock.acquire(timeout=3)      # laufendes Senden abwarten, damit das Minimum zuletzt ankommt
    try:
        _post_limit(o, int(o["inverter_min_w"]), timeout=3)
        print(f"Add-on beendet: Minimum {int(o['inverter_min_w'])} W gesendet", flush=True)
    except requests.RequestException as e:
        print(f"Add-on beendet: Minimum nicht gesendet: {e}", flush=True)
    finally:
        if got:
            _send_lock.release()


def list_entities() -> list:
    if time.time() - _entity_cache["ts"] > 60:
        try:
            r = requests.get(f"{API}/states", headers=HEADERS, timeout=10)
            r.raise_for_status()
            _entity_cache["data"] = sorted(
                ({"id": s["entity_id"], "name": s["attributes"].get("friendly_name", ""),
                  "state": s["state"]} for s in r.json()
                 if s["entity_id"].split(".")[0] in ("sensor", "binary_sensor", "number")),
                key=lambda e: e["id"])
            _entity_cache["ts"] = time.time()
        except requests.RequestException:
            pass
    return _entity_cache["data"]


# ---------- Regelschleife ----------
def record_hist(now, net, limit, inv, unc, load, flags, grid_in=None, grid_out=None):
    """Einen Regeltakt für das Live-Diagramm merken (unter lock aufrufen); WP-Leistung aus der WW-Beobachtung."""
    r = lambda v: None if v is None else round(v)
    reg_hist.append([round(now, 1), r(net), r(limit), r(inv), r(unc), r(load), r(ww_status.get("power_w")), flags,
                     r(grid_in), r(grid_out)])
    while reg_hist and now - reg_hist[0][0] > HIST_S:
        reg_hist.popleft()


def history(raw_path: str):
    """(Status, Antwort) für /api/history?min=<Minuten>: Regelverlauf plus Grenzen für das Diagramm."""
    q = parse_qs(urlsplit(raw_path).query)
    try:
        mins = min(max(float(q.get("min", ["30"])[0]), 1), HIST_S / 60)
    except ValueError:
        return 400, {"error": "min ungültig"}
    o = load_config()
    with lock:
        now = time.time()
        pts = [p for p in reg_hist if now - p[0] <= mins * 60]
    with lock:
        soc = [p for p in soc_hist if now - p[0] <= mins * 60]
        last = dict(soc_last)
    return 200, {"now": now, "min": mins, "towers": o["storage_towers"], "soc_pts": soc, "soc_last": last, "grid_limit_w": o["grid_limit_w"],
                 "ceiling_w": min(o["target_feed_in_w"], o["grid_limit_w"] - o["safety_margin_w"]),
                 "cols": ["ts", "grid_w", "limit_w", "inverter_ac_w", "inverter_unc_w", "house_load_w", "wp_w", "flags",
                          "grid_in_w", "grid_out_w"],
                 "pts": pts}


def ww_announced(o: dict, now: float, state: dict) -> bool:
    """True, wenn der WW-Schätzer das Verdichter-Ende innerhalb von ww_warn_lead_s erwartet.

    Der Vorlauf wächst um die gelernte Verspätung der Prognose (learned.warn_bias_s des Schätzers).

    Läuft die Prognose ab, während der Verdichter noch läuft, bleibt eine begonnene Ankündigung bestehen.
    Zurückgenommen wird sie, wenn der Verdichter aus ist oder der Schätzer wieder mehr Restzeit meldet.

    Nur frische Schätzungen zählen; nach ww_warn_max_s ohne Abschaltung wird die Ankündigung
    ignoriert, bis sie zurückgenommen ist (state merkt sich den Beginn)."""
    if not (o["ww_warn_enabled"] and o["ww_enabled"]):
        state["since"] = None
        return False
    with lock:
        ts, run, rem = ww_status.get("ts"), ww_status.get("est_running"), ww_status.get("est_remaining_min")
        comp = ww_status.get("comp_on")
        bias = (ww_status.get("learned") or {}).get("warn_bias_s") or 0
    fresh = ts is not None and now - ts <= 3 * o["ww_interval_s"] + 10
    due = run and rem is not None and rem * 60 <= o["ww_warn_lead_s"] + bias
    hold = not run and comp and state.get("since") is not None      # Prognose abgelaufen, WP läuft noch
    active = bool(fresh and (due or hold))
    if not active:
        state["since"] = None
        return False
    if state.get("since") is None:
        state["since"] = now
    return now - state["since"] <= o["ww_warn_max_s"]


ONLINE_STATES, OFFLINE_STATES = ("on", "true", "online", "1"), ("off", "false", "offline", "0")


def inverter_online(o: dict):
    """True/False laut inverter_online_entity; leer = immer True. Unbekannt/unavailable = False (nicht senden)."""
    e = o.get("inverter_online_entity") or ""
    if not e:
        return True
    return str(get_state(e)).lower() in ONLINE_STATES


def should_send(new: int, prev: float, online: bool, resync: bool, force: bool = False) -> bool:
    """Limit senden? Nur online; resync (Start, WR wieder erreichbar, Ziel des Sendens geändert) erzwingt das Senden
    auch ohne Änderung, weil dann unbekannt ist, was am WR gilt. force: Notbremse, Fail-safe, Wiederholung."""
    return online and (new != int(prev) or resync or force)


def new_control_state():
    """Zustand der Regelschleife zwischen zwei Takten."""
    return types.SimpleNamespace(
        prev=None,            # zuletzt gesendetes (offline: berechnetes) Limit
        last_change=0.0,      # letzte Änderung des Limits, für die Anstiegsverzögerung
        last_sent=0.0,        # letztes gelungenes Senden, auch Wiederholungen
        sent=deque(maxlen=200),  # wirklich gesendete Limits (Zeitpunkt, W), für limit_in_force
        warn={},              # siehe ww_announced
        # Was am WR gilt, ist unbekannt -> zuerst das Minimum senden; bleibt gesetzt, bis das Senden gelungen ist
        resync=True,
        was_offline=False,
        online=True,
        failsafe=False,
        target=None,          # wohin gesendet wird; Wechsel (z. B. Dry-Run -> Live) = resync
        err_ts=0.0)


def _resend_due(o: dict, st, now: float) -> bool:
    return o["limit_resend_s"] > 0 and now - st.last_sent >= o["limit_resend_s"]


def grid_stale_s(o: dict, now: float, *stamps):
    """Alter der AMIS-Messung in s, wenn sie zu alt ist, sonst None.

    Es zählt die jüngste Meldung von In und Out: eine der beiden steht oft stundenlang auf 0 W."""
    known = [t for t in stamps if t is not None]
    if not o["amis_max_age_s"] or not known:
        return None
    age = now - max(known)
    return age if age > o["amis_max_age_s"] else None


def failsafe(o: dict, st, online: bool, msg: str, inv=None, unc=None, grid_in=None, grid_out=None) -> None:
    """Minimum setzen: beim Eintritt immer senden, danach regelmäßig wiederholen."""
    now, minimum = time.time(), int(o["inverter_min_w"])
    if not online:
        msg += " (WR offline, nicht gesendet)"
    prev = minimum if st.prev is None else st.prev
    if should_send(minimum, prev, online, st.resync, not st.failsafe or _resend_due(o, st, now)):
        try:
            if not o["dry_run"]:
                set_limit(o, minimum)
                st.sent.append((now, minimum))
            st.resync, st.was_offline, st.last_sent = False, False, now
        except requests.RequestException as e:
            st.resync = True     # Minimum im nächsten Takt erneut senden
            msg += f" (Setzen fehlgeschlagen: {e})"
    st.failsafe, st.prev, st.last_change = True, float(minimum), now
    with lock:
        status.update(ts=now, msg=msg, dry_run=o["dry_run"], limit_w=st.prev, grid_limit_w=o["grid_limit_w"],
                      grid_in_w=grid_in, grid_out_w=grid_out, grid_w=None, house_load_w=None,   # keine alten Werte zeigen
                      inverter_online=online, inverter_online_checked=bool(o["inverter_online_entity"]))
        record_hist(now, None, st.prev, inv, unc, None,
                    HIST_FLAG_FAILSAFE | (0 if online else HIST_FLAG_OFFLINE), grid_in, grid_out)


def control_step(o: dict, st) -> None:
    """Ein Regeltakt."""
    cfg = Config(o["grid_limit_w"], o["safety_margin_w"], o["target_feed_in_w"],
                 o["inverter_min_w"], o["inverter_max_w"],
                 o["ramp_up_w_per_step"], o["ramp_up_delay_s"], o["ww_reduce_pct"],
                 o["deadband_w"])
    if st.prev is None:
        st.prev = float(cfg.inverter_min_w)  # konservativ starten
    target = (o["dry_run"], o["limit_mode"], o["mqtt_topic"], o["limit_entity"])
    if target != st.target:                  # im Dry-Run „gesendete“ Werte kennt der WR nicht
        st.target, st.resync = target, True
        st.sent.clear()
    (grid_out, ts_out), (grid_in, ts_in) = get_w_ts(o["sensor_grid_out"]), get_w_ts(o["sensor_grid_in"])
    # WR nachts/offline "unavailable" = 0 W (kein Fail-safe)
    inv = sum(get_w(e) or 0.0 for e in o["sensor_inverter_ac"])
    unc = sum(get_w(e) or 0.0 for e in o["sensor_inverter_uncontrolled"])
    online = st.online = inverter_online(o)
    if not online:
        st.resync = st.was_offline = True
        st.sent.clear()                      # nach einem Ausfall gilt am WR womöglich ein anderes Limit
    stale = grid_stale_s(o, time.time(), ts_out, ts_in)
    if grid_out is None or grid_in is None or stale is not None:
        why = "Messwert AMIS fehlt" if stale is None else f"AMIS meldet seit {stale:.0f} s nichts Neues"
        failsafe(o, st, online, f"{why} -> Fail-safe Minimum", inv, unc, grid_in, grid_out)
        return
    st.failsafe = False
    observed = {e: get_w(e) for e in o["sensors_observed_loads"]}
    observed.update({e: get_state(e) for e in o["sensors_observed_states"]})
    drop = 0.0
    if ww_announced(o, time.time(), st.warn):
        if ww_obs["obs"] is not None:          # Auslösezeit für die Bewertung vor/nach WP-Stopp
            ww_obs["obs"].mark_warn(time.time())
        ps = [get_w(e) for e in o["ww_entities_power"]]
        wp = sum(p for p in ps if p is not None)
        drop = max(wp - o["ww_warn_rest_w"], 0.0)
    now = time.time()
    # Jüngste Meldung von In und Out: Out meldet bei konstant 0 W womöglich lange nichts
    measured_at = max((t for t in (ts_out, ts_in) if t is not None), default=now)
    in_force = limit_in_force(st.sent, measured_at)
    d = decide(Measurements(grid_out, grid_in, inv, unc, observed, drop, in_force), cfg, st.prev, now - st.last_change)
    new, msg, brake = int(round(d.limit_w)), d.reason, d.reason.startswith("NOTBREMSE")
    if not online:                # weiterrechnen und anzeigen, aber nicht senden
        msg += f" – {new} W nicht gesendet (WR offline)"
        if new != int(st.prev):
            st.prev, st.last_change = float(new), now
    elif st.resync:               # sofort Minimum, danach normal über die Rampe hoch
        new = int(cfg.inverter_min_w)
        msg = f"{'WR erreichbar' if st.was_offline else 'Abgleich'} – Minimum {new} W gesendet"
    # Notbremse immer senden: steht das Limit rechnerisch schon tief, hat der WR es offenbar nicht übernommen
    if should_send(new, st.prev, online, st.resync, brake or _resend_due(o, st, now)):
        changed = new != int(st.prev) or st.resync
        if changed or brake:      # reine Wiederholungen nicht loggen
            print(f"{msg}: {int(st.prev)} -> {new} W | Netz {d.grid_w:+.0f} W (Bezug +), "
                  f"Hauslast {d.house_load_w:.0f} W, beobachtet {observed}", flush=True)
        try:
            if not o["dry_run"]:
                set_limit(o, new)
                st.sent.append((now, new))
            if changed:           # Wiederholungen dürfen die Anstiegsverzögerung nicht neu starten
                st.last_change = now
            st.prev, st.last_sent, st.resync, st.was_offline = float(new), now, False, False
        except requests.RequestException as e:
            msg = f"Setzen fehlgeschlagen: {e}"
    with lock:
        status.update(ts=time.time(), msg=msg, dry_run=o["dry_run"], limit_w=st.prev,
                      grid_out_w=grid_out, grid_in_w=grid_in, grid_limit_w=o["grid_limit_w"], inverter_w=inv + unc,
                      inverter_ac_w=inv, inverter_unc_w=unc,
                      house_load_w=d.house_load_w, grid_w=d.grid_w,
                      ceiling_w=min(cfg.target_feed_in_w, cfg.grid_limit_w - cfg.safety_margin_w), observed=observed,
                      ww_announced_drop_w=drop, ww_cut_w=round(drop * cfg.ww_reduce_pct / 100),
                      inverter_online=online, inverter_online_checked=bool(o["inverter_online_entity"]))
        flags = ((HIST_FLAG_WARN if drop > 0 else 0) | (HIST_FLAG_BRAKE if brake else 0)
                 | (0 if online else HIST_FLAG_OFFLINE))
        record_hist(time.time(), d.grid_w, st.prev, inv, unc, d.house_load_w, flags, grid_in, grid_out)


def control_loop() -> None:
    st = new_control_state()
    while True:
        o = load_config()
        try:
            control_step(o, st)
        except Exception as e:  # die Regelung darf nie stillschweigend enden
            if time.time() - st.err_ts > 300:      # Log nicht bei jedem Takt wiederholen
                st.err_ts = time.time()
                print(f"Regelung Fehler: {e!r}", flush=True)
            try:
                failsafe(o, st, st.online, f"Fehler in der Regelung ({e!r}) -> Fail-safe Minimum")
            except Exception as e2:
                print(f"Fail-safe Fehler: {e2!r}", flush=True)
        time.sleep(o["interval_s"])


# ---------- Warmwasser-Beobachtung (liefert die Vorwarnung; Fehler hier beeinflussen die Regelung nicht) ----------
def _bin(entity_id: str):
    st = get_state(entity_id)
    return True if st == "on" else False if st == "off" else None


# MQTT-Discovery: Entitäten gehören zum Gerät "ZeroExporterPlus" und überleben HA-Neustarts (retained).
MQTT_BASE = "zero_control/ww"
DISCOVERY_PREFIX = "homeassistant"
WW_DEVICE = {"identifiers": ["zero_control"], "name": "ZeroExporterPlus",
             "manufacturer": "ZeroExporterPlus", "model": "Add-on (Nulleinspeisung + Warmwasser-Schätzer)"}
WW_AVAIL = f"{MQTT_BASE}/availability"


def ww_discovery() -> list:
    """(Topic, Payload) der beiden Discovery-Konfigurationen."""
    common = {"availability_topic": WW_AVAIL, "device": WW_DEVICE}
    return [
        (f"{DISCOVERY_PREFIX}/binary_sensor/zero_control/ww_laeuft/config",
         dict(common, name="WW Aufbereitung läuft", unique_id="zero_control_ww_laeuft",
              state_topic=f"{MQTT_BASE}/laeuft", payload_on="ON", payload_off="OFF", device_class="running")),
        (f"{DISCOVERY_PREFIX}/sensor/zero_control/ww_restzeit/config",
         dict(common, name="WW Restzeit", unique_id="zero_control_ww_restzeit",
              state_topic=f"{MQTT_BASE}/restzeit", unit_of_measurement="min",
              device_class="duration", state_class="measurement",
              suggested_display_precision=0)),
    ]


def mqtt_publish(topic: str, payload: str, retain: bool = True) -> None:
    r = requests.post(f"{API}/services/mqtt/publish", headers=HEADERS, timeout=5,
                      json={"topic": topic, "payload": payload, "retain": retain})
    _note(r)
    r.raise_for_status()


def publish_ww(o: dict, snap: dict, last: dict) -> None:
    """Schätzer-Urteil (läuft / läuft nicht + Restzeit) als Geräte-Entitäten für die Historie-Überlagerung.
    Discovery beim Start und stündlich, Zustände nur bei Änderung (schont den Recorder)."""
    run = bool(snap.get("est_running"))
    rem = snap.get("est_remaining_min")
    now = time.time()
    msgs = []
    if now - last.get("_disc_ts", 0) > 3600:
        msgs += [(t, json.dumps(p, ensure_ascii=False)) for t, p in ww_discovery()]
        msgs.append((WW_AVAIL, "online"))
        last["_disc_ts"] = now
        last.pop(f"{MQTT_BASE}/laeuft", None)        # Zustände nach Discovery neu senden
        last.pop(f"{MQTT_BASE}/restzeit", None)
    states = {f"{MQTT_BASE}/laeuft": "ON" if run else "OFF",
              f"{MQTT_BASE}/restzeit": str(round(rem)) if rem is not None else "0"}
    msgs += [(t, v) for t, v in states.items() if last.get(t) != v]
    for topic, payload in msgs:
        try:
            mqtt_publish(topic, payload)
            if topic in states:
                last[topic] = payload
        except requests.RequestException as e:
            if topic.startswith(DISCOVERY_PREFIX):
                last["_disc_ts"] = 0                  # Discovery beim nächsten Takt erneut versuchen
            if now - last.get("_err_" + topic, 0) > 300:   # Log nicht bei jedem Takt wiederholen
                last["_err_" + topic] = now
                print(f"WW-Sensor {topic} nicht veröffentlicht: {e}", flush=True)


def ww_offline() -> None:
    """Beim Beenden Geräte-Entitäten als nicht verfügbar markieren."""
    try:
        mqtt_publish(WW_AVAIL, "offline")
    except requests.RequestException:
        pass


def _load_ww_history() -> dict:
    try:
        with open(WW_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_ww_history(obs: WWObserver) -> None:
    try:
        tmp = WW_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obs.history(), f)
        os.replace(tmp, WW_FILE)
    except OSError as e:
        print(f"WW-Verlauf nicht gespeichert: {e}", flush=True)


ww_obs = {"obs": None}           # Beobachter des WW-Threads, für die Phasen-Kurven der Oberfläche


def ww_phase(raw_path: str):
    """(Status, Antwort) für /api/ww_phase?start=<s>: abgeschlossene Phase samt Kurve."""
    q = parse_qs(urlsplit(raw_path).query)
    try:
        start = int(float(q.get("start", [""])[0]))
    except ValueError:
        return 400, {"error": "start fehlt"}
    obs = ww_obs["obs"]
    p = obs.phase_detail(start) if obs is not None else None
    return (200, p) if p else (404, {"error": "Phase nicht gefunden"})


def _phase_key(obs: WWObserver):
    """Kennung der letzten Phase: (Start, Nachlauf bewertet). Nicht die Anzahl, die ist auf max_phases begrenzt."""
    if not obs.phases:
        return None, False
    p = obs.phases[-1]
    return p.get("start"), "warn_lead_s" in p


def ww_hysteresis(o: dict):
    """(Hysterese in K oder None, Störung als Text oder None); im manuellen Modus wird keine Entität gelesen."""
    if o["ww_hyst_mode"] == "manual":
        return o["ww_hyst_k"], None
    k = _num_opt(o["ww_entity_hyst"])
    if k is None:
        return None, "Entität nicht lesbar"
    lo, hi = NUM_RANGES["ww_hyst_k"]
    if not lo <= k <= hi:
        return None, f"Entität meldet {k:g} K, erlaubt sind {lo:g} bis {hi:g} K"
    return k, None


def ww_loop() -> None:
    obs, saved, saved_hyst, published = None, (None, False), None, {}
    while True:
        o = load_config()
        try:
            if not o["ww_enabled"]:
                with lock:
                    ww_status.clear(); ww_status.update(enabled=False, msg="deaktiviert")
                time.sleep(5)
                continue
            if obs is None:
                obs = WWObserver(ObsConfig(), _load_ww_history()); saved = _phase_key(obs)
                saved_hyst = obs.hyst_k
                ww_obs["obs"] = obs
            now = time.time()
            obs.cfg.warn_gap_s = 2 * o["interval_s"] + o["ww_interval_s"]
            obs.cfg.warn_max_s = o["ww_warn_max_s"]
            hyst, hyst_problem = ww_hysteresis(o)
            obs.set_hysteresis(hyst)
            if obs.hyst_k != saved_hyst:                # sofort sichern: gilt nach einem Neustart als letzter Wert
                print(f"WW-Hysterese: {saved_hyst:g} -> {obs.hyst_k:g} K", flush=True)
                saved_hyst = obs.hyst_k
                _save_ww_history(obs)
            ps = [get_w(e) for e in o["ww_entities_power"]]
            power = sum(p for p in ps if p is not None) if any(p is not None for p in ps) else None
            obs.update(now, get_w(o["ww_entity_temp"]), get_w(o["ww_entity_soll"]),
                       _bin(o["ww_entity_pump"]), _bin(o["ww_entity_comp"]), power,
                       _num_opt(o["ww_entity_heat"]), _num_opt(o["ww_entity_el"]))
            snap = obs.snapshot(now)
            with lock:
                ww_status.clear(); ww_status.update(snap, enabled=True, msg="ok",
                                                   hyst_mode=o["ww_hyst_mode"], hyst_problem=hyst_problem)
            if o["ww_publish"]:
                publish_ww(o, snap, published)
            key = _phase_key(obs)
            if key[0] != saved[0]:                      # Phase abgeschlossen
                p = obs.phases[-1]
                print(f"WW-Phase: {p['dur_min']} min, {p['t_start']}->{p['t_end']} °C, Rate {p['rate_k_h']} K/h, "
                      f"Leistung {p['p_mean_w']} W, {p['klass']}, Fehler Pumpe-aus {p['pred_err_s']}", flush=True)
            if key != saved:                            # auch, sobald Nachlauf und Absenkung bewertet sind
                saved = key
                _save_ww_history(obs)
        except Exception as e:  # Beobachtung darf die Regelung nie beeinflussen
            print(f"WW-Beobachtung Fehler: {e!r}", flush=True)
            with lock:
                ww_status.clear()
                ww_status.update(enabled=True, msg=f"Fehler: {e}")
        time.sleep(max(1, o["ww_interval_s"]))


# ---------- Fußbodenheizung: Statusgeber läuft / läuft nicht (nur lesend) ----------
HK_BASE = "zero_control/hk"
HK_AVAIL = f"{HK_BASE}/availability"


def _bin_opt(entity_id: str):
    return _bin(entity_id) if entity_id else None


def _num_opt(entity_id: str):
    return get_w(entity_id) if entity_id else None


def heizkreis_running():
    """Für die spätere Hauptregelung: True/False, None wenn nicht konfiguriert oder unbekannt."""
    with lock:
        if not hk_status.get("enabled"):
            return None
        return hk_status.get("running")


def hk_discovery() -> list:
    common = {"availability_topic": HK_AVAIL, "device": WW_DEVICE}
    return [
        (f"{DISCOVERY_PREFIX}/binary_sensor/zero_control/hk_laeuft/config",
         dict(common, name="Fußbodenheizung läuft", unique_id="zero_control_hk_laeuft",
              state_topic=f"{HK_BASE}/laeuft", payload_on="ON", payload_off="OFF", device_class="running")),
    ]


def publish_hk(snap: dict, last: dict) -> None:
    if snap.get("running") is None:       # unbekannt: keinen Zustand veröffentlichen
        return
    now = time.time()
    msgs = []
    if now - last.get("_disc_ts", 0) > 3600:
        msgs += [(t, json.dumps(p, ensure_ascii=False)) for t, p in hk_discovery()]
        msgs.append((HK_AVAIL, "online"))
        last["_disc_ts"] = now
        last.pop(f"{HK_BASE}/laeuft", None)
    states = {f"{HK_BASE}/laeuft": "ON" if snap.get("running") else "OFF"}
    msgs += [(t, v) for t, v in states.items() if last.get(t) != v]
    for topic, payload in msgs:
        try:
            mqtt_publish(topic, payload)
            if topic in states:
                last[topic] = payload
        except requests.RequestException as e:
            if topic.startswith(DISCOVERY_PREFIX):
                last["_disc_ts"] = 0
            if now - last.get("_err_" + topic, 0) > 300:
                last["_err_" + topic] = now
                print(f"HK-Sensor {topic} nicht veröffentlicht: {e}", flush=True)


def hk_offline() -> None:
    try:
        mqtt_publish(HK_AVAIL, "offline")
    except requests.RequestException:
        pass


def get_runs(entity_id: str) -> list:
    """Laufliste aus dem Attribut „runs“ des Integrations-Sensors; leer, wenn nicht konfiguriert oder nicht lesbar."""
    if not entity_id:
        return []
    try:
        r = requests.get(f"{API}/states/{entity_id}", headers=HEADERS, timeout=5)
        _note(r)
        r.raise_for_status()
        return list(r.json().get("attributes", {}).get("runs") or [])
    except (requests.RequestException, ValueError):
        return []


def hk_loop() -> None:
    hk, published = HeizkreisStatus(), {}
    while True:
        o = load_config()
        try:
            if not o["hk_enabled"] or not o["hk_entity_pump"]:
                with lock:
                    hk_status.clear()
                    hk_status.update(enabled=False,
                                     msg="deaktiviert" if not o["hk_enabled"] else "Pumpen-Entität fehlt")
                time.sleep(5)
                continue
            now = time.time()
            pump = _bin(o["hk_entity_pump"])
            running = hk.update(now, pump, _bin_opt(o["hk_entity_defrost"]))
            snap = hk.snapshot(now)
            if pump is None:                      # Pumpe unbekannt (z. B. unavailable): nicht als „läuft“ melden
                running, snap["running"], snap["reason"] = None, None, "Pumpe unbekannt"
            runs = get_runs(o["hk_entity_last_run"])
            with lock:
                hk_status.clear()
                hk_status.update(snap, enabled=True, msg="ok", running=running, runs=runs)
            if o["hk_publish"]:
                publish_hk(snap, published)
        except Exception as e:  # Beobachtung darf die Regelung nie beeinflussen
            print(f"HK-Beobachtung Fehler: {e!r}", flush=True)
            with lock:
                hk_status.clear()
                hk_status.update(enabled=True, msg=f"Fehler: {e}", running=None)
        time.sleep(max(1, o["hk_interval_s"]))


# ---------- Speicher-SOC (nur lesend, eigener Thread, damit langsame Abfragen die Regelung nicht verzögern) ----------
def soc_entities(towers: list) -> list:
    return [e for t in towers for e in [t["soc_entity"]] + [u["soc_entity"] for u in t["units"]] if e]


def load_soc_last() -> dict:
    try:
        with open(SOC_FILE, encoding="utf-8") as f:
            return {k: v for k, v in json.load(f).items() if isinstance(v, list) and len(v) == 2}
    except (OSError, ValueError, AttributeError):
        return {}


def save_soc_last(data: dict) -> None:
    try:
        tmp = SOC_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, SOC_FILE)
    except OSError as e:
        print(f"SOC-Werte nicht gespeichert: {e}", flush=True)


def sample_soc(towers: list, now: float) -> bool:
    """Alle SOC-Entitäten einmal lesen und in den Verlauf schreiben; True, wenn sich ein gültiger Wert geändert hat.

    Nicht verfügbar = letzter gültiger Wert mit Kennung 1 (None, wenn es noch nie einen gab). Das gilt bei
    unavailable/unknown/außerhalb 0…100, bei 0 % (Option zero_missing des Turms, z. B. Growatt meldet fehlende
    Batterien so) und für den Turm-Wert, wenn count_entity weniger Batterien meldet als angelegt sind."""
    def counts():
        return {t["count_entity"]: get_w(t["count_entity"]) for t in towers if t.get("count_entity")}

    before = counts()                  # vor und nach den SOC-Werten lesen: sie wechseln fast gleichzeitig
    values = {e: get_w(e) for e in soc_entities(towers)}
    after = counts()
    for t in towers:
        if t.get("zero_missing", True):
            for e in soc_entities([t]):
                if values[e] == 0:
                    values[e] = None
        c = t.get("count_entity")
        known = [v for v in (before.get(c), after.get(c)) if v is not None]    # Anzahl unbekannt: keine Aussage
        if t["soc_entity"] and known and min(known) < len(t["units"]):
            values[t["soc_entity"]] = None
    changed, row = False, {}
    with lock:
        for e, v in values.items():
            if v is not None and math.isfinite(v) and 0 <= v <= 100:
                changed = changed or soc_last.get(e, [None])[0] != v
                soc_last[e] = [v, round(now, 1)]
                row[e] = [v, 0]
            else:
                row[e] = [soc_last[e][0] if e in soc_last else None, 1]
        if values:
            soc_hist.append([round(now, 1), row])
        while soc_hist and now - soc_hist[0][0] > HIST_S:
            soc_hist.popleft()
    return changed


def soc_loop() -> None:
    with lock:
        soc_last.update(load_soc_last())
    saved = time.time()
    while True:
        o = load_config()
        try:
            changed = sample_soc(o["storage_towers"], time.time())
            # zusätzlich alle 10 min sichern, damit der Zeitpunkt des letzten gültigen Werts stimmt
            if changed or (o["storage_towers"] and time.time() - saved > 600):
                with lock:
                    data = dict(soc_last)
                save_soc_last(data)
                saved = time.time()
        except Exception as e:  # Anzeige darf die Regelung nie beeinflussen
            print(f"SOC-Erfassung Fehler: {e!r}", flush=True)
        time.sleep(o["interval_s"])


# ---------- Weboberfläche (Ingress) ----------
class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/")
        if path in ("", "/index.html"):
            with open(UI_FILE, "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif path.endswith("/api/config"):
            self._send(200, load_config())
        elif path.endswith("/api/status"):
            with lock:
                self._send(200, dict(status, api_error=_api["auth_fail"], version=VERSION))
        elif path.endswith("/api/ww"):
            with lock:
                self._send(200, dict(ww_status, api_error=_api["auth_fail"]))
        elif path.endswith("/api/history"):
            self._send(*history(self.path))
        elif path.endswith("/api/ww_phase"):
            self._send(*ww_phase(self.path))
        elif path.endswith("/api/hk"):
            with lock:
                self._send(200, dict(hk_status, api_error=_api["auth_fail"]))
        elif path.endswith("/api/entities"):
            self._send(200, list_entities())
        else:
            self._send(404, {"error": "nicht gefunden"})

    def do_POST(self):
        if not self.path.split("?")[0].endswith("/api/config"):
            return self._send(404, {"error": "nicht gefunden"})
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length > 100_000:
                raise ValueError("Anfrage zu groß")
            cfg = validate(json.loads(self.rfile.read(length)))
            save_config(cfg)
            self._send(200, {"ok": True, "config": cfg})
        except (ValueError, TypeError) as e:
            self._send(400, {"ok": False, "error": str(e)})

    def log_message(self, *args):
        pass


def main() -> None:
    migrate_config()
    cfg = load_config()
    print(f"Start Version {VERSION or 'unbekannt'}: Limit {cfg['grid_limit_w']} W, Reserve {cfg['safety_margin_w']} W, Ziel {cfg['target_feed_in_w']} W, "
          f"dry_run={cfg['dry_run']}", flush=True)
    if not TOKEN:
        print("WARNUNG: SUPERVISOR_TOKEN nicht gefunden -> alle HA-API-Aufrufe scheitern mit 401. "
              "Add-on neu bauen/starten bzw. run.sh mit '#!/usr/bin/with-contenv sh' starten.", flush=True)
    def _stop(signum, frame):
        stop_limit()              # zuerst: der Supervisor wartet nur kurz
        ww_offline()
        hk_offline()
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, _stop)
    threading.Thread(target=control_loop, daemon=True).start()
    threading.Thread(target=ww_loop, daemon=True).start()
    threading.Thread(target=hk_loop, daemon=True).start()
    threading.Thread(target=soc_loop, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8099), Handler).serve_forever()


if __name__ == "__main__":
    main()
