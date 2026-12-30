# Nulleinspeisung Plus – Home Assistant Add-on

Regelt das Limit des Hoymiles-Wechselrichters (OpenDTU-OnBattery) so, dass die
Netzeinspeisung (AMIS) das Netzbetreiber-Maximum nie überschreitet. Enthält
zusätzlich einen Warmwasser-Schätzer. Konfiguration über die Weboberfläche (Ingress).

## Installation

1. Home Assistant → **Einstellungen → Add-ons → Add-on Store → ⋮ → Repositories**
2. Diese URL hinzufügen: `https://github.com/vandecook/ha-addon-zero-control`
3. **Nulleinspeisung Plus** installieren und starten.

Welche Version läuft, steht in der Weboberfläche neben dem Titel und in der ersten Zeile des Logs.

## Nur senden, wenn der WR online ist (optional)

Unter **Betrieb → Nur senden, wenn WR online**: eine Entität, die „on“ ist, solange der WR
erreichbar ist (z. B. OpenDTU `binary_sensor.…_reachable`). Ist sie gesetzt, sendet das Add-on
das Limit nur, wenn sie „on“ ist; „off“, „unavailable“ oder unbekannt = nicht senden (Meldung
„nicht gesendet (WR offline)“, im Diagramm blaugrau hinterlegt). Der Sollwert wird offline weiter
berechnet und angezeigt. Kommt der WR wieder online, sendet das Add-on im nächsten Regeltakt das
**minimale WR-Limit** (bei einem Sendefehler erneut, bis es klappt) und regelt danach über die Rampe
hoch, weil `limit_nonpersistent_absolute` beim Abschalten auf den persistenten Wert zurückfällt.
Dasselbe gilt beim Start des Add-ons. Leer = immer senden.
Die Kachel **WR erreichbar** im Live-Status zeigt „ja“ (grün), „nein“ (rot) oder „nicht geprüft“.

## Wohin das Limit geschrieben wird

Unter **Betrieb → MQTT-Topic** gehört das **nicht-persistente WR-Limit** hinein, bei OpenDTU
`<Präfix>/<Seriennummer>/cmd/limit_nonpersistent_absolute` (nicht der Dynamic Power Limiter). Das Feld ist
bei einer Neuinstallation leer; der Live-Modus über MQTT lässt sich erst mit eingetragenem Topic speichern.
Andere Automationen sollten dieses Limit nicht ebenfalls setzen.

## Absicherung der Regelung

- **Abgleich:** Beim Start, beim Wechsel von Dry-Run auf Live und bei geändertem Topic oder Limit-Entität
  sendet das Add-on zuerst das minimale WR-Limit und regelt dann über die Rampe hoch.
- **Limit wiederholen** (Standard 60 s, 0 = aus): Das gültige Limit wird spätestens nach dieser Zeit erneut
  gesendet, auch ohne Änderung. So wirkt ein verlorener Funkbefehl nicht dauerhaft.
- **Notbremse:** Solange AMIS Out über der harten Grenze liegt, wird in jedem Regeltakt gesendet.
- **AMIS-Messwert höchstens alt** (Standard 120 s, 0 = nicht prüfen): Melden AMIS In und Out so lange beide
  nichts Neues, gilt die Messung als ausgefallen (Fail-safe). Es zählt der jüngere der beiden Werte, weil
  einer oft stundenlang auf 0 W steht.
- **Fail-safe:** Bei fehlenden oder veralteten AMIS-Werten und bei einem unerwarteten Fehler in der Regelung
  sendet das Add-on das minimale WR-Limit und wiederholt es wie oben.
- **Beenden:** Beim Stoppen, Neustart oder Update des Add-ons wird das minimale WR-Limit gesendet. Wer das
  Add-on dauerhaft stoppt, muss das Limit danach selbst wieder anheben. Bei einem Absturz oder Stromausfall
  des HA-Rechners geht das nicht, dann bleibt das letzte Limit stehen.

## Netzgrenze: AMIS Out

Die harte Grenze des Netzbetreibers (Standard 800 W) gilt für den Messwert **AMIS Out**, nicht für den Saldo. Speist
der WR auf einer Phase ein, während andere Phasen beziehen, steigt Out, obwohl der Saldo um 0 W liegt.

- Das WR-Limit wird laufend auf *gemessene WR-Leistung + (Grenze − Sicherheitsbereich − AMIS Out)* begrenzt.
  Out bleibt damit auch dann darunter, wenn der WR erst später bis zum Limit hochfährt (Wolken, Speicher).
- Die WR-Messung ist einige Sekunden älter als AMIS Out. Nach einer Absenkung wäre sie noch zu hoch und das Limit stiege
  zu weit. Deshalb zählt höchstens das kleinste Limit, das bei der Out-Messung gewirkt haben kann (gesendet etwa
  1,5 bis 5 s davor). Im Dry-Run und nach einem WR-Ausfall ist es unbekannt, dann zählt nur die WR-Messung.
- Liegt Out über der Grenze, greift die Notbremse.
- Folge: Der WR deckt große Lasten auf anderen Phasen nur noch so weit, wie Out es zulässt; der Rest wird bezogen.
- Schaltet eine große Last auf der Einspeisephase des WR ab, kann Out weiterhin für einige Sekunden über die Grenze
  steigen, bis der WR dem neuen Limit folgt.

## Ziel-Einspeisung

Unter **Netz-Limit & Regelung**: 0 = Nulleinspeisung, positiv = so viel Einspeisung, negativ =
so viel Bezug als Reserve (z. B. −50 W), damit Lastsprünge nach unten seltener ins Netz
einspeisen. Bereich −1000 … Netz-Limit minus Sicherheitsbereich. Der Wert kostet etwa diese
Leistung an Eigenverbrauch der PV, solange die Sonne mehr liefern könnte.

## Totband

Unter **Netz-Limit & Regelung → Totband** (Standard 10 W, Bereich 0 … 100, 0 = aus): Weicht das neu
berechnete Limit höchstens um diesen Betrag vom zuletzt gesendeten ab, sendet das Add-on nichts
(Meldung „halten (Totband)“). Das spart Funkbefehle an den WR. Verglichen wird mit dem zuletzt
gesendeten Wert, eine langsame Drift wird also nachgezogen. Die Netzleistung darf dadurch um etwa
diesen Betrag vom Ziel abweichen. Notbremse, Fail-safe und das Minimum bei WR-Wiederkehr sind
ausgenommen.

## Vorzeichen der Netzleistung

Die Kacheln **AMIS In** und **AMIS Out** zeigen die beiden Messwerte des Zählers, wie er sie meldet (beide positiv).
Out wird rot, sobald es über der Netzgrenze liegt. Fehlt ein Messwert, steht dort „–“.

Live-Status, Diagramm, `api/history` (Spalte `grid_w`) und Log zeigen das Netz-Saldo AMIS In − Out:
**Bezug positiv, Einspeisung negativ**. Nur die Einstellung *Ziel-Einspeisung* zählt, wie ihr Name sagt,
Einspeisung positiv.

## Live-Diagramm der Regelung

Unter **Live-Status → Verlauf der Regelung** (10, 30 oder 60 min, alle 5 s aktualisiert):
Netzleistung aus dem Saldo (über 0 rot = Bezug, unter 0 orange = Einspeisung), die beiden
AMIS-Messwerte einzeln (In positiv, Out negativ gezeichnet; nicht saldiert, daher oft gleichzeitig ≠ 0), WR gesamt (geregelt + ungeregelt), WR-Limit, Hauslast und
WP-Leistung, dazu die Grenze für AMIS Out (bei −800 W; maßgeblich ist die Out-Linie, nicht der Saldo) und das Ziel. Lila hinterlegt = WP-Vorwarnung aktiv, rote Striche =
Notbremse, grau = Fail-safe (AMIS-Messwert fehlt). Mit der Maus zeigt die Zeile darunter die Werte
des Regeltakts. Der Verlauf liegt nur im Speicher (höchstens 60 min) und ist nach einem Neustart
leer; abrufbar unter `api/history?min=<Minuten>`.

## Speicher und SOC-Diagramm

Unter **Speicher** wird je Speicherturm ein Name, optional der SOC-Sensor des ganzen Turms und
beliebig viele Subspeicher mit eigenem SOC-Sensor angelegt (höchstens 8 Türme mit je 16
Subspeichern). Die Turm-Auswahl neben einem Subspeicher weist ihn einem anderen Turm zu.
Danach **Speichern**.

Das SOC-Diagramm steht unter dem Regel-Diagramm, mit derselben Zeitachse (10, 30 oder 60 min)
und gemeinsamem Maus-Cursor. In der Legende wird jede Linie einzeln an- und abgewählt, „anzeigen“
blendet das ganze Diagramm aus; beides merkt sich der Browser. Turm-Linien sind dick, Subspeicher
dünner in verwandter Farbe.

Ist ein Speicher nicht verfügbar, läuft die Linie **gepunktet** mit dem letzten gültigen Wert
weiter, und die Legende zeigt „weg seit …“. Nicht verfügbar heißt:

- Sensor unavailable, unknown oder außerhalb 0…100 %,
- **0 % = nicht verfügbar** (je Turm, Standard an): für Speicher wie Growatt, die eine fehlende
  Batterie mit 0 % melden,
- nur Turm-Wert: die optionale **Anzahl-Batterien-Entität** (z. B. `…_bat_cnt`) meldet weniger
  Batterien als Subspeicher angelegt sind (der Gesamt-SOC zählt dann nur den Rest und springt).

Unter dem Diagramm zeigt je Subspeicher eine **Verfügbarkeitsleiste** auf derselben Zeitachse die
Ausfälle (grau schraffiert). „70 % der Zeit erreichbar“ heißt: In 70 % des gewählten Zeitraums kam
ein gültiger Messwert; mit dem Ladestand hat die Zahl nichts zu tun. Die
letzten gültigen Werte überstehen einen Neustart, der Verlauf selbst nicht. Die Erfassung ist nur
lesend und läuft getrennt von der Regelung.

## Warmwasser: Hysterese der WP

Der Schätzer rechnet mit den Schaltschwellen *Start = Soll − Hysterese − 0,1 K* und
*Stopp = Soll + Hysterese − 0,1 K* (gemessen bei 2 und 3 K). Woher die Hysterese kommt, legt
**Wärmepumpe → Warmwasser-Beobachtung → Quelle der WW-Hysterese** fest; geschrieben wird nichts:

- **manueller Wert**: fester Wert in K (0,5…10). Es wird keine Entität gelesen; wird die Hysterese an der WP
  verstellt, muss der Wert hier nachgezogen werden.
- **HA-Entität** (Vorgabe): laufend aus der gewählten Entität, bei der LWZ P32. Ist sie nicht lesbar oder meldet sie
  einen Wert außerhalb 0,5…10 K, gilt der letzte gültige Wert weiter, auch nach einem Neustart und auch, wenn er
  zuvor manuell gesetzt war. Gab es noch keinen, gelten 2 K.

Die Kachel **Hysterese** in der Warmwasser-Anzeige zeigt den geltenden Wert und seine Quelle, bei einer Störung der
Entität in Rot den Grund. Einstellungen aus früheren Versionen lesen weiter ihre Entität; war das Feld leer, wird
beim Start auf „manueller Wert“ mit der zuletzt gültigen Hysterese umgestellt.

- Ändert sich der Wert während einer Phase, wird sofort neu gerechnet; Überlauf und Prognosefehler dieser
  Phase werden nicht gelernt.
- Gespeicherte Phasen behalten bei einer Änderung ihre Bewertung, wenn ihre Endtemperatur zur damaligen Hysterese
  passt (die WP wurde verstellt). Passt sie nur zur neuen (der alte Wert war falsch), wird der Überlauf aus der
  Kurve neu bestimmt, und der Prognosefehler zählt nicht mehr für *Vorwarnung früher um*.
- Ältere Phasen, die über 2,5 K über Soll endeten, wurden noch mit der festen 2-K-Schwelle bewertet. Beim
  Start wird ihr Überlauf aus der Kurve neu bestimmt (ohne Kurve verworfen), ihr Prognosefehler zählt
  nicht mehr für *Vorwarnung früher um*.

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

## Warmwasser: Diagramme

Im Abschnitt **Warmwasser-Aufbereitung** zeigen zwei Diagramme den Verlauf einer Phase:

- **Temperatur:** Speichertemperatur seit Pumpe-an, Soll und Abschaltschwelle, WP-Leistung
  (rechte Achse) und Marken für Vorwarnung, Schwelle erreicht, Pumpe aus und Verdichter-Stopp.
  Während einer Phase kommt die gestrichelte Hochrechnung bis zur Abschaltschwelle dazu.
- **Prognose:** das vorhergesagte Pumpe-aus über der Zeit. Bei abgeschlossenen Phasen ist das
  tatsächliche Ende eingezeichnet; der Abstand an der Marke „1 min vorher“ ist der Fehler aus der Tabelle.

Ohne laufende Phase erscheint die letzte. Ein Klick auf eine Zeile der Phasentabelle zeigt deren
Kurve; die Kurven werden alle 30 s ausgedünnt mit der Phase gespeichert (ältere Phasen haben keine).

## Vorwarnung Warmwasser-Ende

Unter **Netz-Limit & Regelung → Vorwarnung Warmwasser-Ende**. Erwartet der Warmwasser-Schätzer
den Verdichter-Stopp innerhalb von *Ankündigung ab Restzeit* (Standard 60 s), senkt die Regelung
sofort ab, ohne auf den nächsten Lastsprung zu warten:

- neues Limit = normales Ziel − *Senkung um Anteil* × (aktuelle WP-Leistung E10 − *Restleistung*)
- Standard 75 %: das Limit sinkt um drei Viertel der WP-Leistung; 100 % = Nulleinspeisung schon
  vor dem Stopp, 0 % = keine Senkung (nur Anheben gesperrt).
- Bis die WP aus ist, wird nicht angehoben, auch wenn die Prognose vorher abläuft; spätestens nach
  *Absenkung längstens* (120 s ab Auslöser) gilt wieder die normale Regelung.
- Meldet der Schätzer wieder mehr Restzeit als den Vorlauf, wird die Absenkung zurückgenommen.
- Wirkt nur bei aktiver Warmwasser-Beobachtung und frischer Schätzung.
- Gelernte Verspätung: Kommt Pumpe-aus systematisch früher als 1 min vorher prognostiziert
  (Spalte *Fehler 1 min vorher* negativ), verlängert sich die Restzeit um den Median dieser
  Verspätung aus den letzten 10 Phasen (ab 3 Phasen, höchstens 180 s, nur verlängern). Angezeigt
  als *Vorwarnung früher um*; die Vorwarnung-Marke im Diagramm nutzt den wirksamen Vorlauf.
- Bewertung: Je Phase wird gespeichert, wann die Absenkung ausgelöst wurde und wann die
  WP-Leistung tatsächlich abfiel (Verdichter-Stopp). Spalte *Absenkung*: „x s vorher“ (grün),
  „x s vorher, zu früh beendet“ (orange: beim Stopp schon abgelaufen oder zurückgenommen), „x s danach“
  oder „keine“ (rot). Die Kachel *Absenkung aktiv bis WP-Stopp* zählt über die letzten 30 Phasen nur
  Absenkungen, die beim Stopp noch aktiv waren; ältere Phasen gelten bis *Absenkung längstens* als aktiv. Im Diagramm vergangener Phasen zeigt die Vorwarnung-Marke den tatsächlichen Auslöser.

Simulation über 91 Tage (Sept.–Dez. 2026): Die Vorwarnung muss mindestens etwa 15 s vor dem Stopp
kommen (WR-Totzeit ~10 s); 50–100 % Senkung wirken praktisch gleich.

## Entwicklung

```
python -m pytest tests
```

Add-on-Code: [`zero_control/`](zero_control). Simulationen und Replay-Skripte liegen im Repo-Root.
