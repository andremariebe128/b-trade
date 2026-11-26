"""Strategie de retour a la moyenne sur bandes de Bollinger."""

from __future__ import annotations

from ..indicators import ATR, SMA, StdDev
from ..models import Signal
from .base import BarContext, Strategy, _period


class BollingerStrategy(Strategy):
    name = "bollinger"
    description = "Retour a la moyenne : extremites des bandes de Bollinger."
    default_params = {
        "period": 20,
        "num_std": 2.0,
        "atr_period": 14,
        "atr_stop_mult": 2.0,
    }

    def __init__(self, **params) -> None:
        super().__init__(**params)
        self.middle = SMA(_period(self.params["period"], "period"))
        self.std = StdDev(_period(self.params["period"], "period"))
        self.num_std = float(self.params["num_std"])
        if self.num_std <= 0:
            raise ValueError("num_std doit etre > 0")
        self.atr = ATR(_period(self.params["atr_period"], "atr_period"))
        self.atr_stop_mult = float(self.params["atr_stop_mult"])

    def on_bar(self, ctx: BarContext) -> Signal | None:
        bar = ctx.candle
        middle = self.middle.update(bar.close)
        std = self.std.update(bar.close)
        atr = self.atr.update(bar.high, bar.low, bar.close)
        if middle is None or std is None:
            return None

        upper = middle + self.num_std * std
        lower = middle - self.num_std * std

        target = self._target
        if target == 0:
            if bar.close <= lower:
                target = 1
            elif bar.close >= upper:
                target = -1
        elif target == 1 and bar.close >= middle:
            target = 0
        elif target == -1 and bar.close <= middle:
            target = 0

        stop = None
        if target != 0 and self.atr_stop_mult > 0 and atr is not None:
            stop = bar.close - target * atr * self.atr_stop_mult

        return self._resolve(
            ctx,
            target,
            f"Bollinger [{lower:.5f} ; {upper:.5f}]",
            stop_loss=stop,
        )
