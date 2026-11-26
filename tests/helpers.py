"""Helpers partages par les tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from btrade.config import Config
from btrade.models import Candle


def make_config(**overrides) -> Config:
    cfg = Config()
    cfg.data.symbol = "EURUSD"
    cfg.data.timeframe = "H1"
    cfg.data.provider = "synthetic"
    cfg.backtest.warmup_bars = 0
    cfg.risk.mode = "fixed"
    cfg.risk.fixed_lot = 0.10
    cfg.risk.default_stop_pips = 30.0
    cfg.risk.risk_reward = 2.0
    cfg.account.spread_pips = 1.0
    cfg.account.slippage_pips = 0.0
    cfg.account.commission_per_lot = 0.0
    for key, value in overrides.items():
        target, attribute = key.split("__", 1)
        setattr(getattr(cfg, target), attribute, value)
    cfg.validate()
    return cfg


def candle(index: int, open_: float, close: float | None = None, wick: float = 0.0005) -> Candle:
    close = open_ if close is None else close
    high = max(open_, close) + wick
    low = min(open_, close) - wick
    return Candle(
        time=datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(hours=index),
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=100.0,
    )


def series(prices: list[float]) -> list[Candle]:
    return [
        candle(i, price, prices[i + 1] if i + 1 < len(prices) else price)
        for i, price in enumerate(prices)
    ]
