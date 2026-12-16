"""Stufe 1: Beobachtung und Dauerschätzung der Warmwasserbereitung (nur lesend, ohne HA-Abhängigkeit).

Eingänge je Takt: Speichertemperatur, Soll, WW-Pumpe, Verdichter-Binärsensor, WP-Leistung (E10).
Ausgänge: Phasenerkennung, Schätzung von Dauer / Restzeit / Pumpe-aus / Verdichter-Stopp, gelernte
Kennwerte, Genauigkeit der eigenen Vorhersagen.
"""
from collections import deque
from dataclasses import dataclass
from statistics import median

from warmwasser import BoostConfig, StopEstimator


@dataclass
class ObsConfig:
    comp_on_w: float = 500          # Verdichter an ab (Leistung)
    comp_off_w: float = 300         # Verdichter aus unter
    comp_off_grace_s: float = 20    # so lange darf die Leistung unter comp_off_w sein, bevor der Schätzer 'läuft nicht' meldet
    min_phase_s: float = 120        # kürzere Pumpenläufe zählen nicht als Phase
    tail_wait_s: float = 300        # so lange auf den Verdichter-Stopp nach Pumpe-aus warten
    max_phases: int = 100
    max_est_run_min: float = 150    # Schätzer meldet spätestens dann 'läuft nicht' (Messdaten: max. ~90 min)


def _slope_k_per_h(samples, now, window_s=360):
    pts = [(t, v) for t, v in samples if now - t <= window_s]
    if len(pts) < 4 or pts[-1][0] - pts[0][0] < 120:
        return None
    mx = sum(t for t, _ in pts) / len(pts)
    my = sum(v for _, v in pts) / len(pts)
    d = sum((t - mx) ** 2 for t, _ in pts)
    return sum((t - mx) * (v - my) for t, v in pts) / d * 3600 if d else None


class WWObserver:
    def __init__(self, cfg: ObsConfig = None, history: dict = None):
        self.cfg = cfg or ObsConfig()
        self.bcfg = BoostConfig()
        self.est = StopEstimator(self.bcfg)
        self.samples = deque()             # (ts, T), letzte 30 min
        self.T = self.soll = self.power = None
        self.comp = False
        self.run = None                    # laufender Verdichterlauf
        self.phase = None                  # laufende WW-Phase (Pumpe an)
        self.pending = None                # beendete Phase, wartet auf Verdichter-Stopp (Nachlauf)
        self.phases = []                   # abgeschlossene Phasen (neueste zuletzt)
        self.last_ts = None
        self.comp_off_since = None
        self.est_reason = ""
        self.latched_off = False           # Schätzer hat für diese Phase bereits 'Ende' gemeldet
        if history:
            self.phases = history.get("phases", [])[-self.cfg.max_phases:]
            for p in self.phases:
                if p.get("dead_min") is not None and p.get("rate_k_h") is not None:
                    self.est.add_phase(p["dead_min"], p["rate_k_h"], p.get("soll"))

    # ------------------------------------------------------------------ Eingabe
    def update(self, ts, T, soll, pump, comp_bin, power_w):
        """Ein Messtakt. None = Wert unbekannt (Zustand bleibt erhalten)."""
        self.last_ts = ts
        if soll is not None and soll > 20:
            self.soll = soll
        self.power = power_w if power_w is not None else self.power
        if T is not None:
            self.T = T
            self.samples.append((ts, T))
            while self.samples and ts - self.samples[0][0] > 1800:
                self.samples.popleft()
        self._update_comp(ts, comp_bin, power_w)
        if pump is not None:
            self._update_pump(ts, pump)
        if self.phase is not None:
            self._track_phase(ts, power_w)

    def _update_comp(self, ts, comp_bin, power_w):
        if power_w is not None:
            on = power_w >= self.cfg.comp_on_w if not self.comp else power_w >= self.cfg.comp_off_w
        elif comp_bin is not None:
            on = bool(comp_bin)
        else:
            return
        if on and not self.comp:
            self.run = {"start": ts, "p_sum": 0.0, "p_n": 0}
        if not on and self.comp:
            self.comp_off_since = ts
            if self.pending is not None:                       # Nachlauf nach Pumpe-aus gemessen
                tail = ts - self.pending.pop("_end")
                if 0 <= tail <= self.cfg.tail_wait_s:
                    self.pending["tail_s"] = round(tail)
                self.pending = None
            self.run = None
        self.comp = on
        if on and self.run is not None and power_w is not None:
            self.run["p_sum"] += power_w
            self.run["p_n"] += 1

    def _update_pump(self, ts, pump):
        if pump and self.phase is None:
            run_start = self.run["start"] if self.run else None
            lag = (ts - run_start) if run_start is not None else (0.0 if not self.comp else None)
            if self.pending is not None:                       # neue Phase vor Verdichter-Stopp
                self.pending.pop("_end", None)
                self.pending = None
            self.latched_off = False
            self.phase = {"start": ts, "soll": self.soll, "t_start": self.T, "lag_start_s": lag,
                          "run_start": run_start, "T": [(ts, self.T)] if self.T is not None else [],
                          "preds": [], "p_sum": 0.0, "p_n": 0}
        elif not pump and self.phase is not None:
            self._finish_phase(ts)

    # ---------------------------------------------------------------- Phase
    def _class(self, lag):
        if lag is None or lag > self.bcfg.wwonly_max_lag_s:
            return "gemischt"
        return "WW-only"

    def _tail_samples(self, klass):
        return [p["tail_s"] for p in self.phases[-12:] if p.get("klass") == klass and p.get("tail_s") is not None]

    def _tail_est(self, klass):
        t = self._tail_samples(klass)
        if len(t) >= 3:
            return median(t)
        return self.bcfg.tail_mixed_s if klass == "gemischt" else self.bcfg.tail_wwonly_s

    def _track_phase(self, ts, power_w):
        ph = self.phase
        if self.T is not None and (not ph["T"] or ts - ph["T"][-1][0] >= 10):
            ph["T"].append((ts, self.T))
        if power_w is not None and ts - ph["start"] >= 60:
            ph["p_sum"] += power_w
            ph["p_n"] += 1
        pred = self._predict(ts)
        if pred and (not ph["preds"] or ts - ph["preds"][-1][0] >= 10):
            ph["preds"].append((ts, pred["pump_off_ts"]))

    def _predict(self, ts):
        ph = self.phase
        if ph is None or self.T is None or ph["soll"] is None or ph["t_start"] is None:
            return None
        elapsed = (ts - ph["start"]) / 60
        slope = _slope_k_per_h(self.samples, ts) or 0.0
        rem = self.est.remaining_min(self.T, ph["soll"], elapsed, slope, ph["t_start"])
        klass = self._class(ph["lag_start_s"])
        tail = self._tail_est(klass)
        off = ts + rem * 60
        return {"remaining_min": rem, "pump_off_ts": off, "comp_stop_ts": off + tail,
                "klass": klass, "tail_s": tail, "slope_k_h": slope}

    def _finish_phase(self, ts):
        ph, self.phase = self.phase, None
        dur = ts - ph["start"]
        if dur < self.cfg.min_phase_s or not ph["T"]:
            return
        pts = ph["T"] + ([(ts, self.T)] if self.T is not None else [])
        t0 = ph["t_start"]
        rise = next((t for t, v in pts if t0 is not None and v >= t0 + 0.5), None)
        t_end = pts[-1][1]
        dead = (rise - ph["start"]) / 60 if rise is not None else None
        rate = None
        if rise is not None and ts - rise > 60:
            t_rise = next(v for t, v in pts if t >= rise)
            rate = (t_end - t_rise) / ((ts - rise) / 3600)
        errs = {}
        for lead in (60, 300, 600):
            cand = [p for t, p in ph["preds"] if t <= ts - lead]
            if cand:
                errs[str(lead)] = round(cand[-1] - ts)           # Vorhersage Pumpe-aus minus tatsächlich
        rec = {"start": round(ph["start"]), "end": round(ts), "dur_min": round(dur / 60, 1),
               "soll": ph["soll"], "t_start": round(t0, 1) if t0 is not None else None, "t_end": round(t_end, 1),
               "dead_min": round(dead, 1) if dead is not None else None,
               "rate_k_h": round(rate, 1) if rate is not None else None,
               "lag_start_s": round(ph["lag_start_s"]) if ph["lag_start_s"] is not None else None,
               "klass": self._class(ph["lag_start_s"]),
               "p_mean_w": round(ph["p_sum"] / ph["p_n"]) if ph["p_n"] else None,
               "tail_s": None, "pred_err_s": errs}
        if dead is not None and rate is not None:
            self.est.add_phase(dead, rate, ph["soll"])
        self.phases.append(rec)
        self.phases = self.phases[-self.cfg.max_phases:]
        if self.comp:
            rec["_end"] = ts                  # wartet auf Verdichter-Stopp (Nachlauf)
            self.pending = rec
        else:
            rec["tail_s"] = 0                 # Verdichter war schon aus

    # ---------------------------------------------------------------- Ausgabe
    def learned(self):
        ps = [p["p_mean_w"] for p in self.phases[-8:] if p.get("p_mean_w") and p["p_mean_w"] >= 500]
        return {"rate_k_h": round(self.est._rate(self.soll), 1) if self.est.rates else None,
                "dead_min": round(self.est._dead(self.soll), 1) if self.est.dead else None,
                "power_w": round(median(ps)) if ps else None,
                "tail_mixed_s": self._tail_est("gemischt"), "tail_wwonly_s": self._tail_est("WW-only"),
                # Nachlauf-Stützpunkte je Klasse; < 3 = Festwert aus BoostConfig statt Messung
                "tail_mixed_n": len(self._tail_samples("gemischt")),
                "tail_wwonly_n": len(self._tail_samples("WW-only")),
                "phases": len(self.phases)}

    def accuracy(self):
        out = {}
        for lead in ("60", "300", "600"):
            e = [abs(p["pred_err_s"][lead]) for p in self.phases[-30:] if lead in p.get("pred_err_s", {})]
            if e:
                out[lead] = {"n": len(e), "median_abs_s": round(median(e)), "max_abs_s": max(e)}
        return out

    def running_estimate(self, ts):
        """Urteil des Schätzers: läuft die Aufbereitung (Verdichter für WW) noch? Pro Phase nur einmal an->aus."""
        if self.phase is not None:
            # Rückfall: Verdichter-Leistung ist weg (Störung, Abtauen, früher fertig) -> sofort 'läuft nicht'.
            # Kein Latch: kommt die Leistung zurück und die Pumpe läuft noch, meldet der Schätzer wieder 'läuft'.
            ref = max(self.comp_off_since or 0.0, self.phase["start"])
            if not self.comp and ts - ref >= self.cfg.comp_off_grace_s:
                self.est_reason = "Verdichter-Leistung weg"
                return False, 0.0
            pr = self._predict(ts)
            if pr is None:
                self.est_reason = "läuft (keine Prognose)"
                return True, None
            over = (ts - self.phase["start"]) / 60 > self.cfg.max_est_run_min
            if not self.latched_off and (ts >= pr["comp_stop_ts"] or over):
                self.latched_off = True
            if self.latched_off:
                self.est_reason = "Ende erreicht (Prognose/Zeitlimit)"
                return False, 0.0
            self.est_reason = "läuft"
            return True, max((pr["comp_stop_ts"] - ts) / 60, 0.0)
        if self.pending is not None and "_end" in self.pending and not self.latched_off:
            stop = self.pending["_end"] + self._tail_est(self.pending["klass"])
            if ts < stop:
                self.est_reason = "Nachlauf"
                return True, (stop - ts) / 60
            self.latched_off = True
        self.est_reason = self.est_reason if self.phase is None and self.est_reason.startswith("Ende") else "aus"
        return False, 0.0

    def _duration_stats(self):
        d = [p["dur_min"] for p in self.phases[-30:] if p.get("klass") is not None]
        if not d:
            return None
        d.sort()
        return {"n": len(d), "median_min": round(median(d), 1), "min_min": d[0], "max_min": d[-1]}

    def history(self):
        return {"phases": self.phases[-self.cfg.max_phases:]}

    def snapshot(self, ts):
        T, soll = self.T, self.soll
        slope = _slope_k_per_h(self.samples, ts)
        s = {"ts": ts, "T": T, "soll": soll, "power_w": self.power, "comp_on": self.comp,
             "pump_on": self.phase is not None, "slope_k_h": round(slope, 1) if slope is not None else None,
             "state": "WW-Bereitung" if self.phase else ("Verdichter (ohne WW)" if self.comp else "Bereitschaft"),
             "learned": self.learned(), "accuracy": self.accuracy()}
        if soll is not None:
            s["start_threshold"] = round(soll - self.bcfg.start_k, 1)
            s["stop_threshold"] = round(soll + self.bcfg.stop_k, 1)
            if not self.phase:     # erwartete Dauer einer Phase, die jetzt startet
                dead, rate = self.est._dead(soll), self.est._rate(soll)
                s["expected_total_min"] = round(dead + (self.bcfg.start_k + self.bcfg.stop_k) / rate * 60, 1)
        if self.phase:
            pr = self._predict(ts)
            s["phase"] = {"elapsed_min": round((ts - self.phase["start"]) / 60, 1),
                          "klass": self._class(self.phase["lag_start_s"]),
                          "lag_start_s": self.phase["lag_start_s"]}
            if pr:
                s["phase"]["expected_total_min"] = round(s["phase"]["elapsed_min"] + pr["remaining_min"], 1)
                s["phase"].update(remaining_min=round(pr["remaining_min"], 1),
                                  pump_off_ts=round(pr["pump_off_ts"]), comp_stop_ts=round(pr["comp_stop_ts"]),
                                  tail_s=pr["tail_s"])
        run, rem = self.running_estimate(ts)
        s["est_running"], s["est_remaining_min"] = run, (round(rem, 1) if rem is not None else None)
        s["est_reason"] = self.est_reason
        s["durations"] = self._duration_stats()
        s["last_phases"] = self.phases[-10:][::-1]
        return s
