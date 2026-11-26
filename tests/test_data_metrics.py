"""Tests des indicateurs, des donnees et des metriques."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from btrade.data import generate_synthetic, load_csv, parse_timestamp, save_csv
from btrade.indicators import ATR, EMA, MACD, RSI, SMA
from btrade.metrics import compute_metrics, drawdown_series, max_drawdown
from btrade.models import Direction, Trade


class IndicatorTests(unittest.TestCase):
    def test_sma(self):
        sma = SMA(3)
        self.assertIsNone(sma.update(1))
        self.assertIsNone(sma.update(2))
        self.assertAlmostEqual(sma.update(3), 2.0)
        self.assertAlmostEqual(sma.update(4), 3.0)

    def test_ema_seeded_by_sma(self):
        ema = EMA(3)
        self.assertIsNone(ema.update(1))
        self.assertIsNone(ema.update(2))
        self.assertAlmostEqual(ema.update(3), 2.0)
        self.assertAlmostEqual(ema.update(4), 3.0)

    def test_rsi(self):
        rsi = RSI(2)
        rsi.update(1)
        rsi.update(2)
        self.assertAlmostEqual(rsi.update(3), 100.0)
        self.assertAlmostEqual(rsi.update(2), 50.0)

    def test_atr(self):
        atr = ATR(2)
        self.assertIsNone(atr.update(1.1, 1.0, 1.05))
        self.assertIsNone(atr.update(1.2, 1.0, 1.1))
        value = atr.update(1.2, 1.1, 1.15)
        self.assertAlmostEqual(value, 0.15)

    def test_macd_returns_pair(self):
        macd = MACD(2, 3, 2)
        values = [macd.update(1 + i * 0.1) for i in range(10)]
        self.assertTrue(any(v is not None for v in values))


class DataTests(unittest.TestCase):
    def test_synthetic_is_reproducible_and_valid(self):
        first = generate_synthetic("EURUSD", "H1", 500, seed=7)
        second = generate_synthetic("EURUSD", "H1", 500, seed=7)
        self.assertEqual(len(first), 500)
        self.assertEqual([c.close for c in first], [c.close for c in second])
        for candle in first:
            self.assertGreaterEqual(candle.high, max(candle.open, candle.close))
            self.assertLessEqual(candle.low, min(candle.open, candle.close))
            self.assertGreater(candle.low, 0)
        self.assertTrue(all(first[i].time < first[i + 1].time for i in range(len(first) - 1)))

    def test_csv_roundtrip(self):
        candles = generate_synthetic("USDJPY", "M15", 120, seed=3)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data.csv"
            save_csv(candles, path)
            loaded = load_csv(path)
        self.assertEqual(len(candles), len(loaded))
        for original, restored in zip(candles, loaded):
            self.assertEqual(original.time, restored.time)
            self.assertAlmostEqual(original.close, restored.close, places=5)

    def test_parse_timestamp_formats(self):
        self.assertEqual(
            parse_timestamp("2024-01-02T03:04:05Z"),
            datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        )
        self.assertEqual(
            parse_timestamp("2024.01.02 03:04"),
            datetime(2024, 1, 2, 3, 4, tzinfo=timezone.utc),
        )
        self.assertEqual(parse_timestamp(0), datetime(1970, 1, 1, tzinfo=timezone.utc))


class MetricsTests(unittest.TestCase):
    def test_drawdown(self):
        values = [100.0, 110.0, 99.0, 105.0]
        pct, absolute = max_drawdown(values)
        self.assertAlmostEqual(pct, 10.0)
        self.assertAlmostEqual(absolute, 11.0)
        series = drawdown_series(values)
        self.assertAlmostEqual(series[2], -10.0)
        self.assertAlmostEqual(series[-1], -4.545454, places=4)

    def test_metrics_with_trades(self):
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        end = datetime(2024, 1, 11, tzinfo=timezone.utc)
        curve = [(start, 10_000.0), (end, 10_500.0)]
        trades = [
            Trade(1, "EURUSD", Direction.LONG, 0.1, 1.1, 1.11, start, end, 100.0, 0.0, 0.0, 100.0),
            Trade(2, "EURUSD", Direction.SHORT, 0.1, 1.11, 1.12, start, end, -50.0, 0.0, 0.0, -50.0),
        ]
        metrics = compute_metrics(curve, trades, 10_000.0, "H1")
        self.assertAlmostEqual(metrics["return_pct"], 5.0)
        self.assertAlmostEqual(metrics["win_rate_pct"], 50.0)
        self.assertAlmostEqual(metrics["profit_factor"], 2.0)
        self.assertAlmostEqual(metrics["net_profit"], 500.0)
        self.assertEqual(metrics["trades"], 2)


if __name__ == "__main__":
    unittest.main()
