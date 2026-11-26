"""Tests des modeles et des specifications d'instruments."""

from __future__ import annotations

import unittest

from btrade.instruments import build_instrument
from btrade.models import Candle, Direction, Signal


class InstrumentTests(unittest.TestCase):
    def test_eurusd(self):
        instrument = build_instrument("EURUSD")
        self.assertEqual(instrument.base, "EUR")
        self.assertEqual(instrument.quote, "USD")
        self.assertAlmostEqual(instrument.pip_size, 0.0001)
        self.assertEqual(instrument.digits, 5)
        self.assertAlmostEqual(instrument.pips(0.0010), 10.0)
        self.assertFalse(instrument.is_jpy)

    def test_usdjpy(self):
        instrument = build_instrument("USDJPY")
        self.assertAlmostEqual(instrument.pip_size, 0.01)
        self.assertEqual(instrument.digits, 3)
        self.assertTrue(instrument.is_jpy)

    def test_suffix_and_overrides(self):
        instrument = build_instrument("EURUSD.r", {"min_lot": 0.1, "lot_step": 0.1})
        self.assertEqual(instrument.base, "EUR")
        self.assertAlmostEqual(instrument.min_lot, 0.1)
        self.assertAlmostEqual(instrument.lot_step, 0.1)

    def test_floor_lots(self):
        instrument = build_instrument("EURUSD")
        self.assertAlmostEqual(instrument.floor_lots(0.129), 0.12)
        self.assertAlmostEqual(instrument.floor_lots(0.009), 0.0)
        self.assertAlmostEqual(instrument.floor_lots(1.999), 1.99)

    def test_invalid_symbol(self):
        with self.assertRaises(ValueError):
            build_instrument("EURO")


class ModelTests(unittest.TestCase):
    def test_invalid_candle(self):
        from datetime import datetime, timezone

        with self.assertRaises(ValueError):
            Candle(datetime.now(timezone.utc), 1.0, 0.9, 1.1, 1.0)

    def test_signal_validation(self):
        with self.assertRaises(ValueError):
            Signal(2)
        self.assertEqual(Signal.long().direction, 1)
        self.assertEqual(Signal.flat().direction, 0)
        self.assertEqual(Direction.LONG.opposite(), Direction.SHORT)


if __name__ == "__main__":
    unittest.main()
