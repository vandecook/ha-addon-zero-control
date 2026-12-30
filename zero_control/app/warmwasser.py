"""Warmwasser-Schätzer und Vorregelung: reine Funktionen, ohne HA-Abhängigkeit.

Idee: statt fester Zeitfenster (z. B. Soll 47 °C von 09:22-14:32) wird der Soll-Wert
aus dem erwarteten Bedarf der nächsten Stunden abgeleitet. Die Aufheizdauer wird aus
der zuletzt gemessenen Aufheizrate geschätzt, damit rechtzeitig vor dem Bedarf geladen wird.
"""
from dataclasses import dataclass, field
from statistics import median

CP_KWH_PER_L_K = 1.163 / 1000  # kWh je Liter und Kelvin


@dataclass
class WWConfig:
    volume_l: float = 200
    t_cold: float = 10
    t_mix: float = 40            # Mischwasser-Temperatur am Zapfpunkt
    t_min: float = 38            # darunter gilt der Speicher als leer
    hyst_start_k: float = 2.5    # WP startet bei Soll - 2.5 (aus Messdaten)
    hyst_stop_k: float = 2.0     # WP stoppt bei Soll + 2.0
    soll_low: float = 42         # Grundniveau, wenn nichts nötig ist
    soll_high: float = 50        # Obergrenze (Überschuss-Laden)
    lookahead_h: float = 3.0     # Bedarf der nächsten Stunden
    safety: float = 1.5          # Faktor auf erwarteten Bedarf
    reserve_floor_l: float = 20  # immer mindestens so viel Reserve (L @ t_mix)
    standby_k_per_h: float = 0.5 # Bereitschaftsverlust (nur für Vorhalt)
    default_rate_k_per_h: float = 8.0
    charge_step_k: float = 3.0   # Mindest-Ladehub über den Bedarfswert (gegen Takten)


def reserve_liters(t: float, c: WWConfig) -> float:
    """Entnehmbare Menge Mischwasser bis zur Nutzgrenze (durchmischter Speicher, konservativ)."""
    return max(0.0, c.volume_l * (t - c.t_min) / (c.t_mix - c.t_cold))


def liters_to_dt(liters: float, c: WWConfig) -> float:
    """Temperaturabfall des Speichers durch eine Entnahme."""
    return liters * (c.t_mix - c.t_cold) / c.volume_l


def heat_energy_kwh(t_from: float, t_to: float, c: WWConfig) -> float:
    return max(t_to - t_from, 0.0) * c.volume_l * CP_KWH_PER_L_K


@dataclass
class HeatRateEstimator:
    """Median der letzten Aufheizraten (K/h). Robust gegen Ausreißer und Kurzläufe."""
    window: int = 6
    rates: list = field(default_factory=list)

    def add_phase(self, t_start: float, t_peak: float, minutes: float):
        if minutes >= 10 and t_peak - t_start >= 1.5:
            self.rates.append((t_peak - t_start) / (minutes / 60))
            self.rates = self.rates[-self.window:]

    def rate(self, default: float) -> float:
        return median(self.rates) if self.rates else default


def time_to_heat_min(t_now: float, t_target: float, rate_k_per_h: float) -> float:
    if t_target <= t_now:
        return 0.0
    return (t_target - t_now) / max(rate_k_per_h, 0.5) * 60


class DemandProfile:
    """Erwarteter Bedarf je Stunde (L @ t_mix), gelernt aus bisherigen Entnahmen."""

    def __init__(self, prior_l_per_day: float = 60.0, prior_weight_days: float = 1.0):
        shape = [0.2] * 5 + [1, 2, 1.5, 0.8, 0.5, 0.5, 0.8, 1, 0.8, 0.6, 0.6, 0.8, 1.2, 2, 2.5, 2, 1.2, 0.8, 0.4]
        s = sum(shape)
        self.sum = [prior_weight_days * prior_l_per_day * x / s for x in shape]
        self.days = prior_weight_days

    def add_day(self, hourly_l: list):
        for h in range(24):
            self.sum[h] += hourly_l[h]
        self.days += 1

    def expected(self, hour_float: float, horizon_h: float) -> float:
        """Erwartete Entnahme im Zeitraum [hour_float, hour_float+horizon_h)."""
        tot, t, end = 0.0, hour_float, hour_float + horizon_h
        while t < end - 1e-9:
            h = int(t) % 24
            seg = min(int(t) + 1, end) - t
            tot += self.sum[h] / self.days * seg
            t += seg
        return tot


@dataclass
class Decision:
    soll: float
    reason: str
    need_l: float
    t_need: float
    eta_min: float
    charging: bool


def decide(t_now: float, hour_float: float, rate_k_per_h: float, profile: DemandProfile,
           surplus: bool, charging: bool, c: WWConfig) -> Decision:
    """Soll-Wert für die WW-Bereitung (Vorregelung ohne Zeitfenster).

    Zustandsbehaftet über `charging`: Laden startet erst, wenn T unter den Bedarfswert fällt,
    und läuft dann um mindestens `charge_step_k` darüber hinaus (verhindert Takten).
    """
    t_cap = c.soll_high + c.hyst_stop_k
    need = c.safety * profile.expected(hour_float, c.lookahead_h) + c.reserve_floor_l
    t_need = min(c.t_min + need * (c.t_mix - c.t_cold) / c.volume_l + c.standby_k_per_h * c.lookahead_h, t_cap)
    t_target = min(t_need + c.charge_step_k, t_cap)

    reason = None
    if surplus and t_now < t_cap - 1:
        t_target, reason, charging = t_cap, "laden (Überschuss)", True
    elif charging and t_now < t_target:
        reason = "laden (Bedarf)"
    elif not charging and t_now < t_need:
        reason, charging = "laden (Bedarf)", True
    else:
        charging = False
    if not charging:
        return Decision(c.soll_low, "halten", need, t_need, 0.0, False)
    # WP startet bei T < Soll - hyst_start und stoppt bei Soll + hyst_stop
    soll = min(max(t_target - c.hyst_stop_k, t_now + c.hyst_start_k + 0.1, c.soll_low), c.soll_high)
    return Decision(soll, reason, need, t_need, time_to_heat_min(t_now, t_target, rate_k_per_h), True)


# ---------------------------------------------------------------------------
# Vorsteuerung der WR-Leistung während der WW-Bereitung
# ---------------------------------------------------------------------------
@dataclass
class BoostConfig:
    p_comp_w: float = 1300         # elektrische Verdichterleistung (E10-Messung: 1.0-1.5 kW, wird gelernt)
    # Schaltschwellen bei 2 K Hysterese; WWObserver.set_hysteresis passt sie an die WP an
    stop_k: float = 1.9            # Pumpe aus bei Soll + Hysterese - 0.1 K (Messdaten)
    start_k: float = 2.1           # Pumpe an bei Soll - Hysterese - 0.1 K (Messdaten)
    tail_mixed_s: float = 60       # Verdichter läuft nach Pumpe-aus noch ~60 s (WW auf laufendem Heizlauf)
    tail_wwonly_s: float = 0       # reiner WW-Lauf: Verdichter stoppt mit dem Pumpensignal
    wwonly_max_lag_s: float = 30   # Pumpe startet <=30 s nach Verdichter -> reiner WW-Lauf
    off_lead_s: float = 60         # Boost so viel früher beenden (Signal-/WR-Verzögerung)
    default_dead_min: float = 10   # Fühler reagiert erst nach ~5-12 min auf die Pumpe
    default_rate_k_per_h: float = 14


@dataclass
class StopEstimator:
    """Sagt die Restzeit der WW-Bereitung voraus (Abschaltzeitpunkt).

    - Solange der Fühler noch nicht reagiert hat (Totzeit): Dauer aus den letzten Phasen.
    - Danach: Restzeit aus (Soll + stop_k - T) / Steigung. Die Steigung wird nach unten durch
      `live_floor` * gelernte Rate begrenzt, weil der Fühler anfangs erst langsam anläuft.
    Rate und Totzeit werden getrennt nach Betriebsart gelernt (Soll >= `day_soll`: Tag, sonst Nacht).
    """
    cfg: BoostConfig = field(default_factory=BoostConfig)
    dead: list = field(default_factory=list)       # (klasse, wert)
    rates: list = field(default_factory=list)      # (klasse, wert)
    window: int = 6
    live_floor: float = 0.8
    day_soll: float = 46.0

    def _klass(self, soll):
        return None if soll is None else ("tag" if soll >= self.day_soll else "nacht")

    def add_phase(self, dead_min: float, rate_k_per_h: float, soll: float = None):
        if 3 <= dead_min <= 40 and 3 <= rate_k_per_h <= 30:
            k = self._klass(soll)
            self.dead = (self.dead + [(k, dead_min)])[-4 * self.window:]
            self.rates = (self.rates + [(k, rate_k_per_h)])[-4 * self.window:]

    def _pick(self, items, soll, default):
        k = self._klass(soll)
        same = [v for kk, v in items if kk == k and k is not None][-self.window:]
        if len(same) >= 2:
            return median(same)
        allv = [v for _, v in items][-self.window:]
        return median(allv) if allv else default

    def _dead(self, soll=None):
        return self._pick(self.dead, soll, self.cfg.default_dead_min)

    def _rate(self, soll=None):
        return self._pick(self.rates, soll, self.cfg.default_rate_k_per_h)

    def remaining_min(self, t_now: float, soll: float, elapsed_min: float,
                      slope_k_per_h: float, t_at_start: float) -> float:
        thr = soll + self.cfg.stop_k
        if t_now >= thr:
            return 0.0
        rate_h, dead = self._rate(soll), self._dead(soll)
        if elapsed_min < dead and slope_k_per_h < 2.0:
            total = dead + (thr - t_at_start) / rate_h * 60
            return max(total - elapsed_min, 1.0)
        rate = slope_k_per_h if slope_k_per_h > 0 else rate_h
        rate = min(max(rate, self.live_floor * rate_h), 2.0 * rate_h)
        return (thr - t_now) / rate * 60


@dataclass
class PowerLearner:
    """Lernt die WW-Leistung aus dem Sprung der Hauslast beim Start der Bereitung."""
    samples: list = field(default_factory=list)

    def add(self, load_before_w: float, load_during_w: float):
        d = load_during_w - load_before_w
        if 200 <= d <= 3000:
            self.samples = (self.samples + [d])[-8:]

    def power(self, default: float) -> float:
        return median(self.samples) if self.samples else default


def boost_w(comp_on: bool, pump_on: bool, since_pump_off_s, remaining_min: float,
            lag_start_s: float, cfg: BoostConfig, p_comp_w: float) -> float:
    """Zusatz-WR-Leistung (W) solange der Verdichter läuft, endet vor dem vorhergesagten Verdichter-Stopp.

    comp_on          Verdichter läuft (Leistung > ~500 W bzw. Binärsensor)
    pump_on          WW-Pumpe läuft
    since_pump_off_s Sekunden seit Pumpe-aus (None, solange die Pumpe nicht aus war)
    remaining_min    Restzeit der WW-Bereitung (StopEstimator), nur bei pump_on relevant
    lag_start_s      Sekunden zwischen Verdichterstart und Pumpenstart (steuert den Nachlauf)
    """
    if not comp_on:
        return 0.0
    tail = cfg.tail_mixed_s if lag_start_s > cfg.wwonly_max_lag_s else cfg.tail_wwonly_s
    if pump_on:
        to_stop = remaining_min * 60 + tail
    elif since_pump_off_s is not None:
        to_stop = max(tail - since_pump_off_s, 0.0)
    else:
        return p_comp_w   # Verdichter läuft ohne WW (Heizen): Ende nicht vorhersagbar
    return 0.0 if to_stop <= cfg.off_lead_s else p_comp_w
