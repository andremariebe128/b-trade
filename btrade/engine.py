"""Moteur de session : traite les bougies une par une.

Le meme coeur est utilise pour le backtest (execution a l'ouverture de la
bougie suivante) et pour le paper trading (execution a la cloture).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from .broker import PaperBroker
from .fx import quote_to_account_rate
from .models import Candle, Direction, Instrument, Signal, Trade
from .risk import RiskManager
from .strategies.base import BarContext, Strategy

logger = logging.getLogger(__name__)

FILL_NEXT_OPEN = "next_open"
FILL_CLOSE = "close"


@dataclass(frozen=True, slots=True)
class SessionSettings:
    fill_mode: str = FILL_NEXT_OPEN
    warmup_bars: int = 250
    close_at_end: bool = True
    max_drawdown_pct: float = 0.0
    trailing_stop_pips: float = 0.0
    trailing_start_pips: float = 0.0
    max_spread_pips: float = 5.0
    account_currency: str = "USD"
    conversions: dict | None = None

    def __post_init__(self) -> None:
        if self.fill_mode not in (FILL_NEXT_OPEN, FILL_CLOSE):
            raise ValueError(f"fill_mode invalide: {self.fill_mode!r}")


class Session:
    def __init__(
        self,
        *,
        instrument: Instrument,
        strategy: Strategy,
        broker: PaperBroker,
        risk: RiskManager,
        settings: SessionSettings,
        trade_callback=None,
    ) -> None:
        self.instrument = instrument
        self.strategy = strategy
        self.broker = broker
        self.risk = risk
        self.settings = settings
        self.trade_callback = trade_callback
        self.pending: Signal | None = None
        self.index = 0
        self.prev_time: datetime | None = None
        self.equity_curve: list[tuple[datetime, float]] = []
        self.peak = broker.equity
        self.halted = False
        self.rejected = 0
        self.broker.on_trade = self._on_trade

    # ------------------------------------------------------------- traitement
    def process(self, candle: Candle) -> None:
        self.index += 1

        if self.settings.fill_mode == FILL_NEXT_OPEN and self.pending is not None:
            signal = self.pending
            self.pending = None
            self._execute(signal, candle.open, candle.time)

        rate = self._quote_rate(candle.close)
        self.broker.check_stops(candle, rate)
        self._update_trailing(candle)
        self._maybe_swap(candle.time)
        self.broker.mark(candle.close)
        self.broker.check_margin(candle, rate)

        ctx = BarContext(
            candle=candle,
            position=self.broker.direction,
            equity=self.broker.equity,
            index=self.index,
            instrument=self.instrument,
        )
        signal = self.strategy.on_bar(ctx)

        can_trade = self.index > self.settings.warmup_bars and not self.halted
        if signal is not None and can_trade:
            if self.settings.fill_mode == FILL_NEXT_OPEN:
                self.pending = signal
            else:
                self._execute(signal, candle.close, candle.time)

        self._check_drawdown(candle)
        self.equity_curve.append((candle.time, self.broker.equity))

    def finish(self, last_candle: Candle) -> None:
        if self.settings.close_at_end and self.broker.position is not None:
            self.broker.close(
                self.broker.position.id,
                last_candle.close,
                last_candle.time,
                "end_of_data",
                self._quote_rate(last_candle.close),
            )
        self.pending = None
        if self.equity_curve and self.equity_curve[-1][0] == last_candle.time:
            self.equity_curve[-1] = (last_candle.time, self.broker.equity)
        else:
            self.equity_curve.append((last_candle.time, self.broker.equity))

    # --------------------------------------------------------------- interne
    def _execute(self, signal: Signal, price: float, time: datetime) -> None:
        current = self.broker.direction

        if signal.direction == 0:
            if current is not None:
                pos = self.broker.position
                self.broker.close(
                    pos.id, price, time, signal.reason or "signal", self._quote_rate(price)
                )
            return

        if self.broker.spread_pips > self.settings.max_spread_pips:
            logger.debug(
                "Spread %.1f pips > max %.1f, signal ignore",
                self.broker.spread_pips,
                self.settings.max_spread_pips,
            )
            return

        direction = Direction(signal.direction)
        if current is direction:
            return
        if current is not None:
            pos = self.broker.position
            self.broker.close(
                pos.id, price, time, "reverse", self._quote_rate(price)
            )

        fill = self.broker.estimate_fill(price, direction)
        rate = self._quote_rate(price)
        decision = self.risk.build(
            direction,
            fill,
            self.broker.equity,
            rate,
            self.broker.free_margin,
            signal,
        )
        if not decision.approved:
            self.rejected += 1
            logger.debug("Trade refuse (%s): %s", direction.label, decision.reason)
            return

        self.broker.open(
            direction,
            decision.lots,
            price,
            time,
            decision.stop_loss,
            decision.take_profit,
            signal.reason,
            rate,
        )

    def _update_trailing(self, candle: Candle) -> None:
        pos = self.broker.position
        if pos is None or self.settings.trailing_stop_pips <= 0:
            return

        distance = self.instrument.pips_to_price(self.settings.trailing_stop_pips)
        start = self.instrument.pips_to_price(self.settings.trailing_start_pips)

        if pos.direction is Direction.LONG:
            if candle.close - pos.entry_price < start:
                return
            new_stop = candle.close - distance
            if pos.stop_loss is None or new_stop > pos.stop_loss + 1e-12:
                self.broker.modify(pos.id, new_stop, pos.take_profit)
        else:
            if pos.entry_price - candle.close < start:
                return
            new_stop = candle.close + distance
            if pos.stop_loss is None or new_stop < pos.stop_loss - 1e-12:
                self.broker.modify(pos.id, new_stop, pos.take_profit)

    def _maybe_swap(self, time: datetime) -> None:
        if self.prev_time is not None and time.date() != self.prev_time.date():
            self.broker.apply_swap()
        self.prev_time = time

    def _check_drawdown(self, candle: Candle) -> None:
        self.peak = max(self.peak, self.broker.equity)
        if self.settings.max_drawdown_pct <= 0 or self.halted:
            return
        if self.peak <= 0:
            return
        drawdown = (self.peak - self.broker.equity) / self.peak * 100.0
        if drawdown < self.settings.max_drawdown_pct:
            return

        logger.warning(
            "DRAWDOWN MAX atteint (%.2f%% >= %.2f%%): arret du trading",
            drawdown,
            self.settings.max_drawdown_pct,
        )
        if self.broker.position is not None:
            self.broker.close(
                self.broker.position.id,
                candle.close,
                candle.time,
                "max_drawdown",
                self._quote_rate(candle.close),
            )
        self.halted = True
        self.pending = None

    def _quote_rate(self, price: float) -> float:
        return quote_to_account_rate(
            self.instrument,
            self.settings.account_currency,
            price,
            self.settings.conversions,
        )

    def _on_trade(self, trade: Trade) -> None:
        logger.info(
            "[%s] %s %.2f %s | %s -> %s | %+.1f pips | net %+.2f %s | %s",
            trade.reason_out,
            trade.direction.label,
            trade.lots,
            trade.symbol,
            trade.entry_price,
            trade.exit_price,
            trade.pips,
            trade.net_pnl,
            self.settings.account_currency,
            trade.reason_in or "-",
        )
        if self.trade_callback:
            self.trade_callback(trade)

    # ---------------------------------------------------------------- resume
    def snapshot(self) -> dict:
        return {
            "index": self.index,
            "time": self.equity_curve[-1][0].isoformat() if self.equity_curve else None,
            "halted": self.halted,
            "rejected_signals": self.rejected,
            **self.broker.snapshot(),
        }
