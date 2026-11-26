"""Tests du moteur (absence de lookahead, stops, drawdown) et du backtest."""

from __future__ import annotations

import unittest

from btrade.backtest import build_session, run_backtest
from btrade.config import Config
from btrade.data import generate_synthetic
from btrade.engine import FILL_NEXT_OPEN, SessionSettings
from btrade.models import Signal
from btrade.strategies import create_strategy
from btrade.strategies.base import Strategy

from .helpers import candle, make_config, series


class BuyOnce(Strategy):
    name = "buy_once"
    default_params = {}

    def on_bar(self, ctx):
        if ctx.index == 1:
            return Signal.long("test")
        return None


class EngineTests(unittest.TestCase):
    def _session(self, cfg, warmup=0):
        session = build_session(cfg, BuyOnce(), fill_mode=FILL_NEXT_OPEN)
        session.settings = SessionSettings(
            fill_mode=FILL_NEXT_OPEN,
            warmup_bars=warmup,
            close_at_end=True,
            max_drawdown_pct=cfg.risk.max_drawdown_pct,
            account_currency="USD",
        )
        return session

    def test_fill_at_next_open(self):
        cfg = make_config()
        session = self._session(cfg)
        candles = [
            candle(0, 1.1000, 1.1000),
            candle(1, 1.1010, 1.1010),
            candle(2, 1.1020, 1.1020),
        ]
        for c in candles:
            session.process(c)
        session.finish(candles[-1])

        self.assertEqual(len(session.broker.trades), 1)
        trade = session.broker.trades[0]
        # Signal a la cloture de la bougie 0 -> execution a l'ouverture de la bougie 1.
        self.assertAlmostEqual(trade.entry_price, 1.1011)
        self.assertNotAlmostEqual(trade.entry_price, 1.1001)

    def test_warmup_blocks_trading(self):
        cfg = make_config()
        session = self._session(cfg, warmup=1)
        for c in [candle(0, 1.1, 1.1), candle(1, 1.101, 1.101), candle(2, 1.102, 1.102)]:
            session.process(c)
        session.finish(candle(3, 1.103, 1.103))
        self.assertEqual(len(session.broker.trades), 0)

    def test_drawdown_halts_trading(self):
        cfg = make_config()
        cfg.risk.max_drawdown_pct = 2.0
        cfg.risk.fixed_lot = 1.0
        cfg.risk.default_stop_pips = 1000.0
        session = self._session(cfg)
        for c in [candle(0, 1.1, 1.1), candle(1, 1.101, 1.101)]:
            session.process(c)
        self.assertTrue(session.broker.position is not None)
        # Chute de ~110 pips avec 1 lot : drawdown > 2%, la position est fermee.
        session.process(candle(2, 1.101, 1.09, wick=0.0001))
        self.assertTrue(session.halted)
        self.assertIsNone(session.broker.position)


class BacktestTests(unittest.TestCase):
    def test_backtest_synthetic(self):
        cfg = make_config()
        cfg.data.bars = 3000
        cfg.backtest.warmup_bars = 100
        cfg.risk.mode = "risk"
        cfg.risk.risk_per_trade_pct = 1.0
        cfg.risk.max_drawdown_pct = 0.0
        cfg.strategy.name = "sma_cross"
        cfg.strategy.params = {"fast": 10, "slow": 30}

        candles = generate_synthetic("EURUSD", "H1", 3000, seed=11)
        result = run_backtest(cfg, candles=candles)

        self.assertGreater(result.metrics["trades"], 0)
        self.assertEqual(len(result.equity_curve), len(candles))
        self.assertAlmostEqual(result.final_equity, result.equity_curve[-1][1])
        for key in ("sharpe", "max_drawdown_pct", "profit_factor", "win_rate_pct"):
            self.assertIn(key, result.metrics)

    def test_unknown_strategy(self):
        with self.assertRaises(ValueError):
            create_strategy("does_not_exist")

    def test_strategy_params_validation(self):
        with self.assertRaises(ValueError):
            create_strategy("sma_cross", {"unknown_param": 3})
        with self.assertRaises(ValueError):
            create_strategy("sma_cross", {"fast": 100, "slow": 20})


if __name__ == "__main__":
    unittest.main()
