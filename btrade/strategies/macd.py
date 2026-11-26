"""Strategie de suivi de tendance MACD."""

from __future__ import annotations

from ..indicators import ATR, MACD
from ..models import Signal
from .base import BarContext, Strategy, _period


class MacdStrategy(Strategy):
    name = "macd"
    description = "Suivi de tendance : croisement MACD / ligne de signal."
    default_params = {
        "fast": 12,
        "slow": 26,
        "signal": 9,
        "atr_period": 14,
        "atr_stop_mult": 1.5,
    }

    def __init__(self, **params) -> None:
        super().__init__(**params)
        self.macd = MACD(
            _period(self.params["fast"], "fast"),
            _period(self.params["slow"], "slow"),
            _period(self.params["signal"], "signal"),
        )
        if self.macd.fast.period >= self.macd.slow.period:
            raise ValueError("fast doit etre < slow")
        self.atr = ATR(_period(self.params["atr_period"], "atr_period"))
        self.atr_stop_mult = float(self.params["atr_stop_mult"])
        self._prev_line: float | None = None
        self._prev_signal: float | None = None

    def on_bar(self, ctx: BarContext) -> Signal | None:
        bar = ctx.candle
        values = self.macd.update(bar.close)
        atr = self.atr.update(bar.high, bar.low, bar.close)
        if values is None:
            return None
        line, signal_line = values

        target = self._target
        if self._prev_line is not None and self._prev_signal is not None:
            if self._prev_line <= self._prev_signal and line > signal_line:
                target = 1
            elif self._prev_line >= self._prev_signal and line < signal_line:
                target = -1

        self._prev_line, self._prev_signal = line, signal_line

        stop = None
        if target != 0 and self.atr_stop_mult > 0 and atr is not None:
            stop = bar.close - target * atr * self.atr_stop_mult

        return self._resolve(
            ctx,
            target,
            f"MACD {line:.5f} / signal {signal_line:.5f}",
            stop_loss=stop,
        )
