"""Tests de la couche OANDA v20 avec un faux serveur HTTP."""

from __future__ import annotations

import json as jsonlib
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import urlsplit

from btrade.config import AccountConfig, Config, OandaConfig
from btrade.feeds import OandaFeed
from btrade.live import build_oanda_session, run_live
from btrade.models import Candle, Direction
from btrade.strategies import create_strategy
from btrade.oanda import (
    OandaBroker,
    OandaClient,
    OandaNotDemoError,
    parse_time,
)

ACCOUNT_ID = "101-001-1234567-001"
BASE = f"/v3/accounts/{ACCOUNT_ID}"

SUMMARY = {
    "account": {
        "id": ACCOUNT_ID,
        "currency": "USD",
        "balance": "1000.0000",
        "NAV": "1000.0000",
        "unrealizedPL": "0.0000",
        "marginUsed": "0.0000",
        "marginAvailable": "1000.0000",
        "marginRate": "0.05",
        "openTradeCount": 0,
        "lastTransactionID": "10",
    }
}

INSTRUMENTS = {
    "instruments": [
        {
            "name": "EUR_USD",
            "type": "CURRENCY",
            "displayName": "EUR/USD",
            "pipLocation": -4,
            "displayPrecision": 5,
            "tradeUnitsPrecision": 0,
            "minimumTradeSize": "1",
            "maximumOrderUnits": "100000000",
            "marginRate": "0.05",
        }
    ]
}

PRICING = {
    "prices": [
        {
            "instrument": "EUR_USD",
            "time": "2026-01-01T12:00:00.000000000Z",
            "bids": [{"price": "1.10000", "liquidity": 1_000_000}],
            "asks": [{"price": "1.10012", "liquidity": 1_000_000}],
            "closeoutBid": "1.10000",
            "closeoutAsk": "1.10012",
            "tradeable": True,
        }
    ]
}

CANDLES = {
    "instrument": "EUR_USD",
    "granularity": "M15",
    "candles": [
        {
            "complete": True,
            "volume": 120,
            "time": "2026-01-01T11:45:00.000000000Z",
            "mid": {"o": "1.10000", "h": "1.10100", "l": "1.09950", "c": "1.10050"},
        },
        {
            "complete": False,
            "volume": 12,
            "time": "2026-01-01T12:00:00.000000000Z",
            "mid": {"o": "1.10050", "h": "1.10060", "l": "1.10040", "c": "1.10055"},
        },
    ],
}


class FakeResponse:
    def __init__(self, status_code: int = 200, payload: dict | None = None) -> None:
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = jsonlib.dumps(self._payload)
        self.content = self.text.encode("utf-8")

    def json(self) -> dict:
        return self._payload


class FakeSession:
    """Routeur HTTP minimal : (methode, chemin) -> charge utile JSON."""

    def __init__(self) -> None:
        self.headers: dict = {}
        self.calls: list[dict] = []
        self.routes: dict[tuple[str, str], object] = {}
        self.closed = False

    def request(self, method, url, params=None, json=None, timeout=None):
        path = urlsplit(url).path
        self.calls.append(
            {
                "method": method.upper(),
                "path": path,
                "params": params,
                "body": json,
                "timeout": timeout,
            }
        )
        route = self.routes.get((method.upper(), path))
        if route is None:
            raise AssertionError(f"Route non simulee: {method} {path}")
        if callable(route):
            result = route(params=params, body=json)
            if isinstance(result, FakeResponse):
                return result
            return FakeResponse(200, result)
        return FakeResponse(200, route)

    def close(self) -> None:
        self.closed = True


def _session() -> FakeSession:
    session = FakeSession()
    session.routes.update(
        {
            ("GET", f"{BASE}/summary"): SUMMARY,
            ("GET", f"{BASE}/instruments"): INSTRUMENTS,
            ("GET", f"{BASE}/pricing"): PRICING,
            ("GET", f"{BASE}/openTrades"): {"trades": []},
            ("GET", f"{BASE}/transactions"): {"pages": [], "lastTransactionID": "10"},
        }
    )
    return session


def _cfg(**overrides) -> OandaConfig:
    values = dict(
        account_id=ACCOUNT_ID,
        token="fake-token",
        env="practice",
        timeout=2.0,
        max_retries=2,
    )
    values.update(overrides)
    return OandaConfig(**values)


def _client(session: FakeSession, **overrides) -> OandaClient:
    return OandaClient(_cfg(**overrides), "EUR_USD", http=session)


def _broker(session: FakeSession, *, dry_run: bool = False) -> OandaBroker:
    return OandaBroker(
        _client(session),
        AccountConfig(currency="USD", leverage=20),
        dry_run=dry_run,
    )


class OandaClientTests(unittest.TestCase):
    def test_parses_nanosecond_timestamps(self):
        parsed = parse_time("2026-01-01T12:00:01.123456789Z")
        self.assertEqual(parsed.tzinfo, timezone.utc)
        self.assertEqual(parsed.microsecond, 123456)

    def test_practice_uses_practice_url(self):
        client = _client(_session())
        self.assertTrue(client.is_demo)
        self.assertIn("api-fxpractice", client.base_url)
        self.assertEqual(client.symbol, "EUR_USD")
        self.assertAlmostEqual(client.instrument.pip_size, 0.0001)
        self.assertEqual(client.instrument.digits, 5)
        self.assertEqual(client.instrument.min_lot, 0.00001)
        self.assertAlmostEqual(client.instrument.lot_step, 0.00001)
        self.assertEqual(client.leverage, 20)
        self.assertAlmostEqual(client.balance, 1000.0)

    def test_refuses_live_when_demo_only(self):
        with self.assertRaises(OandaNotDemoError):
            _client(_session(), env="live")

    def test_accepts_live_when_demo_only_disabled(self):
        client = OandaClient(
            _cfg(env="live", demo_only=False),
            "EUR_USD",
            http=_session(),
            require_demo=False,
        )
        self.assertFalse(client.is_demo)
        self.assertIn("api-fxtrade", client.base_url)

    def test_missing_token_is_explicit(self):
        with patch.dict("os.environ", {"OANDA_API_TOKEN": ""}, clear=False):
            with self.assertRaises(RuntimeError) as ctx:
                _client(_session(), token="")
        self.assertIn("OANDA_API_TOKEN", str(ctx.exception))

    def test_env_variables_override_config(self):
        env = {
            "OANDA_API_TOKEN": "env-token",
            "OANDA_ACCOUNT_ID": ACCOUNT_ID,
            "OANDA_ENV": "practice",
        }
        with patch.dict("os.environ", env, clear=False):
            client = OandaClient(_cfg(token="", account_id=""), "EURUSD", http=_session())
        self.assertEqual(client.token, "env-token")
        self.assertEqual(client.account_id, ACCOUNT_ID)
        self.assertEqual(client.symbol, "EUR_USD")
        self.assertIn("Bearer env-token", client.http.headers["Authorization"])

    def test_candles_exclude_forming_bar(self):
        session = _session()
        session.routes[("GET", "/v3/instruments/EUR_USD/candles")] = CANDLES
        client = _client(session)

        candles = client.candles("M15", 5)

        self.assertEqual(len(candles), 1)
        self.assertEqual(candles[0].time.hour, 11)
        self.assertAlmostEqual(candles[0].close, 1.1005)
        call = [c for c in session.calls if c["path"].endswith("/candles")][-1]
        self.assertEqual(call["params"]["count"], 6)  # count + 1 pour ecarter la bougie en cours
        self.assertEqual(call["params"]["price"], "M")


class OandaBrokerTests(unittest.TestCase):
    def test_open_sends_units_and_server_side_stops(self):
        session = _session()
        session.routes[("POST", f"{BASE}/orders")] = {
            "orderFillTransaction": {
                "id": "11",
                "time": "2026-01-01T12:00:01.123456789Z",
                "price": "1.10012",
                "instrument": "EUR_USD",
                "units": "2000",
                "tradesOpened": [{"tradeID": "42", "units": "2000", "price": "1.10012"}],
            },
            "lastTransactionID": "11",
        }
        broker = _broker(session)
        now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

        pos = broker.open(Direction.LONG, 0.02, 1.1, now, 1.0975, 1.105, "test", 1.0)

        self.assertIsNotNone(pos)
        self.assertEqual(pos.id, 42)
        self.assertAlmostEqual(pos.lots, 0.02)
        self.assertAlmostEqual(pos.entry_price, 1.10012)
        self.assertEqual(broker.position.id, 42)

        order = [c for c in session.calls if c["method"] == "POST"][-1]["body"]["order"]
        self.assertEqual(order["instrument"], "EUR_USD")
        self.assertEqual(order["units"], "2000")
        self.assertEqual(order["type"], "MARKET")
        self.assertEqual(order["stopLossOnFill"]["price"], "1.09750")
        self.assertEqual(order["takeProfitOnFill"]["price"], "1.10500")
        self.assertEqual(order["clientExtensions"]["comment"], "test")

    def test_open_sell_uses_negative_units(self):
        session = _session()
        session.routes[("POST", f"{BASE}/orders")] = {
            "orderFillTransaction": {
                "id": "11",
                "time": "2026-01-01T12:00:00Z",
                "price": "1.10000",
                "tradesOpened": [{"tradeID": "43", "units": "-2000", "price": "1.10000"}],
            }
        }
        broker = _broker(session)

        pos = broker.open(
            Direction.SHORT, 0.02, 1.1, datetime.now(timezone.utc), 1.1025, 1.095, "short", 1.0
        )

        self.assertIsNotNone(pos)
        self.assertEqual(pos.direction, Direction.SHORT)
        order = [c for c in session.calls if c["method"] == "POST"][-1]["body"]["order"]
        self.assertEqual(order["units"], "-2000")

    def test_rejected_order_returns_none(self):
        session = _session()
        session.routes[("POST", f"{BASE}/orders")] = {
            "orderRejectTransaction": {"rejectReason": "INSUFFICIENT_MARGIN"}
        }
        broker = _broker(session)

        pos = broker.open(
            Direction.LONG, 0.02, 1.1, datetime.now(timezone.utc), 1.0975, 1.105, "test", 1.0
        )

        self.assertIsNone(pos)
        self.assertIsNone(broker.position)

    def test_dry_run_sends_no_order(self):
        session = _session()
        broker = _broker(session, dry_run=True)

        pos = broker.open(
            Direction.LONG, 0.02, 1.1, datetime.now(timezone.utc), 1.0975, 1.105, "test", 1.0
        )

        self.assertIsNotNone(pos)
        self.assertFalse(any(c["method"] == "POST" for c in session.calls))
        self.assertIsNotNone(broker.position)

    def test_close_builds_trade_from_fill(self):
        session = _session()
        session.routes[("POST", f"{BASE}/orders")] = {
            "orderFillTransaction": {
                "id": "11",
                "time": "2026-01-01T12:00:00Z",
                "price": "1.10012",
                "tradesOpened": [{"tradeID": "42", "units": "2000", "price": "1.10012"}],
            }
        }
        session.routes[("PUT", f"{BASE}/trades/42/close")] = {
            "orderFillTransaction": {
                "id": "12",
                "time": "2026-01-01T13:00:00Z",
                "price": "1.10200",
                "pl": "3.76",
                "tradesClosed": [
                    {
                        "tradeID": "42",
                        "units": "2000",
                        "price": "1.10200",
                        "realizedPL": "3.76",
                        "financing": "-0.10",
                    }
                ],
            }
        }
        broker = _broker(session)
        now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        broker.open(Direction.LONG, 0.02, 1.1, now, 1.0975, 1.105, "test", 1.0)

        trade = broker.close(42, 1.101, now, "signal")

        self.assertIsNotNone(trade)
        self.assertAlmostEqual(trade.exit_price, 1.102)
        self.assertAlmostEqual(trade.gross_pnl, 3.76)
        self.assertAlmostEqual(trade.swap, -0.10)
        self.assertAlmostEqual(trade.commission, 0.0)
        self.assertAlmostEqual(trade.net_pnl, 3.66)
        self.assertAlmostEqual(trade.pips, 18.8, places=4)
        self.assertEqual(trade.reason_out, "signal")
        self.assertIsNone(broker.position)
        self.assertEqual(len(broker.trades), 1)

    def test_check_stops_reconciles_server_side_close(self):
        session = _session()
        session.routes[("POST", f"{BASE}/orders")] = {
            "orderFillTransaction": {
                "id": "11",
                "time": "2026-01-01T12:00:00Z",
                "price": "1.10012",
                "tradesOpened": [{"tradeID": "42", "units": "2000", "price": "1.10012"}],
            }
        }
        broker = _broker(session)
        now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        broker.open(Direction.LONG, 0.02, 1.1, now, 1.0975, 1.105, "test", 1.0)

        # Le serveur a ferme le trade : openTrades est vide, la transaction existe.
        session.routes[("GET", f"{BASE}/transactions")] = {
            "pages": [
                {
                    "id": "12",
                    "transactions": [
                        {
                            "id": "12",
                            "type": "ORDER_FILL",
                            "time": "2026-01-01T12:30:00Z",
                            "reason": "STOP_LOSS_ORDER",
                            "tradesClosed": [
                                {
                                    "tradeID": "42",
                                    "units": "2000",
                                    "price": "1.09750",
                                    "realizedPL": "-5.24",
                                    "financing": "-0.02",
                                }
                            ],
                        }
                    ],
                }
            ]
        }
        candle = Candle(
            now, 1.1000, 1.1005, 1.0970, 1.0972
        )

        closed = broker.check_stops(candle, 1.0)

        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0].reason_out, "stop_loss")
        self.assertAlmostEqual(closed[0].exit_price, 1.0975)
        self.assertAlmostEqual(closed[0].net_pnl, -5.26)
        self.assertIsNone(broker.position)
        self.assertEqual(len(broker.trades), 1)

    def test_adopts_existing_trade(self):
        session = _session()
        session.routes[("GET", f"{BASE}/openTrades")] = {
            "trades": [
                {
                    "id": "77",
                    "instrument": "EUR_USD",
                    "price": "1.10000",
                    "openTime": "2026-01-01T10:00:00Z",
                    "initialUnits": "2000",
                    "currentUnits": "2000",
                    "stopLossOrder": {"price": "1.09500"},
                    "takeProfitOrder": {"price": "1.11000"},
                }
            ]
        }

        broker = _broker(session)

        self.assertIsNotNone(broker.position)
        pos = broker.position
        self.assertEqual(pos.id, 77)
        self.assertEqual(pos.direction, Direction.LONG)
        self.assertAlmostEqual(pos.lots, 0.02)
        self.assertEqual(pos.entry_reason, "adopted")
        self.assertAlmostEqual(pos.stop_loss, 1.095)
        self.assertAlmostEqual(pos.take_profit, 1.11)

    def test_refuses_multiple_open_trades(self):
        session = _session()
        session.routes[("GET", f"{BASE}/openTrades")] = {
            "trades": [
                {
                    "id": "77",
                    "instrument": "EUR_USD",
                    "price": "1.10000",
                    "openTime": "2026-01-01T10:00:00Z",
                    "currentUnits": "2000",
                },
                {
                    "id": "78",
                    "instrument": "EUR_USD",
                    "price": "1.10000",
                    "openTime": "2026-01-01T10:05:00Z",
                    "currentUnits": "2000",
                },
            ]
        }
        with self.assertRaises(RuntimeError):
            _broker(session)

    def test_modify_sends_dependent_orders(self):
        session = _session()
        session.routes[("POST", f"{BASE}/orders")] = {
            "orderFillTransaction": {
                "id": "11",
                "time": "2026-01-01T12:00:00Z",
                "price": "1.10012",
                "tradesOpened": [{"tradeID": "42", "units": "2000", "price": "1.10012"}],
            }
        }
        broker = _broker(session)
        session.routes[("GET", f"{BASE}/openTrades")] = {
            "trades": [
                {
                    "id": "42",
                    "instrument": "EUR_USD",
                    "price": "1.10012",
                    "openTime": "2026-01-01T12:00:00Z",
                    "currentUnits": "2000",
                }
            ]
        }
        session.routes[("PUT", f"{BASE}/trades/42/orders")] = {
            "lastTransactionID": "12"
        }
        broker.open(
            Direction.LONG, 0.02, 1.1, datetime.now(timezone.utc), 1.0975, 1.105, "test", 1.0
        )

        broker.modify(42, stop_loss=1.099)

        call = [c for c in session.calls if c["method"] == "PUT"][-1]
        self.assertEqual(call["path"], f"{BASE}/trades/42/orders")
        self.assertEqual(call["body"]["stopLoss"]["price"], "1.09900")
        self.assertNotIn("takeProfit", call["body"])
        self.assertAlmostEqual(broker.position.stop_loss, 1.099)


class OandaFeedTests(unittest.TestCase):
    def test_history_excludes_forming_bar(self):
        session = _session()
        session.routes[("GET", "/v3/instruments/EUR_USD/candles")] = CANDLES
        client = _client(session)

        feed = OandaFeed("EUR_USD", "M15", 5, 0.5, client=client)

        history = feed.history()
        self.assertEqual(len(history), 1)
        self.assertEqual(feed.last_time, history[-1].time)
        self.assertEqual(history[-1].time.hour, 11)


def _candle_rows(count: int) -> list[dict]:
    """Fabrique un historique M15 synthetique au format OANDA."""
    rows = []
    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    for i in range(count):
        price = 1.1000 + (0.0004 if i % 2 else -0.0004) + i * 0.000001
        rows.append(
            {
                "complete": True,
                "volume": 100 + i,
                "time": (start + timedelta(minutes=15 * i)).strftime(
                    "%Y-%m-%dT%H:%M:%S.000000000Z"
                ),
                "mid": {
                    "o": f"{price:.5f}",
                    "h": f"{price + 0.0002:.5f}",
                    "l": f"{price - 0.0002:.5f}",
                    "c": f"{price:.5f}",
                },
            }
        )
    return rows


class OandaIntegrationTests(unittest.TestCase):
    def test_feed_history_wires_into_session(self):
        session_http = _session()
        session_http.routes[("GET", "/v3/instruments/EUR_USD/candles")] = {
            "candles": _candle_rows(130)
        }
        client = _client(session_http)

        cfg = Config()
        cfg.data.provider = "oanda"
        cfg.data.symbol = "EUR_USD"
        cfg.data.timeframe = "M15"
        cfg.backtest.warmup_bars = 100
        cfg.paper.poll_seconds = 0.5
        strategy = create_strategy(
            "sma_cross", {"fast": 2, "slow": 4, "atr_period": 2, "atr_stop_mult": 1.0}
        )
        engine, broker = build_oanda_session(cfg, client, strategy, dry_run=True)
        feed = OandaFeed("EUR_USD", "M15", 100, 0.5, client=client)

        history = feed.history()
        self.assertEqual(len(history), 100)
        for candle in history:
            engine.process(candle)

        self.assertEqual(engine.index, 100)
        self.assertIsNotNone(broker.instrument)
        self.assertEqual(broker.currency, "USD")
        # La session a bien tourne sur l'historique sans envoyer d'ordre.
        self.assertFalse(any(call["method"] == "POST" for call in session_http.calls))

    def test_run_live_dry_run_processes_history_and_stops(self):
        """Le flux OANDA s'arrete proprement apres max_bars bougies (dry-run)."""
        session_http = _session()
        state = {"rows": 130}

        def candles_route(params=None, body=None):
            # Chaque appel ajoute des bougies : le flux a de quoi avancer.
            state["rows"] += 5
            return {"candles": _candle_rows(state["rows"])}

        session_http.routes[("GET", "/v3/instruments/EUR_USD/candles")] = candles_route
        cfg = Config()
        cfg.data.provider = "oanda"
        cfg.data.symbol = "EUR_USD"
        cfg.data.timeframe = "M15"
        cfg.backtest.warmup_bars = 100
        cfg.paper.max_bars = 20
        cfg.paper.poll_seconds = 0.5
        cfg.account.initial_balance = 1000.0
        cfg.strategy.name = "sma_cross"
        cfg.strategy.params = {
            "fast": 2,
            "slow": 4,
            "atr_period": 2,
            "atr_stop_mult": 1.0,
        }

        with patch("btrade.live.OandaClient", return_value=_client(session_http)):
            with patch("btrade.feeds.time.sleep", return_value=None):
                result = run_live(cfg, dry_run=True)

        self.assertEqual(result.mode, "live_dry_run")
        self.assertGreaterEqual(result.final_equity, 0.0)
        self.assertFalse(any(call["method"] == "POST" for call in session_http.calls))


class OandaConfigTests(unittest.TestCase):
    def test_oanda_provider_and_env_are_validated(self):
        cfg = Config()
        cfg.data.provider = "OANDA"
        cfg.oanda.account_id = ACCOUNT_ID
        cfg.oanda.token = "x"
        cfg.validate()
        self.assertEqual(cfg.data.provider, "oanda")
        self.assertEqual(cfg.oanda.env, "practice")

    def test_live_env_with_demo_only_is_refused(self):
        cfg = Config()
        cfg.oanda.env = "live"
        cfg.oanda.demo_only = True
        with self.assertRaises(ValueError):
            cfg.validate()


if __name__ == "__main__":
    unittest.main()
