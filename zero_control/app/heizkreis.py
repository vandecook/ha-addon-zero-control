"""Fußbodenheizung: reiner Statusgeber „läuft / läuft nicht“ (nur lesend, ohne HA-Abhängigkeit).

Keine Energie- oder Leistungsberechnung. Die Wärmemenge pro Lauf berechnet die Integration
„Heat Pump Performance“ aus diesem Status.

Bedingung „läuft“:
  - Heizkreispumpe läuft                                   – Pflicht
  - Ventil steht auf Heizen (falls Entität vorhanden)       – „nicht Heizen“ schließt aus
  - nicht im Abtauen (falls Entität vorhanden)
Abschalten erst, wenn die Bedingung mindestens off_debounce_s lang fehlt.
"""
from dataclasses import dataclass


@dataclass
class HkConfig:
    off_debounce_s: float = 60     # so lange darf die Bedingung fehlen, bevor „läuft nicht“ gemeldet wird


class HeizkreisStatus:
    def __init__(self, cfg: HkConfig = None):
        self.cfg = cfg or HkConfig()
        self.running = False
        self.reason = "startet"
        self._off_since = None      # Beginn einer Phase ohne erfüllte Bedingung

    def update(self, ts, pump, valve_heat=None, defrost=None):
        """Ein Messtakt. pump=None (unbekannt) lässt den Zustand unverändert."""
        if pump is None:
            return self.running
        ok, why = self._condition(bool(pump), valve_heat, defrost)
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

    def _condition(self, pump, valve_heat, defrost):
        if defrost:
            return False, "Abtauen"
        if not pump:
            return False, "Pumpe aus"
        if valve_heat is False:
            return False, "Ventil nicht auf Heizen"
        return True, "läuft"

    def snapshot(self, ts):
        return {"ts": ts, "running": self.running, "reason": self.reason}
