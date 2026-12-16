"""Fußbodenheizung: reiner Statusgeber „läuft / läuft nicht“ (nur lesend, ohne HA-Abhängigkeit).

Keine Energie- oder Leistungsberechnung. Ausgang ist nur der Zustand, den die Hauptregelung
später nutzen kann (z. B. um zu entscheiden, ob Last durch den Heizkreis anliegt).

Bedingung „läuft“:
  - Heizkreispumpe läuft                                   – Pflicht
  - Ventil steht auf Heizen (falls Entität vorhanden)       – „nicht Heizen“ schließt aus
  - nicht im Abtauen (falls Entität vorhanden)
  - Durchfluss über Mindestwert (falls Sensor vorhanden)
  - ΔT Vorlauf − Rücklauf über Schwelle, mit Hysterese (falls Fühler vorhanden)
Abschalten erst, wenn die Bedingung mindestens off_debounce_s lang fehlt.
"""
from dataclasses import dataclass


@dataclass
class HkConfig:
    dt_on_k: float = 1.5           # ΔT ab dem der Heizkreis als aktiv gilt
    dt_off_k: float = 0.8          # ΔT unter dem ein laufender Heizkreis als inaktiv gilt (Hysterese)
    flow_min_lpm: float = 3.0      # Mindestdurchfluss, falls Durchflusssensor vorhanden
    off_debounce_s: float = 60     # so lange darf die Bedingung fehlen, bevor „läuft nicht“ gemeldet wird


class HeizkreisStatus:
    def __init__(self, cfg: HkConfig = None):
        self.cfg = cfg or HkConfig()
        self.running = False
        self.reason = "startet"
        self._off_since = None      # Beginn einer Phase ohne erfüllte Bedingung

    def update(self, ts, pump, valve_heat=None, defrost=None, dt_k=None, flow_lpm=None):
        """Ein Messtakt. pump=None (unbekannt) lässt den Zustand unverändert."""
        if pump is None:
            return self.running
        ok, why = self._condition(bool(pump), valve_heat, defrost, dt_k, flow_lpm)
        if ok:
            self.running, self.reason, self._off_since = True, "läuft", None
        elif self.running:
            if self._off_since is None:
                self._off_since = ts
            if ts - self._off_since >= self.cfg.off_debounce_s:
                self.running, self.reason, self._off_since = False, why, None
            else:
                self.reason = "läuft (Entprellung)"
        else:
            self.reason = why
        return self.running

    def _condition(self, pump, valve_heat, defrost, dt_k, flow_lpm):
        if defrost:
            return False, "Abtauen"
        if not pump:
            return False, "Pumpe aus"
        if valve_heat is False:
            return False, "Ventil nicht auf Heizen"
        if flow_lpm is not None and flow_lpm < self.cfg.flow_min_lpm:
            return False, "kein Durchfluss"
        if dt_k is not None:
            thr = self.cfg.dt_off_k if self.running else self.cfg.dt_on_k
            if dt_k < thr:
                return False, "ΔT zu klein"
        return True, "läuft"

    def snapshot(self, ts):
        return {"ts": ts, "running": self.running, "reason": self.reason}
