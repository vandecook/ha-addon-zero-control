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
    soll_settle_s: float = 120      # bis dahin gilt ein Sollwert-Wechsel als der Sollwert der Phase (auch nach unten)
    curve_step_s: float = 30        # Abstand der Kurvenpunkte, die je Phase im Verlauf gespeichert werden
    # Hysterese der WP (LWZ: P32). Messung Dez. 2026 bei 2 und 3 K: Stopp-Schwelle Soll + H - 0.1, Start Soll - H - 0.1
    hyst_default_k: float = 2.0     # gilt, solange kein Wert gelesen wurde
    hyst_offset_k: float = 0.1
    hyst_min_k: float = 0.5         # Werte außerhalb gelten als Lesefehler
    hyst_max_k: float = 10
    # Bewertung der Absenkung: war sie beim WP-Stopp noch aktiv?
    warn_gap_s: float = 15          # so alt darf die letzte Absenk-Meldung der Regelung beim Stopp sein
    warn_max_s: float = 120         # längste Absenkung, nur für Phasen ohne gemessenes Absenk-Ende
    max_est_run_min: float = 150    # Schätzer meldet spätestens dann 'läuft nicht' (Messdaten: max. ~90 min)
    # Überlauf: Pumpe läuft nach Erreichen von Soll + stop_k noch weiter (Messung Dez. 2026: ~45-110 s).
    overrun_default_s: float = 40   # gilt, bis >= 3 Phasen gemessen sind
    overrun_max_s: float = 240
    # Vorwarnung: kommt Pumpe-aus systematisch früher als 1 min vorher prognostiziert, wird der Vorlauf
    # um diese Verspätung verlängert (Median "Fehler 1 min vorher" der letzten Phasen, nur verlängern).
    warn_bias_min_n: int = 3        # darunter keine Korrektur
    warn_bias_window: int = 10      # so viele letzte Phasen
    warn_bias_max_s: float = 180
    # Energiezähler (z. B. heat-pump-performance: berechnete Wärme, elektrische Energie), optional
    counter_max_age_s: float = 120  # älterer Zählerstand gilt an einer Phasengrenze als unbekannt
    counter_max_step_kwh: float = 30  # größerer Zuwachs je Phase = Zählersprung, wird verworfen
    cop_min_el_kwh: float = 0.05    # darunter kein COP (Auflösung 0.01 kWh)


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
        self.counters = {"heat": None, "el": None}   # Name -> (ts, kWh), letzter gültiger Stand
        self.pending_c = None              # Zählerstände bei Pumpe-aus, für den Nachlauf
        self.hyst_k = None
        self.set_hysteresis(self.cfg.hyst_default_k)
        if history:
            self.set_hysteresis(history.get("hyst_k"))
            self.phases = history.get("phases", [])[-self.cfg.max_phases:]
            for p in self.phases:
                self._restate_hysteresis(p)
            for p in self.phases:
                if p.get("dead_min") is not None and p.get("rate_k_h") is not None:
                    self.est.add_phase(p["dead_min"], p["rate_k_h"], p.get("soll"))

    # --------------------------------------------------------------- Hysterese
    def set_hysteresis(self, k):
        """Hysterese der WP übernehmen; None oder unplausibel = letzter Wert bleibt."""
        if k is None or not self.cfg.hyst_min_k <= k <= self.cfg.hyst_max_k or k == self.hyst_k:
            return
        self.hyst_k = k
        self.bcfg.stop_k = round(k - self.cfg.hyst_offset_k, 2)      # gilt auch für self.est (gleiches Objekt)
        self.bcfg.start_k = round(k + self.cfg.hyst_offset_k, 2)
        for p in self.phases:
            self._refit_hysteresis(p, k)
        if self.phase is not None:            # Wechsel mitten in der Phase: neu rechnen, Überlauf nicht lernen
            self.phase["reach"] = None
            self.phase["no_overrun"] = self.phase["hyst_changed"] = True
            self.latched_off = False

    def _restate_hysteresis(self, p):
        """Alte Phase ohne hyst_k berichtigen, die nach der festen 2-K-Schwelle bewertet wurde, obwohl die WP
        mit größerer Hysterese lief (erkennbar an der Endtemperatur): Überlauf aus der Kurve neu bestimmen."""
        if "hyst_k" in p or p.get("soll") is None or p.get("t_end") is None:
            return
        d = p["t_end"] - p["soll"]
        if not self.cfg.hyst_default_k + 0.5 <= d <= self.cfg.hyst_max_k:
            return
        self._apply_hysteresis(p, float(round(d)))

    def _refit_hysteresis(self, p, k):
        """Phase berichtigen, wenn ihre Endtemperatur zur neuen Hysterese k passt, aber nicht zu der, mit der sie
        bewertet wurde (z. B. manueller Wert war falsch). Lief die WP damals wirklich anders, bleibt sie."""
        if p.get("soll") is None or p.get("t_end") is None:
            return
        if (p.get("curve") or {}).get("soll", p["soll"]) != p["soll"]:       # Sollwert in der Phase gewechselt
            return
        d = p["t_end"] - p["soll"]

        def fits(h):                          # Stopp knapp über der Schwelle (Überlauf); 0.05 = Rundung
            return h - self.cfg.hyst_offset_k - 0.05 <= d < h + 0.5
        if fits(k) and not fits(p.get("hyst_k", self.cfg.hyst_default_k)):
            self._apply_hysteresis(p, k)

    def _apply_hysteresis(self, p, k):
        """Bewertung der Phase auf Hysterese k umstellen; der Prognosefehler zählt danach nicht mehr (hyst_fix)."""
        p["hyst_k"], p["hyst_fix"] = k, True
        p["overrun_s"] = None
        c = p.get("curve") or {}
        if c.get("soll") != p["soll"] or c.get("end") is None:
            return
        thr = p["soll"] + p["hyst_k"] - self.cfg.hyst_offset_k
        reach, prev = None, None
        for t, v in c.get("T", []):
            if v >= thr - 1e-3:               # Kurve ist auf 30 s ausgedünnt -> dazwischen interpolieren
                reach = t if prev is None else prev[0] + (t - prev[0]) * (thr - prev[1]) / (v - prev[1])
                break
            prev = (t, v)
        c["stop_t"], c["reach"] = round(thr, 1), round(reach) if reach is not None else None
        if reach is not None:
            p["overrun_s"] = round(max(c["end"] - reach, 0))

    # ------------------------------------------------------------------ Eingabe
    def update(self, ts, T, soll, pump, comp_bin, power_w, heat_kwh=None, el_kwh=None):
        """Ein Messtakt. None = Wert unbekannt (Zustand bleibt erhalten).

        heat_kwh / el_kwh: optionale Gesamtzähler (Wärme, elektrische Energie). Sie werden nur an den
        Phasengrenzen abgelesen und beeinflussen die Schätzung nicht."""
        self.last_ts = ts
        for name, v in (("heat", heat_kwh), ("el", el_kwh)):
            if v is not None:
                self.counters[name] = (ts, float(v))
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

    def mark_warn(self, ts):
        """Die Regelung hat wegen der Vorwarnung abgesenkt (erster Auslöser je Phase zählt).

        Gilt für die laufende Phase oder, im Nachlauf, für die beendete Phase, die auf den Verdichter-Stopp wartet."""
        tgt = self.phase if self.phase is not None else self.pending
        if tgt is None:
            return
        if tgt.get("warn_ts") is None:
            tgt["warn_ts"] = round(ts)
        tgt["warn_last_ts"] = round(ts)       # wird je Regeltakt nachgezogen, solange die Absenkung gilt

    def _rate_warn(self, rec, stop_ts):
        """Bewertung der Absenkung: s zwischen Auslöser und Leistungsabfall der WP (>0 = vorher, <0 = danach).

        None = keine Absenkung ausgelöst."""
        rec["comp_stop_ts"] = round(stop_ts)
        w = rec.get("warn_ts")
        rec["warn_lead_s"] = round(stop_ts - w) if w is not None else None
        if w is not None:
            rec["warn_held"] = stop_ts - rec.get("warn_last_ts", w) <= self.cfg.warn_gap_s

    def _held(self, p):
        """True, wenn die Absenkung beim WP-Stopp noch aktiv war; None = keine Absenkung oder nicht bewertet."""
        v = p.get("warn_lead_s")
        if v is None:
            return None
        return p["warn_held"] if "warn_held" in p else v <= self.cfg.warn_max_s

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
                    self._rate_warn(self.pending, ts)
                    self._book_energy(self.pending, self.pending_c, self._read_counters(ts), "_tail")
                self.pending = None
                self.pending_c = None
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
                self.pending_c = None
            self.latched_off = False
            self.phase = {"start": ts, "soll": self.soll, "soll_rec": self.soll, "t_start": self.T, "lag_start_s": lag,
                          "run_start": run_start, "T": [(ts, self.T)] if self.T is not None else [],
                          "preds": [], "P": [], "p_sum": 0.0, "p_n": 0, "reach": None,
                          "c0": self._read_counters(ts)}
        elif not pump and self.phase is not None:
            self._finish_phase(ts)

    # ---------------------------------------------------------------- Energie
    def _read_counters(self, ts):
        """Zählerstände für eine Phasengrenze; zu alt oder nie gelesen = None."""
        out = {}
        for name, c in self.counters.items():
            out[name] = c[1] if c is not None and ts - c[0] <= self.cfg.counter_max_age_s else None
        return out

    def _delta(self, a, b):
        if a is None or b is None:
            return None
        d = b - a
        if d < -1e-6 or d > self.cfg.counter_max_step_kwh:   # Rücksprung/Reset oder Sprung
            return None
        return round(max(d, 0.0), 3)

    def _book_energy(self, rec, c_from, c_to, suffix=""):
        """Wärme, elektrische Energie und COP zwischen zwei Zählerständen in rec eintragen."""
        if not c_from or not c_to:
            return
        heat = self._delta(c_from.get("heat"), c_to.get("heat"))
        el = self._delta(c_from.get("el"), c_to.get("el"))
        if heat is not None:
            rec["heat" + suffix + "_kwh"] = heat
        if el is not None:
            rec["el" + suffix + "_kwh"] = el
        if not suffix and heat is not None and el is not None and el >= self.cfg.cop_min_el_kwh:
            rec["cop"] = round(heat / el, 2)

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

    def _overrun_samples(self):
        return [p["overrun_s"] for p in self.phases[-12:] if p.get("overrun_s") is not None]

    def _overrun_est(self):
        o = self._overrun_samples()
        v = median(o) if len(o) >= 3 else self.cfg.overrun_default_s
        return min(max(v, 0.0), self.cfg.overrun_max_s)

    def _warn_bias_samples(self):
        # hyst_fix: Prognose lief mit falscher Schwelle, der Fehler sagt nichts über die heutige Prognose
        ps = [p for p in self.phases if not p.get("hyst_fix")][-self.cfg.warn_bias_window:]
        return [p["pred_err_s"]["60"] for p in ps if (p.get("pred_err_s") or {}).get("60") is not None]

    def warn_bias_s(self):
        """Zusätzlicher Vorlauf der Vorwarnung (s): typische Verspätung der Prognose 1 min vor Pumpe-aus.

        Die Prognosen selbst bleiben unkorrigiert, damit der gemessene Fehler nicht von der Korrektur abhängt."""
        e = self._warn_bias_samples()
        if len(e) < self.cfg.warn_bias_min_n:
            return 0
        return round(min(max(-median(e), 0.0), self.cfg.warn_bias_max_s))

    def _track_phase(self, ts, power_w):
        ph = self.phase
        if self.soll != ph["soll"]:
            self._change_soll(ts)
        if (ph["reach"] is None and self.T is not None and ph["soll"] is not None
                and self.T >= ph["soll"] + self.bcfg.stop_k - 1e-3):
            ph["reach"] = ts                  # Abschaltschwelle erstmals erreicht
        if self.T is not None and (not ph["T"] or ts - ph["T"][-1][0] >= 10):
            ph["T"].append((ts, self.T))
        if power_w is not None and (not ph["P"] or ts - ph["P"][-1][0] >= 10):
            ph["P"].append((ts, power_w))
        if power_w is not None and ts - ph["start"] >= 60:
            ph["p_sum"] += power_w
            ph["p_n"] += 1
        pred = self._predict(ts)
        if pred and (not ph["preds"] or ts - ph["preds"][-1][0] >= 10):
            ph["preds"].append((ts, pred["pump_off_ts"], pred["comp_stop_ts"]))

    def _change_soll(self, ts):
        """Sollwert-Wechsel während der Phase (die LWZ meldet ihn oft erst Sekunden nach Pumpe-an).

        Die Prognose folgt immer dem aktuellen Sollwert. Gelernt und gespeichert wird soll_rec: eine späte
        Absenkung (Ende des Zeitfensters) soll die Phase nicht in die falsche Klasse schieben."""
        ph = self.phase
        if ph["soll_rec"] is None or ts - ph["start"] <= self.cfg.soll_settle_s or self.soll > ph["soll_rec"]:
            ph["soll_rec"] = self.soll
        lowered = ph["soll"] is not None and self.soll < ph["soll"]
        ph["soll"] = self.soll
        ph["reach"] = None
        self.latched_off = False              # ein 'Ende' aus dem alten Sollwert zurücknehmen
        # Liegt T durch eine Absenkung schon über der neuen Schwelle, ist der Überlauf nicht messbar
        ph["no_overrun"] = bool(ph.get("hyst_changed")) or (
                            lowered and self.T is not None and self.T >= self.soll + self.bcfg.stop_k - 1e-3
                            and ts - ph["start"] > self.cfg.soll_settle_s)

    def _predict(self, ts):
        ph = self.phase
        if ph is None or self.T is None or ph["soll"] is None or ph["t_start"] is None:
            return None
        elapsed = (ts - ph["start"]) / 60
        slope = _slope_k_per_h(self.samples, ts) or 0.0
        overrun = self._overrun_est()
        if ph["reach"] is not None:           # Schwelle erreicht: Pumpe aus nach gelerntem Überlauf
            off = max(ph["reach"] + overrun, ts)
        else:
            off = ts + self.est.remaining_min(self.T, ph["soll"], elapsed, slope, ph["t_start"]) * 60 + overrun
        rem = (off - ts) / 60
        klass = self._class(ph["lag_start_s"])
        tail = self._tail_est(klass)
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
            cand = [p for t, p, _ in ph["preds"] if t <= ts - lead]
            if cand:
                errs[str(lead)] = round(cand[-1] - ts)           # Vorhersage Pumpe-aus minus tatsächlich
        overrun = ts - ph["reach"] if ph.get("reach") is not None and not ph.get("no_overrun") else None
        curve = self._curve(ph, self.cfg.curve_step_s, end=ts)
        rec = {"start": round(ph["start"]), "end": round(ts), "dur_min": round(dur / 60, 1),
               "soll": ph["soll_rec"], "t_start": round(t0, 1) if t0 is not None else None, "t_end": round(t_end, 1),
               "dead_min": round(dead, 1) if dead is not None else None,
               "rate_k_h": round(rate, 1) if rate is not None else None,
               "lag_start_s": round(ph["lag_start_s"]) if ph["lag_start_s"] is not None else None,
               "klass": self._class(ph["lag_start_s"]),
               "p_mean_w": round(ph["p_sum"] / ph["p_n"]) if ph["p_n"] else None,
               "tail_s": None, "pred_err_s": errs,
               "overrun_s": round(overrun) if overrun is not None and overrun <= 600 else None,
               "warn_ts": ph.get("warn_ts"), "hyst_k": self.hyst_k, "curve": curve}
        if ph.get("warn_last_ts") is not None:
            rec["warn_last_ts"] = ph["warn_last_ts"]
        if ph.get("hyst_changed"):
            rec["hyst_fix"] = True
        c1 = self._read_counters(ts)
        self._book_energy(rec, ph.get("c0"), c1)
        if dead is not None and rate is not None:
            self.est.add_phase(dead, rate, ph["soll_rec"])
        self.phases.append(rec)
        self.phases = self.phases[-self.cfg.max_phases:]
        if self.comp:
            rec["_end"] = ts                  # wartet auf Verdichter-Stopp (Nachlauf)
            self.pending = rec
            self.pending_c = c1
        else:
            rec["tail_s"] = 0                 # Verdichter war schon aus
            off = self.comp_off_since
            self._rate_warn(rec, off if off is not None and off >= ph["start"] else ts)

    # ---------------------------------------------------------------- Kurven
    def _curve(self, ph, step, end=None):
        """Verlauf einer Phase für Diagramme; Zeiten in s ab Pumpe-an, ausgedünnt auf `step`.

        T: [t, °C], P: [t, W], pred: [t, Prognose Pumpe-aus, Prognose Verdichter-Stopp]."""
        s0 = ph["start"]

        def thin(pts):
            out = []
            for p in pts:
                if not out or p[0] - out[-1][0] >= step:
                    out.append(p)
            if pts and out[-1] is not pts[-1]:
                out.append(pts[-1])
            return out

        soll = ph["soll"]
        c = {"soll": soll, "stop_t": round(soll + self.bcfg.stop_k, 1) if soll is not None else None,
             "t_start": round(ph["t_start"], 1) if ph["t_start"] is not None else None,
             "reach": round(ph["reach"] - s0) if ph.get("reach") is not None else None,
             "T": [[round(t - s0), round(v, 2)] for t, v in thin(ph["T"])],
             "P": [[round(t - s0), round(v)] for t, v in thin(ph["P"])],
             "pred": [[round(t - s0), round(a - s0), round(b - s0)] for t, a, b in thin(ph["preds"])]}
        if end is not None:
            c["end"] = round(end - s0)
        return c

    def phase_detail(self, start):
        """Abgeschlossene Phase mit Kurve, gesucht über ihren Start (s)."""
        for p in reversed(self.phases):
            if p.get("start") == start:
                return self._public(p)
        return None

    def _public(self, p, skip=()):
        """Phase für die Oberfläche, samt Urteil, ob die Absenkung bis zum WP-Stopp hielt."""
        d = {k: v for k, v in p.items() if not k.startswith("_") and k not in skip}
        if p.get("warn_lead_s") is not None:
            d["warn_held"] = self._held(p)
        return d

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
                # Überlauf nach Erreichen der Abschaltschwelle; < 3 = Festwert
                "overrun_s": round(self._overrun_est()), "overrun_n": len(self._overrun_samples()),
                # Verlängerung des Vorwarn-Vorlaufs aus dem Fehler 1 min vorher; n < warn_bias_min_n = keine
                "warn_bias_s": self.warn_bias_s(), "warn_bias_n": len(self._warn_bias_samples()),
                "phases": len(self.phases), **self._energy_stats(), **self._warn_stats()}

    def _warn_stats(self):
        """Absenkung vor/nach dem Leistungsabfall der WP über die letzten bewerteten Phasen.

        before = vorher ausgelöst und beim Stopp noch aktiv, expired = vorher ausgelöst, aber schon abgelaufen."""
        ev = [p for p in self.phases[-30:] if "warn_lead_s" in p]
        leads = [p["warn_lead_s"] for p in ev if p["warn_lead_s"] is not None]
        ok = [p for p in ev if p["warn_lead_s"] is not None and p["warn_lead_s"] > 0]
        held = sum(bool(self._held(p)) for p in ok)
        return {"warn_eval_n": len(ev), "warn_before_n": held, "warn_expired_n": len(ok) - held,
                "warn_after_n": sum(v <= 0 for v in leads), "warn_none_n": len(ev) - len(leads),
                "warn_lead_median_s": round(median(leads)) if leads else None}

    def _energy_stats(self):
        """Median Wärme / COP je Phase aus den Zählern (nur Statistik, keine Rückwirkung auf die Schätzung)."""
        h = [p["heat_kwh"] for p in self.phases[-12:] if p.get("heat_kwh") is not None]
        c = [p["cop"] for p in self.phases[-12:] if p.get("cop") is not None]
        return {"heat_kwh": round(median(h), 2) if h else None, "heat_n": len(h),
                "cop": round(median(c), 2) if c else None, "cop_n": len(c)}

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
        """Zum Speichern; interne Felder (_…) gehören nicht dazu."""
        return {"hyst_k": self.hyst_k,
                "phases": [{k: v for k, v in p.items() if not k.startswith("_")}
                           for p in self.phases[-self.cfg.max_phases:]]}

    def snapshot(self, ts):
        T, soll = self.T, self.soll
        slope = _slope_k_per_h(self.samples, ts)
        s = {"ts": ts, "T": T, "soll": soll, "hyst_k": self.hyst_k, "power_w": self.power, "comp_on": self.comp,
             "pump_on": self.phase is not None, "slope_k_h": round(slope, 1) if slope is not None else None,
             "state": "WW-Bereitung" if self.phase else ("Verdichter (ohne WW)" if self.comp else "Bereitschaft"),
             "learned": self.learned(), "accuracy": self.accuracy()}
        if soll is not None:
            s["start_threshold"] = round(soll - self.bcfg.start_k, 1)
            s["stop_threshold"] = round(soll + self.bcfg.stop_k, 1)
            if not self.phase:     # erwartete Dauer einer Phase, die jetzt startet
                dead, rate = self.est._dead(soll), self.est._rate(soll)
                s["expected_total_min"] = round(dead + (self.bcfg.start_k + self.bcfg.stop_k) / rate * 60
                                                + self._overrun_est() / 60, 1)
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
            cv = self._curve(self.phase, 10)
            cv["start"] = round(self.phase["start"])
            cv["now"] = round(ts - self.phase["start"])
            if pr and self.T is not None and cv["stop_t"] is not None:
                # Hochrechnung: von jetzt bis zur Abschaltschwelle (erreicht = Pumpe-aus minus Überlauf)
                reach = self.phase["reach"] if self.phase["reach"] is not None else pr["pump_off_ts"] - self._overrun_est()
                cv["proj"] = [[cv["now"], round(self.T, 2)], [round(max(reach, ts) - self.phase["start"]), cv["stop_t"]]]
                cv["pump_off"] = round(pr["pump_off_ts"] - self.phase["start"])
                cv["comp_stop"] = round(pr["comp_stop_ts"] - self.phase["start"])
            s["phase"]["curve"] = cv
        run, rem = self.running_estimate(ts)
        s["est_running"], s["est_remaining_min"] = run, (round(rem, 1) if rem is not None else None)
        s["est_reason"] = self.est_reason
        s["durations"] = self._duration_stats()
        s["last_phases"] = [dict(self._public(p, skip=("curve",)), has_curve="curve" in p)
                            for p in self.phases[-10:][::-1]]
        return s
