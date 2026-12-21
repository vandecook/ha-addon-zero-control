# Nulleinspeisung Plus – Home Assistant Add-on

Regelt das Limit des Hoymiles-Wechselrichters (OpenDTU-OnBattery) so, dass die
Netzeinspeisung (AMIS) das Netzbetreiber-Maximum nie überschreitet. Enthält
zusätzlich einen Warmwasser-Schätzer. Konfiguration über die Weboberfläche (Ingress).

## Installation

1. Home Assistant → **Einstellungen → Add-ons → Add-on Store → ⋮ → Repositories**
2. Diese URL hinzufügen: `https://github.com/vandecook/ha-addon-zero-control`
3. **Nulleinspeisung Plus** installieren und starten.

## Warmwasser: Energie je Phase (optional)

Unter **Wärmepumpe → Warmwasser-Beobachtung → Energie je Phase** lassen sich zwei
Gesamtzähler in kWh eintragen, z. B. aus der Integration *heat-pump-performance*:
„Berechnete Wärmeenergie“ und „Elektrische Energie“. Das Add-on liest sie nur an den
Phasengrenzen ab (Pumpe an, Pumpe aus, Verdichter-Stopp) und speichert je Phase
`heat_kwh`, `el_kwh`, `cop` sowie für den Nachlauf `heat_tail_kwh` und `el_tail_kwh`.

- Funktioniert für reine und gemischte WW-Phasen; unabhängig von der Run-Quelle der Integration.
- Ein Zählerstand, der an einer Grenze fehlt oder älter als 120 s ist, ein Rücksprung oder ein
  Zuwachs über 30 kWh lässt das Feld leer; die Phase selbst bleibt erhalten.
- Kein Einfluss auf Schätzung oder Regelung (nur Statistik). Leere Felder = aus.
- Der COP enthält alles, was der Stromzähler misst (bei der LWZ inkl. Lüftung).

## Vorwarnung Warmwasser-Ende

Unter **Netz-Limit & Regelung → Vorwarnung Warmwasser-Ende**. Erwartet der Warmwasser-Schätzer
den Verdichter-Stopp innerhalb von *Ankündigung ab Restzeit* (Standard 60 s), senkt die Regelung
sofort ab, ohne auf den nächsten Lastsprung zu warten:

- neues Limit = normales Ziel − *Senkung um Anteil* × (aktuelle WP-Leistung E10 − *Restleistung*)
- Standard 75 %: das Limit sinkt um drei Viertel der WP-Leistung; 100 % = Nulleinspeisung schon
  vor dem Stopp, 0 % = keine Senkung (nur Anheben gesperrt).
- Bis die WP aus ist, wird nicht angehoben; spätestens nach *Absenkung längstens* (120 s) gilt wieder
  die normale Regelung.
- Wirkt nur bei aktiver Warmwasser-Beobachtung und frischer Schätzung.

Simulation über 91 Tage (Sept.–Dez. 2026): Die Vorwarnung muss mindestens etwa 15 s vor dem Stopp
kommen (WR-Totzeit ~10 s); 50–100 % Senkung wirken praktisch gleich.

## Entwicklung

```
python -m pytest tests
```

Add-on-Code: [`zero_control/`](zero_control). Simulationen und Replay-Skripte liegen im Repo-Root.
