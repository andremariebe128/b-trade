"""Tests de conversion FX et de dimensionnement du risque."""

from __future__ import annotations

import unittest

from btrade.config import RiskConfig
from btrade.fx import quote_to_account_rate
from btrade.instruments import build_instrument
from btrade.models import Direction, Signal
from btrade.risk import RiskManager


class FxTests(unittest.TestCase):
    def test_quote_equals_account(self):
        rate = quote_to_account_rate(build_instrument("EURUSD"), "USD", 1.10)
        self.assertEqual(rate, 1.0)

    def test_base_equals_account(self):
        rate = quote_to_account_rate(build_instrument("USDJPY"), "USD", 150.0)
        self.assertAlmostEqual(rate, 1.0 / 150.0)

    def test_conversion_table(self):
        instrument = build_instrument("EURGBP")
        rate = quote_to_account_rate(instrument, "USD", 0.85, {"GBPUSD": 1.25})
        self.assertAlmostEqual(rate, 1.25)
        inverse = quote_to_account_rate(instrument, "USD", 0.85, {"USDGBP": 0.8})
        self.assertAlmostEqual(inverse, 1.0 / 0.8)

    def test_fallback(self):
        instrument = build_instrument("AUDNZD")
        rate = quote_to_account_rate(instrument, "USD", 1.08, {})
        self.assertEqual(rate, 1.0)


class RiskTests(unittest.TestCase):
    def setUp(self):
        self.instrument = build_instrument("EURUSD")
        self.cfg = RiskConfig(
            mode="risk",
            risk_per_trade_pct=1.0,
            default_stop_pips=30.0,
            risk_reward=2.0,
        )
        self.manager = RiskManager(self.cfg, self.instrument, leverage=100)

    def test_position_sizing(self):
        decision = self.manager.build(
            Direction.LONG,
            fill_price=1.1000,
            equity=10_000.0,
            quote_rate=1.0,
            free_margin=10_000.0,
            signal=Signal.long(stop_loss=1.0950),
        )
        self.assertTrue(decision.approved)
        # 50 pips de stop -> 500 USD de perte par lot ; 1% de 10k = 100 USD -> 0.20 lot
        self.assertAlmostEqual(decision.lots, 0.20)
        self.assertAlmostEqual(decision.stop_loss, 1.0950)
        self.assertAlmostEqual(decision.take_profit, 1.1100)

    def test_default_stop_and_tp(self):
        decision = self.manager.build(
            Direction.SHORT,
            fill_price=1.1000,
            equity=10_000.0,
            quote_rate=1.0,
            free_margin=10_000.0,
            signal=Signal.short(),
        )
        self.assertTrue(decision.approved)
        self.assertAlmostEqual(decision.stop_loss, 1.1030)
        self.assertAlmostEqual(decision.take_profit, 1.0940)

    def test_wrong_side_stop_ignored(self):
        decision = self.manager.build(
            Direction.LONG,
            fill_price=1.1000,
            equity=10_000.0,
            quote_rate=1.0,
            free_margin=10_000.0,
            signal=Signal.long(stop_loss=1.1050),
        )
        self.assertTrue(decision.approved)
        self.assertLess(decision.stop_loss, 1.1000)

    def test_rejects_when_size_below_minimum(self):
        decision = self.manager.build(
            Direction.LONG,
            fill_price=1.1000,
            equity=10.0,
            quote_rate=1.0,
            free_margin=10.0,
            signal=Signal.long(stop_loss=1.0950),
        )
        self.assertFalse(decision.approved)

    def test_rejects_when_margin_insufficient(self):
        decision = self.manager.build(
            Direction.LONG,
            fill_price=1.1000,
            equity=10_000.0,
            quote_rate=1.0,
            free_margin=1.0,
            signal=Signal.long(stop_loss=1.0950),
        )
        self.assertFalse(decision.approved)

    def test_fixed_mode(self):
        cfg = RiskConfig(mode="fixed", fixed_lot=0.37)
        manager = RiskManager(cfg, self.instrument, leverage=30)
        decision = manager.build(
            Direction.LONG, 1.1, 10_000.0, 1.0, 10_000.0, Signal.long()
        )
        self.assertTrue(decision.approved)
        self.assertAlmostEqual(decision.lots, 0.37)


if __name__ == "__main__":
    unittest.main()
