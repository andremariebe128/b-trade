"""Strategie de cassure de canal de Donchian."""

from __future__ import annotations

from ..indicators import ATR, Highest, Lowest
from ..models import Signal
from .base import BarContext, Strategy, _period


class DonchianStrategy(Strategy):
    name = "donchian"
    description = "Suivi de tendance : cassure du plus haut / plus bas sur N periodes."
    default_params = {
        "period": 20,
        "exit_period": 10,
        "atr_period": 14,
        "atr_stop_mult": 2.0,
    }

    def __init__(self, **params) -> None:
        super().__init__(**params)
        self.period = _period(self.params["period"], "period")
        self.exit_period = _period(self.params["exit_period"], "exit_period")
        self.highest = Highest(self.period)
        self.lowest = Lowest(self.period)
        self.exit_high = Highest(self.exit_period)
        self.exit_low = Lowest(self.exit_period)
        self.atr = ATR(_period(self.params["atr_period"], "atr_period"))
        self.atr_stop_mult = float(self.params["atr_stop_mult"])

    def on_bar(self, ctx: BarContext) -> Signal | None:
        bar = ctx.candle
        atr = self.atr.update(bar.high, bar.low, bar.close)

        upper = self.highest.value if self.highest.ready else None
        lower = self.lowest.value if self.lowest.ready else None
        exit_high = self.exit_high.value if self.exit_high.ready else None
        exit_low = self.exit_low.value if self.exit_low.ready else None

        # Mise a jour APRES lecture : le canal exclut la bougie courante.
        self.highest.update(bar.high)
        self.lowest.update(bar.low)
        self.exit_high.update(bar.high)
        self.exit_low.update(bar.low)

        if upper is None or lower is None:
            return None

        target = self._target
        if target == 0:
            if bar.close > upper:
                target = 1
            elif bar.close < lower:
                target = -1
        elif target == 1 and exit_low is not None and bar.close < exit_low:
            target = 0
        elif target == -1 and exit_high is not None and bar.close > exit_high:
            target = 0

        stop = None
        if target != 0 and self.atr_stop_mult > 0 and atr is not None:
            stop = bar.close - target * atr * self.atr_stop_mult

        return self._resolve(
            ctx,
            target,
            f"Donchian {self.period} (haut {upper:.5f} / bas {lower:.5f})",
            stop_loss=stop,
        )
