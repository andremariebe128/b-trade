"""Tests de configuration et de generation des rapports."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from btrade.config import Config, load_config
from btrade.data import generate_synthetic
from btrade.backtest import run_backtest
from btrade.report import render_html, write_reports

from .helpers import make_config


class ConfigTests(unittest.TestCase):
    def test_load_example_config(self):
        cfg = load_config("config.toml")
        self.assertEqual(cfg.account.currency, "USD")
        self.assertEqual(cfg.data.timeframe, "H1")
        self.assertEqual(cfg.strategy.name, "sma_cross")
        self.assertEqual(cfg.data.provider, "synthetic")

    def test_invalid_provider(self):
        cfg = Config()
        cfg.data.provider = "binance"
        with self.assertRaises(ValueError):
            cfg.validate()

    def test_invalid_timeframe(self):
        cfg = Config()
        cfg.data.timeframe = "X9"
        with self.assertRaises(ValueError):
            cfg.validate()

    def test_unknown_keys_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.toml"
            path.write_text(
                '[data]\nsymbol = "GBPUSD"\ntimeframe = "H4"\nfoo = 1\n',
                encoding="utf-8",
            )
            cfg = load_config(path)
        self.assertEqual(cfg.data.symbol, "GBPUSD")
        self.assertEqual(cfg.data.timeframe, "H4")


class ReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = make_config()
        cfg.data.bars = 600
        cfg.backtest.warmup_bars = 50
        cfg.risk.mode = "risk"
        cfg.risk.risk_per_trade_pct = 0.5
        cfg.risk.max_drawdown_pct = 0.0
        cfg.strategy.name = "ema_cross"
        cfg.strategy.params = {"fast": 5, "slow": 13, "atr_stop_mult": 1.0}
        candles = generate_synthetic("EURUSD", "H1", 600, seed=5)
        cls.result = run_backtest(cfg, candles=candles)

    def test_html_contains_sections(self):
        html = render_html(self.result)
        self.assertIn("<html", html)
        self.assertIn("Courbe d'equity", html)
        self.assertIn("B_Trade", html)
        self.assertIn("<svg", html)

    def test_write_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = write_reports(self.result, tmp)
            for key in ("html", "latest", "trades", "equity", "metrics"):
                self.assertIn(key, paths)
                self.assertTrue(paths[key].exists(), key)
            self.assertGreater(paths["latest"].stat().st_size, 1000)


if __name__ == "__main__":
    unittest.main()
