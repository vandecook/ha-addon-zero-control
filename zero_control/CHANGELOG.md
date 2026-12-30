# Changelog

## 0.9.0 (in Entwicklung)

### Behoben

- Die Netzgrenze gilt jetzt für AMIS Out selbst statt für den Saldo: Das WR-Limit wird vorbeugend so begrenzt, dass Out
  unter Grenze minus Sicherheitsbereich bleibt; auch die Notbremse reagiert auf Out.
- Nach einer Absenkung stieg das WR-Limit zu weit, weil die WR-Messung älter ist als AMIS Out. Out lag dadurch wiederholt
  einige Sekunden über der Grenze. Die Begrenzung rechnet jetzt höchstens mit dem Limit, das bei der Messung wirkte.
- Notbremse und Fail-safe senden das Limit auch dann, wenn es rechnerisch schon am Minimum steht.
- Wechsel von Dry-Run auf Live (oder auf ein anderes Topic bzw. eine andere Limit-Entität) gleicht das WR-Limit ab.
- Eingefrorene AMIS-Messwerte lösen den Fail-safe aus.
- Ein unerwarteter Fehler beendet die Regelschleife nicht mehr, sondern führt zum Fail-safe.
- Warmwasser: Der Verlauf wird auch nach 100 Phasen weiter gespeichert, samt Nachlauf und Bewertung der Absenkung.
- Warmwasser: Die Schaltschwellen des Schätzers folgen der Hysterese der WP statt fest 2 K. Phasen, die mit falscher Schwelle
  bewertet wurden, werden beim Start und nach einer Korrektur der Hysterese berichtigt.
- Warmwasser: Die Absenkung zählt nur noch als Treffer, wenn sie beim WP-Stopp noch aktiv war.
- Warmwasser: Läuft die WP länger als prognostiziert, bleibt die Absenkung bis zum WP-Stopp bestehen (höchstens
  „Absenkung längstens“), statt mit der Prognose zu enden.

### Neu

- Warmwasser: Die Hysterese der WP ist wählbar als manueller Wert oder aus einer HA-Entität (z. B. LWZ P32). Die
  Warmwasser-Anzeige zeigt den geltenden Wert, seine Quelle und Störungen der Entität. Gespeicherte Einstellungen
  verhalten sich wie bisher.
- Einstellungen „Limit wiederholen“ (Standard 60 s) und „AMIS-Messwert höchstens alt“ (Standard 120 s).
- Live-Status zeigt AMIS In und AMIS Out als eigene Kacheln; Out wird rot, wenn es über der Grenze liegt.
- Die Weboberfläche zeigt neben dem Titel die laufende Version.
- Verfügbarkeitsleiste der Speicher: „… % der Zeit erreichbar“ statt „… % verfügbar“, mit Erklärung in der Legende.
- Beim Beenden des Add-ons wird das minimale WR-Limit gesendet.

### Geändert

- Vorgabe für Neuinstallationen: Limit-Entität ist das nicht-persistente WR-Limit statt des DPL; das MQTT-Topic ist
  leer und muss vor dem Live-Modus eingetragen werden. Gespeicherte Einstellungen bleiben unverändert.
