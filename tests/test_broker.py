"""Tests du broker papier."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from btrade.broker import PaperBroker
from btrade.config import AccountConfig
from btrade.instruments import build_instrument
from btrade.models import Candle, Direction

T0 = datetime(2024, 1, 1, tzinfo=timezone.utc)


def make_broker(**overrides) -> PaperBroker:
    params = dict(
        initial_balance=10_000.0,
        leverage=30,
        spread_pips=1.0,
        slippage_pips=0.0,
        commission_per_lot=0.0,
    )
    params.update(overrides)
    return PaperBroker(build_instrument("EURUSD"), AccountConfig(**params))


class BrokerEntryTests(unittest.TestCase):
    def test_long_fill_uses_ask(self):
        broker = make_broker()
        self.assertAlmostEqual(broker.estimate_fill(1.1000, Direction.LONG), 1.1001)
        self.assertAlmostEqual(broker.estimate_fill(1.1000, Direction.SHORT), 1.1000)

    def test_long_round_trip(self):
        broker = make_broker()
        pos = broker.open(Direction.LONG, 1.0, 1.1000, T0, None, None, "test", 1.0)
        self.assertIsNotNone(pos)
        self.assertAlmostEqual(pos.entry_price, 1.1001)
        self.assertAlmostEqual(broker.equity, 9_990.0)

        trade = broker.close(pos.id, 1.1050, T0 + timedelta(hours=1), "signal", 1.0)
        self.assertAlmostEqual(trade.gross_pnl, 490.0)
        self.assertAlmostEqual(trade.pips, 49.0)
        self.assertAlmostEqual(broker.balance, 10_490.0)
        self.assertAlmostEqual(broker.equity, 10_490.0)
        self.assertEqual(broker.position, None)

    def test_short_round_trip(self):
        broker = make_broker()
        pos = broker.open(Direction.SHORT, 1.0, 1.1000, T0, None, None, "test", 1.0)
        self.assertAlmostEqual(pos.entry_price, 1.1000)
        trade = broker.close(pos.id, 1.0950, T0 + timedelta(hours=1), "signal", 1.0)
        self.assertAlmostEqual(trade.gross_pnl, 490.0)
        self.assertAlmostEqual(trade.pips, 49.0)

    def test_commission_deducted_on_open(self):
        broker = make_broker(commission_per_lot=3.5)
        pos = broker.open(Direction.LONG, 0.5, 1.1000, T0, None, None, "test", 1.0)
        self.assertAlmostEqual(broker.balance, 10_000.0 - 1.75)
        trade = broker.close(pos.id, 1.1001, T0, "signal", 1.0)
        self.assertAlmostEqual(trade.net_pnl, -1.75)


class BrokerStopTests(unittest.TestCase):
    def _candle(self, open_, high, low, close):
        return Candle(T0, open_, high, low, close)

    def test_long_stop_loss(self):
        broker = make_broker()
        pos = broker.open(Direction.LONG, 1.0, 1.1000, T0, 1.0950, 1.1100, "test", 1.0)
        trades = broker.check_stops(self._candle(1.1000, 1.1010, 1.0940, 1.0960), 1.0)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0].reason_out, "stop_loss")
        self.assertAlmostEqual(trades[0].exit_price, 1.0950)

    def test_long_stop_gap_uses_open(self):
        broker = make_broker()
        broker.open(Direction.LONG, 1.0, 1.1000, T0, 1.0950, 1.1100, "test", 1.0)
        trades = broker.check_stops(self._candle(1.0930, 1.0940, 1.0920, 1.0935), 1.0)
        self.assertAlmostEqual(trades[0].exit_price, 1.0930)

    def test_long_take_profit(self):
        broker = make_broker()
        broker.open(Direction.LONG, 1.0, 1.1000, T0, 1.0950, 1.1100, "test", 1.0)
        trades = broker.check_stops(self._candle(1.1000, 1.1110, 1.0990, 1.1100), 1.0)
        self.assertEqual(trades[0].reason_out, "take_profit")
        self.assertAlmostEqual(trades[0].exit_price, 1.1100)

    def test_short_stop_gap(self):
        broker = make_broker()
        broker.open(Direction.SHORT, 1.0, 1.1000, T0, 1.1050, 1.0900, "test", 1.0)
        trades = broker.check_stops(self._candle(1.1060, 1.1070, 1.1050, 1.1060), 1.0)
        self.assertAlmostEqual(trades[0].exit_price, 1.1061)

    def test_stop_priority_over_take_profit(self):
        broker = make_broker()
        broker.open(Direction.LONG, 1.0, 1.1000, T0, 1.0950, 1.1100, "test", 1.0)
        trades = broker.check_stops(self._candle(1.1000, 1.1110, 1.0940, 1.1000), 1.0)
        self.assertEqual(trades[0].reason_out, "stop_loss")


class BrokerSwapTests(unittest.TestCase):
    def test_swap_applied_to_equity_and_trade(self):
        broker = make_broker(swap_long_per_lot=-2.0)
        pos = broker.open(Direction.LONG, 1.0, 1.1000, T0, None, None, "test", 1.0)
        broker.apply_swap()
        self.assertAlmostEqual(pos.swap, -2.0)
        self.assertAlmostEqual(broker.equity, 10_000.0 - 10.0 - 2.0)
        trade = broker.close(pos.id, 1.1000, T0, "signal", 1.0)
        self.assertAlmostEqual(trade.net_pnl, -12.0)


if __name__ == "__main__":
    unittest.main()
