"""Simulationsdaten aus InfluxDB 2 holen (Schema der HA-Integration influxdb).

Zugangsdaten stehen in der Datei influx.env im Projektordner (nicht im Git):
    INFLUX_URL=http://10.10.5.11:8086
    INFLUX_ORG=<Organisation>
    INFLUX_BUCKET=homeassistant
    INFLUX_TOKEN=<Read-Token>

Aufrufe
    python fetch_influx.py probe                      # zeigt Measurement/Field/Tags der Sensoren
    python fetch_influx.py fetch 2025-12-01 2026-12-20  # Rohwerte je Tag nach simdata/JJJJ-MM-TT.csv.gz

Ausgabe je Tag: CSV (entity_id,value,time UTC) wie die HA-History, gzip-komprimiert.
"""
import csv, datetime as dt, gzip, io, os, sys
import requests

ENTITIES = [
    "amis_main_active_power_out", "amis_main_active_power_in",
    "hoymiles_1600_4t_power", "hoymiles_400_1t_power",
    "shellyem3_e8db84d68986_channel_a_power", "shellyem3_e8db84d68986_channel_b_power",
    "shellyem3_e8db84d68986_channel_c_power",
    "e10_lwz303_active_power_in_l1", "e10_lwz303_active_power_in_l2", "e10_lwz303_active_power_in_l3",
]
HERE = os.path.dirname(os.path.abspath(__file__))
OUTDIR = os.path.join(HERE, "simdata")


def load_env():
    cfg = {}
    with open(os.path.join(HERE, "influx.env"), encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip()
    for k in ("INFLUX_URL", "INFLUX_ORG", "INFLUX_BUCKET", "INFLUX_TOKEN"):
        if not cfg.get(k):
            sys.exit(f"influx.env: {k} fehlt")
    return cfg


def query(cfg, flux):
    r = requests.post(f"{cfg['INFLUX_URL']}/api/v2/query", params={"org": cfg["INFLUX_ORG"]},
                      headers={"Authorization": f"Token {cfg['INFLUX_TOKEN']}",
                               "Content-Type": "application/vnd.flux", "Accept": "application/csv"},
                      data=flux.encode(), timeout=600)
    if r.status_code != 200:
        sys.exit(f"InfluxDB {r.status_code}: {r.text[:300]}")
    return csv.DictReader(io.StringIO(r.text))


def entity_filter():
    return " or ".join(f'r.entity_id == "{e}"' for e in ENTITIES)


def probe(cfg):
    flux = f'''from(bucket: "{cfg['INFLUX_BUCKET']}")
  |> range(start: -1d)
  |> filter(fn: (r) => {entity_filter()})
  |> last()
  |> keep(columns: ["_measurement", "_field", "entity_id", "domain", "_value", "_time"])'''
    seen = set()
    for row in query(cfg, flux):
        key = (row.get("entity_id"), row.get("_measurement"), row.get("_field"))
        if row.get("entity_id") and key not in seen:
            seen.add(key)
            print(f"{row['entity_id']:45s} measurement={row['_measurement']:6s} field={row['_field']:8s} "
                  f"letzter Wert {row['_value']} ({row['_time']})")
    missing = set(ENTITIES) - {k[0] for k in seen}
    if missing:
        print("Keine Daten am letzten Tag:", ", ".join(sorted(missing)))


def fetch(cfg, start, end):
    os.makedirs(OUTDIR, exist_ok=True)
    day = dt.date.fromisoformat(start)
    last = dt.date.fromisoformat(end)
    while day <= last:
        out = os.path.join(OUTDIR, f"{day.isoformat()}.csv.gz")
        if os.path.exists(out):
            day += dt.timedelta(days=1)
            continue
        t0 = dt.datetime.combine(day, dt.time(), dt.timezone.utc)
        flux = f'''from(bucket: "{cfg['INFLUX_BUCKET']}")
  |> range(start: {t0.isoformat()}, stop: {(t0 + dt.timedelta(days=1)).isoformat()})
  |> filter(fn: (r) => r._field == "value" and ({entity_filter()}))
  |> keep(columns: ["entity_id", "_value", "_time"])'''
        rows = [(r["entity_id"], r["_value"], r["_time"]) for r in query(cfg, flux) if r.get("entity_id")]
        rows.sort(key=lambda x: (x[0], x[2]))
        tmp = out + ".tmp"
        with gzip.open(tmp, "wt", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["entity_id", "state", "last_changed"])
            w.writerows(("sensor." + e, v, t) for e, v, t in rows)
        os.replace(tmp, out)
        print(f"{day}: {len(rows)} Werte")
        day += dt.timedelta(days=1)


WW_ENTITIES = ["wp_warmwasser_aktiv", "erdgeschoss_technikraum_lwz303_warmwasserpumpe"]


def fetch_ww(cfg, start, end):
    """Warmwasser-Status (binary_sensor) über den ganzen Zeitraum nach simdata/ww.csv.gz."""
    os.makedirs(OUTDIR, exist_ok=True)
    flt = " or ".join(f'r.entity_id == "{e}"' for e in WW_ENTITIES)
    flux = f'''from(bucket: "{cfg['INFLUX_BUCKET']}")
  |> range(start: {start}T00:00:00Z, stop: {end}T23:59:59Z)
  |> filter(fn: (r) => r.domain == "binary_sensor" and ({flt}))
  |> filter(fn: (r) => r._field == "value" or r._field == "state")
  |> keep(columns: ["entity_id", "_field", "_value", "_time"])'''
    rows = [(r["entity_id"], r["_field"], r["_value"], r["_time"]) for r in query(cfg, flux) if r.get("entity_id")]
    fields = {(e, f) for e, f, _, _ in rows}
    print("gefunden:", sorted(fields), len(rows), "Werte")
    out = os.path.join(OUTDIR, "ww.csv.gz")
    with gzip.open(out, "wt", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["entity_id", "field", "state", "last_changed"])
        w.writerows(("binary_sensor." + e, fl, v, t) for e, fl, v, t in sorted(rows, key=lambda x: x[3]))


if __name__ == "__main__":
    cfg = load_env()
    if len(sys.argv) == 4 and sys.argv[1] == "fetchww":
        fetch_ww(cfg, sys.argv[2], sys.argv[3])
    elif len(sys.argv) >= 2 and sys.argv[1] == "probe":
        probe(cfg)
    elif len(sys.argv) == 4 and sys.argv[1] == "fetch":
        fetch(cfg, sys.argv[2], sys.argv[3])
    else:
        print(__doc__)
