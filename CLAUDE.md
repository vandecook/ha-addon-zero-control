# Nulleinspeisung Plus (HA-Add-on)

Regelt das Hoymiles-WR-Limit (nicht-persistent, per MQTT; kein DPL im Kreis), plus Warmwasser-Schätzer.

- Code: `zero_control/app/`; Simulationen und Replay-Skripte im Root
- Tests: `python -m pytest tests`
- Bei Änderungen am Verhalten `zero_control/DOCS.md` nachziehen
- Vorzeichen: Bezug positiv, Einspeisung negativ (Saldo = In − Out). Ausnahmen: `controller.py` (`net_out`) und „Ziel-Einspeisung“ zählen Einspeisung positiv
- Netzgrenze (800 W) gilt für AMIS Out selbst, nicht für den Saldo: Out darf sie nie überschreiten, auch bei gleichzeitigem Bezug auf anderen Phasen. Der Saldo ist nur das Regelziel (Ziel-Einspeisung)
- WW-Schätzer bleibt im Add-on und frei von HA-Abhängigkeiten

## Versionierung und Git

- Eine Version (SemVer) in `zero_control/config.yaml`. In 0.x erhöhen auch Breaking Changes nur MINOR; 1.0.0 nur auf meine Anweisung.
- Zielversion bleibt fix (z. B. 0.9.0). Jeder in HA zu installierende Stand zählt `-dev.N` hoch. Fixes währenddessen gehören dazu.
- PATCH nur für Fehler in freigegebenen Versionen. Versionen nie wiederverwenden.
- Eigener Branch je Änderung, vorher `main` hineinholen, Tests grün, PR nach `main`.
- Release nur auf meine Anweisung nach Hardware-Test: `-dev.N` entfernen, `zero_control/CHANGELOG.md` ergänzen, per PR nach `main`, Tag `vX.Y.Z`, GitHub-Release.
- Commits: `typ(scope): …`, Scopes: regelung, waermepumpe, warmwasser, speicher, ui.

## Model use

- Delegate simple search tasks (finding files, symbols, usages or text in the repo) to a subagent with `model: haiku`. This counts as an explicit request to use a subagent.
- Do a single quick lookup directly, and keep analysis and decisions in the main session.
