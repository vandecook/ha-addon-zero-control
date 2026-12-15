# Nulleinspeisung Plus – Home Assistant Add-on

Regelt das Limit des Hoymiles-Wechselrichters (OpenDTU-OnBattery) so, dass die
Netzeinspeisung (AMIS) das Netzbetreiber-Maximum nie überschreitet. Enthält
zusätzlich einen Warmwasser-Schätzer. Konfiguration über die Weboberfläche (Ingress).

## Installation

1. Home Assistant → **Einstellungen → Add-ons → Add-on Store → ⋮ → Repositories**
2. Diese URL hinzufügen: `https://github.com/vandecook/ha-addon-zero-control`
3. **Nulleinspeisung Plus** installieren und starten.

## Entwicklung

```
python -m pytest tests
```

Add-on-Code: [`zero_control/`](zero_control). Simulationen und Replay-Skripte liegen im Repo-Root.
