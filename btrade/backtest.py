"""Backtest evenementiel sur bougies closes."""

from __future__ import annotations

import logging
from dataclasses import asdict

from .broker import PaperBroker
from .config import Config
from .data import load_candles
from .engine import FILL_NEXT_OPEN, Session, SessionSettings
from .instruments import build_instrument
from .models import Candle
from .results import RunResult, build_result
from .risk import RiskManager
from .strategies import create_strategy

logger = logging.getLogger(__name__)


def instrument_overrides(cfg: Config) -> dict:
    return {k: v for k, v in asdict(cfg.instrument).items() if v is not None}


def build_session(cfg: Config, strategy, *, fill_mode: str) -> Session:
    instrument = build_instrument(cfg.data.symbol, instrument_overrides(cfg))
    broker = PaperBroker(instrument, cfg.account)
    risk = RiskManager(cfg.risk, instrument, cfg.account.leverage)
    settings = SessionSettings(
        fill_mode=fill_mode,
        warmup_bars=cfg.backtest.warmup_bars,
        close_at_end=cfg.backtest.close_at_end,
        max_drawdown_pct=cfg.risk.max_drawdown_pct,
        trailing_stop_pips=cfg.risk.trailing_stop_pips,
        trailing_start_pips=cfg.risk.trailing_start_pips,
        max_spread_pips=cfg.risk.max_spread_pips,
        account_currency=cfg.account.currency,
        conversions=cfg.account.conversion,
    )
    return Session(
        instrument=instrument,
        strategy=strategy,
        broker=broker,
        risk=risk,
        settings=settings,
    )


def run_backtest(
    cfg: Config,
    candles: list[Candle] | None = None,
    strategy=None,
    strategy_params: dict | None = None,
) -> RunResult:
    if candles is None:
        candles = load_candles(cfg)
    if strategy is None:
        params = cfg.strategy.params if strategy_params is None else strategy_params
        strategy = create_strategy(cfg.strategy.name, params)

    session = build_session(cfg, strategy, fill_mode=FILL_NEXT_OPEN)
    for candle in candles:
        session.process(candle)
    session.finish(candles[-1])

    result = build_result(
        session,
        cfg,
        mode="backtest",
        strategy_name=cfg.strategy.name,
        params=strategy.params,
    )
    logger.info(
        "Backtest termine: %d trades, rendement %.2f%%",
        result.metrics["trades"],
        result.metrics["return_pct"],
    )
    return result
