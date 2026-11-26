"""Broker papier : execution simulee des ordres avec spread, slippage et frais."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable

from .config import AccountConfig
from .models import Candle, Direction, Instrument, Position, Trade

logger = logging.getLogger(__name__)


class PaperBroker:
    """Simule un compte de trading (une seule position nette a la fois).

    Les prix de marche fournis sont des prix BID. Le ASK vaut BID + spread.
    Les stops et take profits sont exprimes en prix BID pour les deux sens.
    """

    def __init__(self, instrument: Instrument, cfg: AccountConfig) -> None:
        self.instrument = instrument
        self.currency = cfg.currency
        self.initial_balance = float(cfg.initial_balance)
        self.balance = float(cfg.initial_balance)
        self.equity = float(cfg.initial_balance)
        self.leverage = max(1, int(cfg.leverage))
        self.commission_per_lot = float(cfg.commission_per_lot)
        self.swap_long_per_lot = float(cfg.swap_long_per_lot)
        self.swap_short_per_lot = float(cfg.swap_short_per_lot)
        self.margin_call_level = float(cfg.margin_call_level)
        self.stop_out_level = float(cfg.stop_out_level)
        self.spread_pips = float(cfg.spread_pips)
        self.slippage_pips = float(cfg.slippage_pips)
        self.spread = instrument.pips_to_price(self.spread_pips)
        self.slippage = instrument.pips_to_price(self.slippage_pips)

        self.positions: dict[int, Position] = {}
        self.trades: list[Trade] = []
        self.last_bid: float | None = None
        self.margin_used = 0.0
        self.peak_equity = self.equity
        self.on_trade: Callable[[Trade], None] | None = None
        self._next_id = 1

    # ------------------------------------------------------------------ etat
    @property
    def position(self) -> Position | None:
        if not self.positions:
            return None
        return next(iter(self.positions.values()))

    @property
    def direction(self) -> Direction | None:
        pos = self.position
        return pos.direction if pos else None

    @property
    def free_margin(self) -> float:
        return self.equity - self.margin_used

    @property
    def margin_level(self) -> float:
        if self.margin_used <= 0:
            return float("inf")
        return self.equity / self.margin_used * 100.0

    def ask(self, bid: float) -> float:
        return bid + self.spread

    # --------------------------------------------------------------- pricing
    def estimate_fill(self, bid: float, direction: Direction) -> float:
        if direction is Direction.LONG:
            return self.instrument.round_price(bid + self.spread + self.slippage)
        return self.instrument.round_price(bid - self.slippage)

    def exit_fill(self, bid: float, direction: Direction) -> float:
        if direction is Direction.LONG:
            return self.instrument.round_price(bid - self.slippage)
        return self.instrument.round_price(bid + self.spread + self.slippage)

    def _valuation_price(self, bid: float, direction: Direction) -> float:
        # Pas de slippage sur le mark-to-market.
        if direction is Direction.LONG:
            return bid
        return bid + self.spread

    # ------------------------------------------------------------------ mark
    def mark(self, bid: float) -> None:
        self.last_bid = bid
        unrealized = 0.0
        margin = 0.0
        for pos in self.positions.values():
            val_price = self._valuation_price(bid, pos.direction)
            unrealized += pos.unrealized(
                val_price, self.instrument.contract_size, pos.quote_rate
            )
            margin += (
                pos.lots
                * self.instrument.contract_size
                * bid
                * pos.quote_rate
                / self.leverage
            )
        self.equity = self.balance + unrealized
        self.margin_used = margin
        self.peak_equity = max(self.peak_equity, self.equity)

    # ------------------------------------------------------------------ ordre
    def open(
        self,
        direction: Direction,
        lots: float,
        bid: float,
        time: datetime,
        stop_loss: float | None,
        take_profit: float | None,
        reason: str,
        quote_rate: float,
    ) -> Position | None:
        lots = self.instrument.floor_lots(lots)
        if lots < self.instrument.min_lot:
            return None

        fill = self.estimate_fill(bid, direction)
        notional = lots * self.instrument.contract_size * fill * quote_rate
        required_margin = notional / self.leverage
        if required_margin > self.free_margin + 1e-9:
            logger.debug(
                "Ordre refuse: marge requise %.2f > libre %.2f", required_margin, self.free_margin
            )
            return None

        commission = self.commission_per_lot * lots
        self.balance -= commission

        pos = Position(
            id=self._next_id,
            symbol=self.instrument.symbol,
            direction=direction,
            lots=lots,
            entry_price=fill,
            entry_time=time,
            stop_loss=stop_loss,
            take_profit=take_profit,
            entry_reason=reason,
            commission=commission,
            quote_rate=quote_rate,
        )
        self._next_id += 1
        self.positions[pos.id] = pos
        self.mark(bid)
        return pos

    def modify(self, position_id: int, stop_loss: float | None = None, take_profit: float | None = None) -> None:
        pos = self.positions.get(position_id)
        if pos is None:
            return
        if stop_loss is not None:
            pos.stop_loss = self.instrument.round_price(stop_loss)
        if take_profit is not None:
            pos.take_profit = self.instrument.round_price(take_profit)

    def close(
        self,
        position_id: int,
        bid: float,
        time: datetime,
        reason: str,
        quote_rate: float | None = None,
    ) -> Trade | None:
        pos = self.positions.get(position_id)
        if pos is None:
            return None

        rate = pos.quote_rate if quote_rate is None else quote_rate
        exit_price = self.exit_fill(bid, pos.direction)
        gross = pos.gross_pnl(exit_price, self.instrument.contract_size, rate)
        pips = (exit_price - pos.entry_price) * pos.direction.sign / self.instrument.pip_size

        self.balance += gross + pos.swap
        trade = Trade(
            id=pos.id,
            symbol=pos.symbol,
            direction=pos.direction,
            lots=pos.lots,
            entry_price=pos.entry_price,
            exit_price=exit_price,
            entry_time=pos.entry_time,
            exit_time=time,
            gross_pnl=gross,
            commission=pos.commission,
            swap=pos.swap,
            pips=pips,
            reason_in=pos.entry_reason,
            reason_out=reason,
            stop_loss=pos.stop_loss,
            take_profit=pos.take_profit,
        )
        self.trades.append(trade)
        del self.positions[pos.id]
        self.mark(bid)

        if self.on_trade:
            self.on_trade(trade)
        return trade

    # ----------------------------------------------------------------- stops
    def check_stops(self, candle: Candle, quote_rate: float) -> list[Trade]:
        pos = self.position
        if pos is None:
            return []

        closed: Trade | None = None
        if pos.direction is Direction.LONG:
            if pos.stop_loss is not None and candle.low <= pos.stop_loss:
                exit_bid = min(pos.stop_loss, candle.open)
                closed = self.close(pos.id, exit_bid, candle.time, "stop_loss", quote_rate)
            elif pos.take_profit is not None and candle.high >= pos.take_profit:
                exit_bid = max(pos.take_profit, candle.open)
                closed = self.close(pos.id, exit_bid, candle.time, "take_profit", quote_rate)
        else:
            if pos.stop_loss is not None and candle.high >= pos.stop_loss:
                exit_bid = max(pos.stop_loss, candle.open)
                closed = self.close(pos.id, exit_bid, candle.time, "stop_loss", quote_rate)
            elif pos.take_profit is not None and candle.low <= pos.take_profit:
                exit_bid = min(pos.take_profit, candle.open)
                closed = self.close(pos.id, exit_bid, candle.time, "take_profit", quote_rate)

        return [closed] if closed else []

    def apply_swap(self) -> None:
        for pos in self.positions.values():
            per_lot = self.swap_long_per_lot if pos.direction is Direction.LONG else self.swap_short_per_lot
            pos.swap += per_lot * pos.lots
        if self.last_bid is not None:
            self.mark(self.last_bid)

    def check_margin(self, candle: Candle, quote_rate: float) -> list[Trade]:
        pos = self.position
        if pos is None or self.last_bid is None:
            return []
        if self.margin_level > self.stop_out_level:
            return []
        logger.warning(
            "STOP OUT: marge %.1f%% < %.1f%%, fermeture forcee", self.margin_level, self.stop_out_level
        )
        trade = self.close(pos.id, candle.close, candle.time, "stop_out", quote_rate)
        return [trade] if trade else []

    # --------------------------------------------------------------- resume
    def snapshot(self) -> dict:
        pos = self.position
        return {
            "balance": round(self.balance, 2),
            "equity": round(self.equity, 2),
            "free_margin": round(self.free_margin, 2),
            "margin_used": round(self.margin_used, 2),
            "open_position": None
            if pos is None
            else {
                "direction": pos.direction.label,
                "lots": pos.lots,
                "entry": pos.entry_price,
                "stop_loss": pos.stop_loss,
                "take_profit": pos.take_profit,
                "unrealized": round(
                    pos.unrealized(
                        self._valuation_price(self.last_bid or pos.entry_price, pos.direction),
                        self.instrument.contract_size,
                        pos.quote_rate,
                    ),
                    2,
                ),
            },
        }
