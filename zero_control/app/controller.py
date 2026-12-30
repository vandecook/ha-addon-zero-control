"""Regelkern: reine Funktionen, ohne HA-Abhängigkeit (gut testbar)."""
from dataclasses import dataclass, field

# Ein gesendetes Limit zeigt sich erst nach dieser Zeit in AMIS Out (Funk, WR-Rampe, Messung): frühestens / spätestens.
# Am 29.12.2026 gemessen etwa 2,3 s; das Fenster deckt Schwankungen ab.
LIMIT_EFFECT_MIN_S = 1.5
LIMIT_EFFECT_MAX_S = 5.0


@dataclass
class Config:
    grid_limit_w: float = 800        # harte Obergrenze Netzbetreiber (AMIS Out)
    safety_margin_w: float = 50      # Sicherheitsbereich unter der harten Grenze
    target_feed_in_w: float = 0      # Regelziel Einspeisung (0 = Nulleinspeisung, negativ = so viel Bezug)
    inverter_min_w: float = 100
    inverter_max_w: float = 1600
    ramp_up_w_per_step: float = 200
    ramp_up_delay_s: float = 10
    ww_reduce_pct: float = 75        # bei angekündigter WP-Abschaltung: Senkung um diesen Anteil der WP-Leistung
    deadband_w: float = 10           # Totband: Änderungen bis zu diesem Betrag nicht senden (0 = aus)


@dataclass
class Measurements:
    grid_out_w: float                # Einspeisung ins Netz (>=0)
    grid_in_w: float                 # Bezug aus dem Netz (>=0)
    inverter_ac_w: float             # AC-Leistung der geregelten WR (HMS-1600)
    uncontrolled_ac_w: float = 0.0   # AC-Leistung ungeregelter WR (HMS-400), nur Bilanz
    observed_loads_w: dict = field(default_factory=dict)  # WP, Klima ... (nur Beobachtung)
    announced_drop_w: float = 0.0    # WP-Leistung, die laut WW-Schätzer gleich wegfällt (0 = keine Ankündigung)
    limit_in_force_w: float | None = None  # Limit, das bei der AMIS-Messung wirkte (limit_in_force); None = unbekannt


@dataclass
class Decision:
    limit_w: float
    house_load_w: float
    net_out_w: float                 # intern: Einspeisung positiv (Out − In)
    reason: str

    @property
    def grid_w(self) -> float:
        """Netz-Saldo für Anzeige und Log: Bezug positiv, Einspeisung negativ (In − Out)."""
        return -self.net_out_w


def house_load(m: Measurements) -> float:
    """Hausverbrauch aus Bilanz: WR-Leistung (HMS-1600 + HMS-400, Noah hängt DC am 1600) - Netto-Einspeisung."""
    net_out = m.grid_out_w - m.grid_in_w
    return max(m.inverter_ac_w + m.uncontrolled_ac_w - net_out, 0.0)


def limit_in_force(sent, measured_at: float) -> float | None:
    """Kleinstes Limit, das bei der AMIS-Messung um measured_at gewirkt haben kann; None = keines bekannt.

    sent: gesendete Limits als (Zeitpunkt, W), älteste zuerst. Welches genau wirkte, ist wegen des schwankenden Verzugs
    offen, daher zählt das kleinste im Fenster samt dem, das zu dessen Beginn schon galt."""
    before, window = None, []
    for ts, watts in sent:
        if ts <= measured_at - LIMIT_EFFECT_MAX_S:
            before = watts
        elif ts <= measured_at - LIMIT_EFFECT_MIN_S:
            window.append(watts)
    if before is not None:
        window.append(before)
    return min(window, default=None)


def decide(m: Measurements, cfg: Config, prev_limit_w: float,
           seconds_since_change: float) -> Decision:
    net_out = m.grid_out_w - m.grid_in_w
    load = house_load(m)
    # Regelziel, aber nie über (harte Grenze - Sicherheitsbereich)
    ceiling = min(cfg.target_feed_in_w, cfg.grid_limit_w - cfg.safety_margin_w)
    # Angekündigte WP-Abschaltung: so rechnen, als wäre der gewichtete WP-Anteil schon weg
    announced = m.announced_drop_w > 0
    cut = min(max(cfg.ww_reduce_pct, 0.0), 100.0) / 100 * max(m.announced_drop_w, 0.0)
    # Soll-Erzeugung gesamt = Hauslast + Ziel-Einspeisung; Anteil der ungeregelten WR abziehen
    target = ceiling + load - cut - m.uncontrolled_ac_w
    # Harte Grenze: AMIS Out selbst, nicht der Saldo (Bezug auf anderen Phasen hebt sie nicht auf).
    # Der WR erhöht Out höchstens um seine Mehrleistung. Bezogen wird auf die gemessene WR-Leistung, nicht auf das
    # letzte Limit: So bleibt Out auch dann unter der Grenze, wenn der WR erst später bis zum Limit hochfährt.
    # Die WR-Messung ist aber einige Sekunden älter als Out. Nach einer Absenkung ist sie noch hoch, Out schon niedrig:
    # Dann zählt das Limit, das bei der Out-Messung wirkte. Der kleinere Wert lockert die Grenze nie.
    inv_at_out = m.inverter_ac_w if m.limit_in_force_w is None else min(m.inverter_ac_w, m.limit_in_force_w)
    out_cap = inv_at_out + cfg.grid_limit_w - cfg.safety_margin_w - m.grid_out_w
    limited = out_cap < min(target, cfg.inverter_max_w)
    target = min(max(min(target, out_cap), cfg.inverter_min_w), cfg.inverter_max_w)

    # Notbremse: AMIS Out über dem Limit -> sofort senken, ohne Totband. Liegt auch der Saldo darüber,
    # zusätzlich um die Überschreitung (+Reserve) unter das letzte Limit.
    if m.grid_out_w > cfg.grid_limit_w:
        new = min(target, prev_limit_w)
        if net_out > cfg.grid_limit_w:
            new = min(new, max(prev_limit_w - (net_out - ceiling), cfg.inverter_min_w))
        return Decision(new, load, net_out, "NOTBREMSE: AMIS Out > Limit")

    # Totband: Kleinständerungen nicht senden; wirkt in beide Richtungen, nie auf die Notbremse.
    # Verglichen wird mit dem zuletzt gesendeten Limit, langsame Drift wird also nachgezogen.
    if 0 < abs(target - prev_limit_w) <= cfg.deadband_w:
        return Decision(prev_limit_w, load, net_out, "halten (Totband)")

    if target < prev_limit_w:  # runter sofort
        if limited:
            return Decision(target, load, net_out, "runter (AMIS Out an der Grenze)")
        return Decision(target, load, net_out,
                        f"runter (WP-Abschaltung angekündigt, -{cut:.0f} W)" if announced else "runter (Last gesunken)")

    if announced:  # bis die WP wirklich aus ist, nicht anheben
        return Decision(prev_limit_w, load, net_out, "halten (WP-Abschaltung angekündigt)")

    if target > prev_limit_w:  # rauf gedämpft
        if seconds_since_change < cfg.ramp_up_delay_s:
            return Decision(prev_limit_w, load, net_out, "halten (Anstiegsverzögerung)")
        new = min(target, prev_limit_w + cfg.ramp_up_w_per_step)   # target ist schon durch out_cap begrenzt
        return Decision(new, load, net_out, "rauf (Rampe)")

    return Decision(prev_limit_w, load, net_out, "unverändert")
