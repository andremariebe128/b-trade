"""Agent Marche : les conditions permettent-elles de trader maintenant ?

Avec un cron GitHub, le passage peut arriver en retard, pendant le week-end ou
sur un serveur dont le fuseau a ete mal detecte. Cet agent verifie la
fraicheur des donnees avant que quiconque ne decide quoi que ce soit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from ..config import AgentsConfig
from ..indicators import ATR
from ..models import Candle
from .verdict import Verdict

# Marge toleree pour une bougie « dans le futur » (derive d'horloge).
FUTURE_TOLERANCE = timedelta(minutes=5)


@dataclass
class MarketView:
    verdict: Verdict
    last_candle: Candle | None
    candle_close_time: datetime | None
    age_minutes: float | None
    atr_pips: float | None
    spread_pips: float | None
    data_fresh: bool


def weekend_closed(now: datetime) -> bool:
    """Forex ferme du vendredi 22:00 UTC au dimanche 22:00 UTC (approximation)."""
    wd, hour = now.weekday(), now.hour + now.minute / 60.0
    return wd == 5 or (wd == 4 and hour >= 22.0) or (wd == 6 and hour < 22.0)


class MarketAgent:
    def __init__(
        self,
        cfg: AgentsConfig,
        *,
        timeframe_minutes: int,
        pip_size: float,
        max_spread_pips: float,
        atr_period: int = 14,
    ) -> None:
        self.cfg = cfg
        self.tf = timedelta(minutes=timeframe_minutes)
        self.pip_size = pip_size
        self.max_spread_pips = max_spread_pips
        self.atr_period = atr_period

    def assess(
        self,
        candles: list[Candle],
        now: datetime,
        spread_pips: float | None,
    ) -> MarketView:
        v = Verdict("Marche")
        cfg = self.cfg

        if not candles:
            v.block("aucune bougie disponible")
            return MarketView(v, None, None, None, None, spread_pips, False)

        last = candles[-1]
        close_time = last.time + self.tf
        age = (now - close_time).total_seconds() / 60.0
        max_age = cfg.stale_candle_bars * self.tf.total_seconds() / 60.0  # 0 = desactive
        fresh = True

        if close_time - now > FUTURE_TOLERANCE:
            # Typiquement : fuseau serveur MT5 mal detecte (voir mt5.server_utc_offset).
            v.block(
                f"horodatage de bougie dans le futur ({close_time:%H:%M} UTC > "
                f"{now:%H:%M} UTC) : fuseau serveur MT5 douteux"
            )
            fresh = False
        elif max_age > 0 and age > max_age:
            if weekend_closed(now):
                v.block("marche ferme (week-end)")
            else:
                v.block(
                    f"donnees perimees : derniere bougie close il y a {age:.0f} min "
                    f"(limite {max_age:.0f})"
                )
            fresh = False
        else:
            v.notes.append(f"derniere bougie close il y a {max(age, 0):.0f} min")

        if spread_pips is not None and spread_pips > self.max_spread_pips:
            v.block(f"spread {spread_pips:.1f} pips > max {self.max_spread_pips:.1f}")

        hour = now.hour + now.minute / 60.0
        if cfg.trade_hours_utc:
            start, end = float(cfg.trade_hours_utc[0]), float(cfg.trade_hours_utc[1])
            if not start <= hour < end:
                v.block(f"hors session ({start:g}h-{end:g}h UTC)")

        if now.weekday() == 4:
            if cfg.friday_no_entry_hour_utc and hour >= cfg.friday_no_entry_hour_utc:
                v.block(f"vendredi apres {cfg.friday_no_entry_hour_utc:g}h UTC : plus d'entree")
            if cfg.friday_flatten_hour_utc and hour >= cfg.friday_flatten_hour_utc:
                v.force_flatten(f"vendredi apres {cfg.friday_flatten_hour_utc:g}h UTC : cloture avant le week-end")

        atr = ATR(self.atr_period)
        value = None
        for c in candles:
            value = atr.update(c.high, c.low, c.close)
        atr_pips = value / self.pip_size if value else None
        if atr_pips is not None:
            if cfg.min_atr_pips and atr_pips < cfg.min_atr_pips:
                v.block(f"marche trop calme (ATR {atr_pips:.1f} < {cfg.min_atr_pips:g} pips)")
            if cfg.max_atr_pips and atr_pips > cfg.max_atr_pips:
                v.block(f"marche trop nerveux (ATR {atr_pips:.1f} > {cfg.max_atr_pips:g} pips)")
            v.data["atr_pips"] = round(atr_pips, 2)

        return MarketView(v, last, close_time, age, atr_pips, spread_pips, fresh)
