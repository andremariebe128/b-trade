"""Indicateurs techniques incrementaux (aucune dependance externe)."""

from __future__ import annotations

import math
from collections import deque


class SMA:
    __slots__ = ("period", "_buf", "_sum")

    def __init__(self, period: int) -> None:
        if period < 1:
            raise ValueError("period doit etre >= 1")
        self.period = period
        self._buf: deque[float] = deque()
        self._sum = 0.0

    def update(self, value: float) -> float | None:
        self._buf.append(value)
        self._sum += value
        if len(self._buf) > self.period:
            self._sum -= self._buf.popleft()
        if len(self._buf) == self.period:
            return self._sum / self.period
        return None


class EMA:
    """EMA initialisee par une SMA sur les `period` premieres valeurs."""

    __slots__ = ("period", "alpha", "_seed", "value")

    def __init__(self, period: int) -> None:
        if period < 1:
            raise ValueError("period doit etre >= 1")
        self.period = period
        self.alpha = 2.0 / (period + 1.0)
        self._seed: list[float] = []
        self.value: float | None = None

    def update(self, value: float) -> float | None:
        if self.value is None:
            self._seed.append(value)
            if len(self._seed) >= self.period:
                self.value = sum(self._seed) / len(self._seed)
            return self.value
        self.value = value * self.alpha + self.value * (1.0 - self.alpha)
        return self.value


class RSI:
    """RSI de Wilder."""

    __slots__ = ("period", "_prev", "_gains", "_losses", "avg_gain", "avg_loss")

    def __init__(self, period: int = 14) -> None:
        if period < 1:
            raise ValueError("period doit etre >= 1")
        self.period = period
        self._prev: float | None = None
        self._gains: list[float] = []
        self._losses: list[float] = []
        self.avg_gain = 0.0
        self.avg_loss = 0.0

    def update(self, close: float) -> float | None:
        if self._prev is None:
            self._prev = close
            return None
        change = close - self._prev
        self._prev = close
        gain = max(change, 0.0)
        loss = max(-change, 0.0)

        if self.avg_gain == 0.0 and self.avg_loss == 0.0 and len(self._gains) < self.period:
            self._gains.append(gain)
            self._losses.append(loss)
            if len(self._gains) < self.period:
                return None
            self.avg_gain = sum(self._gains) / self.period
            self.avg_loss = sum(self._losses) / self.period
        else:
            self.avg_gain = (self.avg_gain * (self.period - 1) + gain) / self.period
            self.avg_loss = (self.avg_loss * (self.period - 1) + loss) / self.period

        if self.avg_loss == 0.0:
            return 100.0 if self.avg_gain > 0 else 50.0
        rs = self.avg_gain / self.avg_loss
        return 100.0 - 100.0 / (1.0 + rs)


class ATR:
    """Average True Range de Wilder."""

    __slots__ = ("period", "_prev_close", "_seed", "value")

    def __init__(self, period: int = 14) -> None:
        if period < 1:
            raise ValueError("period doit etre >= 1")
        self.period = period
        self._prev_close: float | None = None
        self._seed: list[float] = []
        self.value: float | None = None

    def update(self, high: float, low: float, close: float) -> float | None:
        if self._prev_close is None:
            self._prev_close = close
            return None
        tr = max(high - low, abs(high - self._prev_close), abs(low - self._prev_close))
        self._prev_close = close

        if self.value is None:
            self._seed.append(tr)
            if len(self._seed) >= self.period:
                self.value = sum(self._seed) / len(self._seed)
            return self.value

        self.value = (self.value * (self.period - 1) + tr) / self.period
        return self.value


class StdDev:
    __slots__ = ("period", "_buf")

    def __init__(self, period: int) -> None:
        self.period = period
        self._buf: deque[float] = deque()

    def update(self, value: float) -> float | None:
        self._buf.append(value)
        if len(self._buf) > self.period:
            self._buf.popleft()
        if len(self._buf) < self.period:
            return None
        mean = sum(self._buf) / self.period
        variance = sum((v - mean) ** 2 for v in self._buf) / self.period
        return math.sqrt(variance)


class Highest:
    __slots__ = ("period", "_buf")

    def __init__(self, period: int) -> None:
        self.period = period
        self._buf: deque[float] = deque()

    def update(self, value: float) -> None:
        self._buf.append(value)
        if len(self._buf) > self.period:
            self._buf.popleft()

    @property
    def ready(self) -> bool:
        return len(self._buf) == self.period

    @property
    def value(self) -> float | None:
        return max(self._buf) if self._buf else None


class Lowest:
    __slots__ = ("period", "_buf")

    def __init__(self, period: int) -> None:
        self.period = period
        self._buf: deque[float] = deque()

    def update(self, value: float) -> None:
        self._buf.append(value)
        if len(self._buf) > self.period:
            self._buf.popleft()

    @property
    def ready(self) -> bool:
        return len(self._buf) == self.period

    @property
    def value(self) -> float | None:
        return min(self._buf) if self._buf else None


class MACD:
    __slots__ = ("fast", "slow", "signal", "line", "signal_line")

    def __init__(self, fast: int = 12, slow: int = 26, signal: int = 9) -> None:
        self.fast = EMA(fast)
        self.slow = EMA(slow)
        self.signal = EMA(signal)
        self.line: float | None = None
        self.signal_line: float | None = None

    def update(self, close: float) -> tuple[float, float] | None:
        fast = self.fast.update(close)
        slow = self.slow.update(close)
        if fast is None or slow is None:
            return None
        self.line = fast - slow
        self.signal_line = self.signal.update(self.line)
        if self.signal_line is None:
            return None
        return self.line, self.signal_line
