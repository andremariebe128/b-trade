"""Tests de la couche MetaTrader 5 avec un faux terminal."""

from __future__ import annotations

import time
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from btrade.config import AccountConfig, MT5Config
from btrade.feeds import MT5Feed
from btrade.models import Direction
from btrade.mt5_broker import MT5Broker
from btrade.mt5_client import MT5Client, MT5NotDemoError, pip_size_for_digits


def _position(ticket: int, symbol: str, *, magic: int, price: float = 1.1000, volume: float = 0.01, type_: int = 0):
    return SimpleNamespace(
        ticket=ticket,
        symbol=symbol,
        magic=magic,
        price_open=price,
        volume=volume,
        type=type_,
        sl=1.0950 if type_ == 0 else 1.1050,
        tp=1.1100 if type_ == 0 else 1.0900,
        time=int(time.time()) - 3600,
    )


class FakeMT5:
    """Reproduction minimale de l'API MetaTrader5 pour les tests."""

    TIMEFRAME_M1 = 1
    TIMEFRAME_M5 = 5
    TIMEFRAME_M15 = 15
    TIMEFRAME_M30 = 30
    TIMEFRAME_H1 = 60
    TIMEFRAME_H4 = 240
    TIMEFRAME_D1 = 1440
    TIMEFRAME_W1 = 10080

    ACCOUNT_TRADE_MODE_DEMO = 0
    ACCOUNT_TRADE_MODE_CONTEST = 1
    ACCOUNT_TRADE_MODE_REAL = 2

    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = 6
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_TIME_GTC = 0
    ORDER_FILLING_FOK = 0
    ORDER_FILLING_IOC = 1
    ORDER_FILLING_RETURN = 2
    SYMBOL_FILLING_FOK = 1
    SYMBOL_FILLING_IOC = 2

    TRADE_RETCODE_DONE = 10009
    TRADE_RETCODE_DONE_PARTIAL = 10010
    TRADE_RETCODE_PLACED = 10008
    TRADE_RETCODE_REQUOTE = 10004
    TRADE_RETCODE_PRICE_CHANGED = 10020
    TRADE_RETCODE_PRICE_OFF = 10021
    TRADE_RETCODE_INVALID_FILL = 10030

    DEAL_ENTRY_IN = 0
    DEAL_ENTRY_OUT = 1
    DEAL_ENTRY_INOUT = 2
    DEAL_ENTRY_OUT_BY = 3
    DEAL_REASON_CLIENT = 3
    DEAL_REASON_EXPERT = 0
    DEAL_REASON_SL = 4
    DEAL_REASON_TP = 5
    DEAL_REASON_SO = 6

    def __init__(self, *, trade_mode: int = 0, filling_mask: int = 3, offset_hours: float = 2.0):
        now = int(time.time())
        self.initialized = False
        self.init_kwargs: dict = {}
        self.requests: list[dict] = []
        self.deals: list = []
        self.positions: list = []
        self._next_ticket = 1
        self._fail_fill_once = False

        self.account = SimpleNamespace(
            login=436055031,
            server="Exness-MT5Trial9",
            name="Demo",
            company="Exness",
            currency="USD",
            leverage=2000,
            balance=1000.0,
            equity=1000.0,
            margin=0.0,
            margin_free=1000.0,
            margin_level=0.0,
            trade_mode=trade_mode,
            trade_allowed=True,
            trade_expert=True,
        )
        self.terminal = SimpleNamespace(
            name="Fake MT5",
            build=5000,
            path="C:/Fake/terminal64.exe",
            connected=True,
            trade_allowed=True,
        )
        self.info = SimpleNamespace(
            name="EURUSDm",
            digits=5,
            trade_contract_size=100_000.0,
            volume_min=0.01,
            volume_step=0.01,
            volume_max=100.0,
            filling_mode=filling_mask,
            trade_stops_level=0,
            currency_base="EUR",
            currency_profit="USD",
            point=0.00001,
        )
        self.tick = SimpleNamespace(
            bid=1.10000,
            ask=1.10012,
            time=now + int(offset_hours * 3600),
        )
        self._rates = [
            {
                "time": now - (4 - i) * 900,
                "open": 1.1000 + i * 0.0001,
                "high": 1.1010 + i * 0.0001,
                "low": 1.0990 + i * 0.0001,
                "close": 1.1005 + i * 0.0001,
                "tick_volume": 100 + i,
            }
            for i in range(4)
        ]

    # --------------------------------------------------------- terminal
    def initialize(self, **_kwargs):
        self.init_kwargs = dict(_kwargs)
        self.initialized = True
        return True

    def shutdown(self):
        self.initialized = False

    def last_error(self):
        return (0, "ok")

    def terminal_info(self):
        return self.terminal

    def account_info(self):
        return self.account

    def symbol_info(self, name):
        return self.info if name == "EURUSDm" else None

    def symbols_get(self):
        return [self.info]

    def symbol_select(self, _name, _enable=True):
        return True

    def symbol_info_tick(self, _name):
        return self.tick

    def copy_rates_from_pos(self, _symbol, _tf, _start, _count):
        return self._rates[-int(_count) :]

    # ---------------------------------------------------------- positions
    def positions_get(self, **kwargs):
        result = list(self.positions)
        if "ticket" in kwargs:
            result = [p for p in result if p.ticket == kwargs["ticket"]]
        if "symbol" in kwargs:
            result = [p for p in result if p.symbol == kwargs["symbol"]]
        return tuple(result)

    def history_deals_get(self, **_kwargs):
        position = _kwargs.get("position")
        if position is None:
            return tuple(self.deals)
        return tuple(d for d in self.deals if d.position == position)

    def fail_next_fill(self):
        self._fail_fill_once = True

    # -------------------------------------------------------------- ordres
    def order_send(self, request):
        self.requests.append(dict(request))

        if (
            self._fail_fill_once
            and request.get("action") == self.TRADE_ACTION_DEAL
            and "position" not in request
        ):
            self._fail_fill_once = False
            return SimpleNamespace(retcode=self.TRADE_RETCODE_INVALID_FILL, comment="invalid fill")

        if request.get("action") == self.TRADE_ACTION_SLTP:
            for pos in self.positions:
                if pos.ticket == request["position"]:
                    pos.sl = request.get("sl", pos.sl)
                    pos.tp = request.get("tp", pos.tp)
            return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE, order=request["position"], price=0.0, comment="ok")

        if "position" in request:
            return self._close(request)
        return self._open(request)

    def _open(self, request):
        ticket = self._next_ticket
        self._next_ticket += 1
        price = float(request["price"])
        is_long = request["type"] == self.ORDER_TYPE_BUY
        direction = Direction.LONG if is_long else Direction.SHORT

        self.positions.append(
            SimpleNamespace(
                ticket=ticket,
                symbol=request["symbol"],
                magic=request["magic"],
                price_open=price,
                volume=float(request["volume"]),
                type=request["type"],
                sl=float(request.get("sl", 0.0)),
                tp=float(request.get("tp", 0.0)),
                time=int(time.time()),
            )
        )
        self.deals.append(
            SimpleNamespace(
                ticket=ticket,
                position=ticket,
                time=int(time.time()),
                price=price,
                volume=float(request["volume"]),
                profit=0.0,
                commission=0.0,
                swap=0.0,
                entry=self.DEAL_ENTRY_IN,
                reason=self.DEAL_REASON_EXPERT,
            )
        )
        _ = direction
        return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE, order=ticket, deal=ticket, price=price, comment="done")

    def _close(self, request):
        ticket = int(request["position"])
        raw = next((p for p in self.positions if p.ticket == ticket), None)
        if raw is None:
            return SimpleNamespace(retcode=10013, comment="position not found")

        price = float(request["price"])
        sign = 1 if raw.type == self.ORDER_TYPE_BUY else -1
        profit = (price - raw.price_open) * sign * 100_000.0 * raw.volume

        self.positions.remove(raw)
        self.deals.append(
            SimpleNamespace(
                ticket=self._next_ticket,
                position=ticket,
                time=int(time.time()),
                price=price,
                volume=raw.volume,
                profit=profit,
                commission=-0.50,
                swap=-0.20,
                entry=self.DEAL_ENTRY_OUT,
                reason=self.DEAL_REASON_CLIENT,
            )
        )
        return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE, order=self._next_ticket, deal=self._next_ticket, price=price, comment="done")


def _config(**overrides) -> MT5Config:
    values = dict(path="C:/Fake/terminal64.exe", max_retries=3, demo_only=True)
    values.update(overrides)
    return MT5Config(**values)


def _client(fake: FakeMT5) -> MT5Client:
    return MT5Client(_config(), "EURUSD", mt5_module=fake)


class MT5ClientTests(unittest.TestCase):
    def test_pip_size(self):
        self.assertAlmostEqual(pip_size_for_digits(5), 0.0001)
        self.assertAlmostEqual(pip_size_for_digits(3), 0.01)
        self.assertAlmostEqual(pip_size_for_digits(2), 0.01)
        self.assertAlmostEqual(pip_size_for_digits(4), 0.0001)

    def test_env_variables_override_config(self):
        fake = FakeMT5()
        env = {
            "BTRADE_MT5_PATH": "C:/CI/terminal64.exe",
            "BTRADE_MT5_LOGIN": "486163218",
            "BTRADE_MT5_PASSWORD": "secret-demo",
            "BTRADE_MT5_SERVER": "Exness-MT5Trial10",
        }
        with patch.dict("os.environ", env, clear=False):
            client = MT5Client(_config(), "EURUSD", mt5_module=fake)
        self.assertEqual(fake.init_kwargs["path"], env["BTRADE_MT5_PATH"])
        self.assertEqual(fake.init_kwargs["login"], 486163218)
        self.assertEqual(fake.init_kwargs["password"], env["BTRADE_MT5_PASSWORD"])
        self.assertEqual(fake.init_kwargs["server"], env["BTRADE_MT5_SERVER"])
        self.assertEqual(client.symbol, "EURUSDm")

    def test_resolves_symbol_suffix(self):
        fake = FakeMT5()
        client = _client(fake)
        self.assertEqual(client.symbol, "EURUSDm")
        self.assertEqual(fake.requests, [])

        info = client.symbol_info
        self.assertEqual(info.name, "EURUSDm")
        self.assertEqual(client.instrument.contract_size, 100_000.0)
        self.assertEqual(client.instrument.min_lot, 0.01)
        self.assertAlmostEqual(client.instrument.pip_size, 0.0001)
        self.assertEqual(client.instrument.base, "EUR")
        self.assertEqual(client.instrument.quote, "USD")

    def test_refuses_real_account(self):
        fake = FakeMT5(trade_mode=FakeMT5.ACCOUNT_TRADE_MODE_REAL)
        with self.assertRaises(MT5NotDemoError):
            _client(fake)

    def test_allows_real_when_demo_only_disabled(self):
        fake = FakeMT5(trade_mode=FakeMT5.ACCOUNT_TRADE_MODE_REAL)
        client = MT5Client(_config(demo_only=False), "EURUSD", mt5_module=fake, require_demo=False)
        self.assertFalse(client.is_demo)

    def test_detects_server_offset(self):
        client = _client(FakeMT5(offset_hours=2.0))
        self.assertEqual(client.server_utc_offset, 2.0)

        epoch = int(datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc).timestamp())
        converted = client.to_utc(epoch)
        self.assertEqual(converted.hour, 10)
        self.assertEqual(converted.tzinfo, timezone.utc)

    def test_filling_modes(self):
        client = _client(FakeMT5(filling_mask=3))
        self.assertEqual(client.filling_modes(), [0, 1])

        client = _client(FakeMT5(filling_mask=2))
        self.assertEqual(client.filling_modes(), [1])


class MT5BrokerTests(unittest.TestCase):
    def _broker(self, fake: FakeMT5, *, dry_run: bool = False) -> MT5Broker:
        client = _client(fake)
        return MT5Broker(client, AccountConfig(currency="USD", leverage=2000), magic=1234, deviation=10, dry_run=dry_run)

    def test_open_sends_market_order(self):
        fake = FakeMT5()
        broker = self._broker(fake)
        now = datetime.now(timezone.utc)

        pos = broker.open(Direction.LONG, 0.01, 1.1, now, 1.095, 1.11, "test", 1.0)

        self.assertIsNotNone(pos)
        self.assertEqual(len(fake.requests), 1)
        req = fake.requests[0]
        self.assertEqual(req["action"], FakeMT5.TRADE_ACTION_DEAL)
        self.assertEqual(req["type"], FakeMT5.ORDER_TYPE_BUY)
        self.assertEqual(req["symbol"], "EURUSDm")
        self.assertAlmostEqual(req["volume"], 0.01)
        self.assertAlmostEqual(req["sl"], 1.095)
        self.assertAlmostEqual(req["tp"], 1.11)
        self.assertEqual(req["magic"], 1234)
        self.assertEqual(broker.position.id, pos.id)

    def test_dry_run_sends_nothing(self):
        fake = FakeMT5()
        broker = self._broker(fake, dry_run=True)
        pos = broker.open(Direction.LONG, 0.01, 1.1, datetime.now(timezone.utc), 1.095, 1.11, "test", 1.0)
        self.assertIsNotNone(pos)
        self.assertEqual(fake.requests, [])
        self.assertIsNotNone(broker.position)

    def test_invalid_fill_retries_with_other_mode(self):
        fake = FakeMT5(filling_mask=3)
        fake.fail_next_fill()
        broker = self._broker(fake)

        pos = broker.open(Direction.LONG, 0.01, 1.1, datetime.now(timezone.utc), 1.095, 1.11, "test", 1.0)

        self.assertIsNotNone(pos)
        self.assertEqual(len(fake.requests), 2)
        self.assertNotEqual(fake.requests[0]["type_filling"], fake.requests[1]["type_filling"])

    def test_close_builds_trade_from_deals(self):
        fake = FakeMT5()
        broker = self._broker(fake)
        now = datetime.now(timezone.utc)
        broker.open(Direction.LONG, 0.01, 1.1, now, 1.095, 1.11, "test", 1.0)
        fake.tick.bid = 1.10112
        fake.tick.ask = 1.10124

        trade = broker.close(1, 1.1010, now, "signal")

        self.assertIsNotNone(trade)
        self.assertAlmostEqual(trade.gross_pnl, 1.0)  # 10 pips * 0.01 lot * 100000 = 1.0
        self.assertAlmostEqual(trade.commission, 0.50)
        self.assertAlmostEqual(trade.swap, -0.20)
        self.assertAlmostEqual(trade.net_pnl, 1.0 - 0.20 - 0.50)
        self.assertEqual(trade.reason_out, "signal")
        self.assertEqual(broker.position, None)
        self.assertEqual(len(broker.trades), 1)

    def test_check_stops_detects_server_side_close(self):
        fake = FakeMT5()
        broker = self._broker(fake)
        now = datetime.now(timezone.utc)
        broker.open(Direction.LONG, 0.01, 1.1, now, 1.095, 1.11, "test", 1.0)

        # Le serveur ferme la position (SL touche) : on simule la disparition.
        raw = fake.positions.pop(0)
        fake.deals.append(
            SimpleNamespace(
                ticket=99,
                position=raw.ticket,
                time=int(time.time()),
                price=1.0950,
                volume=raw.volume,
                profit=-5.0,
                commission=-0.50,
                swap=-0.10,
                entry=FakeMT5.DEAL_ENTRY_OUT,
                reason=FakeMT5.DEAL_REASON_SL,
            )
        )

        from btrade.models import Candle

        candle = Candle(now, 1.1000, 1.1005, 1.0940, 1.0945)
        closed = broker.check_stops(candle, 1.0)

        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0].reason_out, "stop_loss")
        self.assertEqual(broker.position, None)
        self.assertEqual(len(broker.trades), 1)

    def test_adopts_position_with_same_magic(self):
        fake = FakeMT5()
        fake.positions.append(_position(77, "EURUSDm", magic=1234))
        broker = self._broker(fake)
        self.assertEqual(broker.position.id, 77)
        self.assertEqual(broker.position.entry_reason, "adopted")

    def test_refuses_foreign_position(self):
        fake = FakeMT5()
        fake.positions.append(_position(77, "EURUSDm", magic=9999))
        with self.assertRaises(RuntimeError):
            self._broker(fake)

    def test_modify_sends_sltp(self):
        fake = FakeMT5()
        broker = self._broker(fake)
        broker.open(Direction.LONG, 0.01, 1.1, datetime.now(timezone.utc), 1.095, 1.11, "test", 1.0)

        broker.modify(1, stop_loss=1.0975)

        req = fake.requests[-1]
        self.assertEqual(req["action"], FakeMT5.TRADE_ACTION_SLTP)
        self.assertAlmostEqual(req["sl"], 1.0975)
        self.assertAlmostEqual(broker.position.stop_loss, 1.0975)


class MT5FeedTests(unittest.TestCase):
    def test_history_excludes_forming_bar(self):
        fake = FakeMT5()
        client = _client(fake)
        feed = MT5Feed("EURUSD", "M15", 3, 0.5, client=client)

        history = feed.history()
        self.assertEqual(len(history), 3)
        self.assertEqual(history[-1].time, client.to_utc(fake._rates[-2]["time"]))
        self.assertLess(history[-1].time, client.to_utc(fake._rates[-1]["time"]))


if __name__ == "__main__":
    unittest.main()
