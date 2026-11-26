"""Strategie de croisement d'EMA."""

from __future__ import annotations

from ..indicators import ATR, EMA
from ..models import Signal
from .base import BarContext, Strategy, _period


class EmaCrossStrategy(Strategy):
    name = "ema_cross"
    description = "Suivi de tendance : croisement EMA rapide / lente."
    default_params = {
        "fast": 12,
        "slow": 26,
        "atr_period": 14,
        "atr_stop_mult": 1.5,
    }

    def __init__(self, **params) -> None:
        super().__init__(**params)
        self.fast = EMA(_period(self.params["fast"], "fast"))
        self.slow = EMA(_period(self.params["slow"], "slow"))
        self.atr = ATR(_period(self.params["atr_period"], "atr_period"))
        self.atr_stop_mult = float(self.params["atr_stop_mult"])
        if self.atr_stop_mult < 0:
            raise ValueError("atr_stop_mult doit etre >= 0")
        if self.fast.period >= self.slow.period:
            raise ValueError("fast doit etre < slow")

    def on_bar(self, ctx: BarContext) -> Signal | None:
        bar = ctx.candle
        fast = self.fast.update(bar.close)
        slow = self.slow.update(bar.close)
        atr = self.atr.update(bar.high, bar.low, bar.close)
        if fast is None or slow is None:
            return None

        stop = None
        if self.atr_stop_mult > 0 and atr is not None:
            if fast > slow:
                stop = bar.close - atr * self.atr_stop_mult
            else:
                stop = bar.close + atr * self.atr_stop_mult

        if fast > slow:
            return self._resolve(ctx, 1, f"EMA{self.fast.period} > EMA{self.slow.period}", stop_loss=stop)
        if fast < slow:
            return self._resolve(ctx, -1, f"EMA{self.fast.period} < EMA{self.slow.period}", stop_loss=stop)
        return None
