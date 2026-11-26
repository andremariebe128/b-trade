"""Modeles de base : bougies, instruments, signaux, positions et trades."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class Direction(Enum):
    LONG = 1
    SHORT = -1

    @property
    def label(self) -> str:
        return "LONG" if self is Direction.LONG else "SHORT"

    @property
    def sign(self) -> int:
        return self.value

    def opposite(self) -> "Direction":
        return Direction.SHORT if self is Direction.LONG else Direction.LONG


@dataclass(frozen=True, slots=True)
class Candle:
    time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    def __post_init__(self) -> None:
        if self.low <= 0 or self.high <= 0:
            raise ValueError(f"Prix invalide dans la bougie {self.time}: {self}")
        if self.high < self.low:
            raise ValueError(f"Bougie incoherente (high < low) a {self.time}")


@dataclass(frozen=True, slots=True)
class Instrument:
    symbol: str
    base: str
    quote: str
    contract_size: float = 100_000.0
    pip_size: float = 0.0001
    digits: int = 5
    min_lot: float = 0.01
    lot_step: float = 0.01
    max_lot: float = 100.0

    @property
    def is_jpy(self) -> bool:
        return self.quote == "JPY"

    def pips(self, price_delta: float) -> float:
        return price_delta / self.pip_size

    def pips_to_price(self, pips: float) -> float:
        return pips * self.pip_size

    def round_price(self, price: float) -> float:
        return round(price, self.digits)

    def floor_lots(self, lots: float) -> float:
        if lots <= 0:
            return 0.0
        steps = math.floor(lots / self.lot_step + 1e-9)
        value = steps * self.lot_step
        decimals = max(0, -int(math.floor(math.log10(self.lot_step)))) if self.lot_step < 1 else 0
        value = round(value, decimals + 2)
        return min(value, self.max_lot)


@dataclass(frozen=True, slots=True)
class Signal:
    direction: int
    reason: str = ""
    stop_loss: float | None = None
    take_profit: float | None = None

    def __post_init__(self) -> None:
        if self.direction not in (-1, 0, 1):
            raise ValueError("La direction d'un signal doit valoir -1, 0 ou 1")

    @classmethod
    def long(cls, reason: str = "", stop_loss: float | None = None, take_profit: float | None = None) -> "Signal":
        return cls(1, reason, stop_loss, take_profit)

    @classmethod
    def short(cls, reason: str = "", stop_loss: float | None = None, take_profit: float | None = None) -> "Signal":
        return cls(-1, reason, stop_loss, take_profit)

    @classmethod
    def flat(cls, reason: str = "") -> "Signal":
        return cls(0, reason)


@dataclass(slots=True)
class Position:
    id: int
    symbol: str
    direction: Direction
    lots: float
    entry_price: float
    entry_time: datetime
    stop_loss: float | None = None
    take_profit: float | None = None
    entry_reason: str = ""
    commission: float = 0.0
    swap: float = 0.0
    quote_rate: float = 1.0

    def gross_pnl(self, exit_price: float, contract_size: float, quote_rate: float | None = None) -> float:
        rate = self.quote_rate if quote_rate is None else quote_rate
        return (exit_price - self.entry_price) * self.direction.sign * contract_size * self.lots * rate

    def unrealized(self, valuation_price: float, contract_size: float, quote_rate: float | None = None) -> float:
        return self.gross_pnl(valuation_price, contract_size, quote_rate) + self.swap

    def duration(self, now: datetime):
        return now - self.entry_time


@dataclass(frozen=True, slots=True)
class Trade:
    id: int
    symbol: str
    direction: Direction
    lots: float
    entry_price: float
    exit_price: float
    entry_time: datetime
    exit_time: datetime
    gross_pnl: float
    commission: float
    swap: float
    pips: float
    reason_in: str = ""
    reason_out: str = ""
    stop_loss: float | None = None
    take_profit: float | None = None

    @property
    def net_pnl(self) -> float:
        return self.gross_pnl + self.swap - self.commission

    @property
    def duration(self):
        return self.exit_time - self.entry_time

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "symbol": self.symbol,
            "direction": self.direction.label,
            "lots": self.lots,
            "entry_time": self.entry_time.isoformat(),
            "entry_price": self.entry_price,
            "exit_time": self.exit_time.isoformat(),
            "exit_price": self.exit_price,
            "pips": round(self.pips, 2),
            "gross_pnl": round(self.gross_pnl, 2),
            "commission": round(self.commission, 2),
            "swap": round(self.swap, 2),
            "net_pnl": round(self.net_pnl, 2),
            "reason_in": self.reason_in,
            "reason_out": self.reason_out,
        }
