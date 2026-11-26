"""Strategie de retour a la moyenne sur RSI."""

from __future__ import annotations

from ..indicators import ATR, RSI
from ..models import Signal
from .base import BarContext, Strategy, _period


class RsiReversionStrategy(Strategy):
    name = "rsi_reversion"
    description = "Retour a la moyenne : achats en survente, ventes en surachat."
    default_params = {
        "period": 14,
        "oversold": 30.0,
        "overbought": 70.0,
        "exit_level": 50.0,
        "atr_period": 14,
        "atr_stop_mult": 2.0,
    }

    def __init__(self, **params) -> None:
        super().__init__(**params)
        self.rsi = RSI(_period(self.params["period"], "period"))
        self.oversold = float(self.params["oversold"])
        self.overbought = float(self.params["overbought"])
        self.exit_level = float(self.params["exit_level"])
        self.atr = ATR(_period(self.params["atr_period"], "atr_period"))
        self.atr_stop_mult = float(self.params["atr_stop_mult"])
        if not 0 < self.oversold < self.exit_level < self.overbought < 100:
            raise ValueError("Attendu: 0 < oversold < exit_level < overbought < 100")

    def on_bar(self, ctx: BarContext) -> Signal | None:
        bar = ctx.candle
        rsi = self.rsi.update(bar.close)
        atr = self.atr.update(bar.high, bar.low, bar.close)
        if rsi is None:
            return None

        target = self._target
        if target == 0 and rsi <= self.oversold:
            target = 1
        elif target == 0 and rsi >= self.overbought:
            target = -1
        elif target == 1 and rsi >= self.exit_level:
            target = 0
        elif target == -1 and rsi <= self.exit_level:
            target = 0

        stop = None
        if target != 0 and self.atr_stop_mult > 0 and atr is not None:
            stop = bar.close - target * atr * self.atr_stop_mult

        return self._resolve(ctx, target, f"RSI {rsi:.1f}", stop_loss=stop)
