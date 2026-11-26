"""Tests des sous-agents du mode « un passage » (cron GitHub Actions)."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from btrade.agents import (
    BrokerLedger,
    MarketAgent,
    RiskAgent,
    SignalAgent,
    Supervisor,
)
from btrade.config import AgentsConfig, Config
from btrade.models import Candle, Direction
from btrade.mt5_broker import MT5Broker
from btrade.mt5_client import MT5Client
from btrade.strategies import create_strategy

from .test_mt5 import FakeMT5, _config

MAGIC = 777
NOW = datetime(2026, 11, 18, 10, 7, tzinfo=timezone.utc)  # mercredi
LAST_OPEN = datetime(2026, 11, 18, 9, 45, tzinfo=timezone.utc)  # cloture 10:00 -> age 7 min
PARAMS = {"fast": 3, "slow": 6, "atr_period": 3, "atr_stop_mult": 1.5}


# --------------------------------------------------------------------- faux MT5
class AgentFake(FakeMT5):
    """FakeMT5 avec des deals realistes (magic, symbole, position_id, commentaire)."""

    def __init__(self, now: datetime = NOW, **kwargs):
        super().__init__(offset_hours=0.0, **kwargs)
        self.now = now
        self.tick.time = self.epoch()
        self.history_calls = 0
        self.delay_history = 0
        self.reject_sltp = False

    def epoch(self, minutes_ago: float = 0) -> int:
        return int((self.now - timedelta(minutes=minutes_ago)).timestamp())

    def set_price(self, bid: float) -> None:
        self.tick.bid = bid
        self.tick.ask = round(bid + 0.00012, 5)

    def add_position(self, ticket=1, *, type_=0, price=1.1000, sl=None, tp=None, magic=MAGIC,
                     minutes_ago=30, volume=0.02, symbol="EURUSDm", with_deal=True):
        if sl is None:
            sl = price - 0.0025 if type_ == 0 else price + 0.0025
        if tp is None:
            tp = price + 0.0050 if type_ == 0 else price - 0.0050
        self.positions.append(SimpleNamespace(
            ticket=ticket, symbol=symbol, magic=magic, price_open=price, volume=volume,
            type=type_, sl=sl, tp=tp, time=self.epoch(minutes_ago)))
        if with_deal:  # le vrai MT5 garde toujours le deal d'entree d'une position
            self.add_deal(position_id=ticket, entry=self.DEAL_ENTRY_IN, minutes_ago=minutes_ago,
                          magic=magic, type_=type_, symbol=symbol)

    def add_deal(self, *, position_id=0, entry=None, minutes_ago=60, profit=0.0, commission=0.0,
                 swap=0.0, magic=MAGIC, type_=0, comment="", symbol="EURUSDm"):
        self.deals.append(SimpleNamespace(
            ticket=len(self.deals) + 100, position=position_id, position_id=position_id,
            time=self.epoch(minutes_ago), price=1.1, volume=0.02, profit=profit,
            commission=commission, swap=swap, fee=0.0,
            entry=self.DEAL_ENTRY_IN if entry is None else entry, reason=self.DEAL_REASON_EXPERT,
            magic=magic, symbol=symbol, type=type_, comment=comment))

    def add_closed_trade(self, pid, *, minutes_ago, net, magic=MAGIC):
        self.add_deal(position_id=pid, entry=self.DEAL_ENTRY_IN, minutes_ago=minutes_ago + 30, magic=magic)
        self.add_deal(position_id=pid, entry=self.DEAL_ENTRY_OUT, minutes_ago=minutes_ago, profit=net, magic=magic)

    def add_balance(self, minutes_ago, amount):
        self.add_deal(position_id=0, entry=self.DEAL_ENTRY_IN, minutes_ago=minutes_ago,
                      profit=amount, magic=0, type_=2, symbol="")

    def order_send(self, request):
        if self.reject_sltp and request.get("action") == self.TRADE_ACTION_SLTP:
            self.requests.append(dict(request))
            return SimpleNamespace(retcode=10016, comment="invalid stops")
        return super().order_send(request)

    def history_deals_get(self, **kwargs):
        position = kwargs.get("position")
        if position is not None and self.delay_history > 0:
            self.delay_history -= 1
            return ()
        return super().history_deals_get(**kwargs)

    def _open(self, request):
        ticket = self._next_ticket
        self._next_ticket += 1
        price = float(request["price"])
        self.positions.append(SimpleNamespace(
            ticket=ticket, symbol=request["symbol"], magic=request["magic"], price_open=price,
            volume=float(request["volume"]), type=request["type"], sl=float(request.get("sl", 0.0)),
            tp=float(request.get("tp", 0.0)), time=self.epoch()))
        self.add_deal(position_id=ticket, entry=self.DEAL_ENTRY_IN, minutes_ago=0,
                      magic=request["magic"], comment=request.get("comment", ""),
                      type_=request["type"])
        return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE, order=ticket, deal=ticket,
                               price=price, comment="done")

    def _close(self, request):
        ticket = int(request["position"])
        raw = next((p for p in self.positions if p.ticket == ticket), None)
        if raw is None:
            return SimpleNamespace(retcode=10013, comment="position not found")
        price = float(request["price"])
        sign = 1 if raw.type == self.ORDER_TYPE_BUY else -1
        profit = (price - raw.price_open) * sign * 100_000.0 * raw.volume
        self.positions.remove(raw)
        self.add_deal(position_id=ticket, entry=self.DEAL_ENTRY_OUT, minutes_ago=0, profit=profit,
                      magic=raw.magic, type_=1 - raw.type)
        return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE, order=0, deal=0, price=price, comment="done")

    def opens(self):
        return [r for r in self.requests if r.get("action") == self.TRADE_ACTION_DEAL and "position" not in r]

    def closes(self):
        return [r for r in self.requests if r.get("action") == self.TRADE_ACTION_DEAL and "position" in r]

    def modifies(self):
        return [r for r in self.requests if r.get("action") == self.TRADE_ACTION_SLTP]


# ------------------------------------------------------------------- utilitaires
def make_cfg(**agent_overrides) -> Config:
    cfg = Config()
    cfg.data.symbol = "EURUSD"
    cfg.data.timeframe = "M15"
    cfg.data.provider = "mt5"
    cfg.backtest.warmup_bars = 60
    cfg.strategy.name = "sma_cross"
    cfg.strategy.params = dict(PARAMS)
    cfg.risk.mode = "risk"
    cfg.risk.risk_per_trade_pct = 0.5
    cfg.risk.max_drawdown_pct = 10.0
    cfg.risk.default_stop_pips = 25.0
    cfg.risk.risk_reward = 2.0
    cfg.risk.max_spread_pips = 2.5
    cfg.mt5.magic = MAGIC
    cfg.mt5.server_utc_offset = 0.0
    cfg.account.initial_balance = 1000.0
    cfg.account.conversion = {"EURUSD": 1.10}
    for key, value in agent_overrides.items():
        setattr(cfg.agents, key, value)
    cfg.validate()
    return cfg


def prices_down_up(down=25, up=30, end=1.1000):
    prices = [1.1300 - 0.0004 * i for i in range(down)]
    prices += [prices[-1] + 0.0007 * (i + 1) for i in range(up)]
    shift = end - prices[-1]
    return [p + shift for p in prices]


def make_candles(prices, last_open=LAST_OPEN):
    n = len(prices)
    out = []
    for i, close in enumerate(prices):
        opened = prices[i - 1] if i else close
        out.append(Candle(
            time=last_open - timedelta(minutes=15 * (n - 1 - i)),
            open=opened, high=max(opened, close) + 0.0004, low=min(opened, close) - 0.0004,
            close=close, volume=100.0))
    return out


def factory(cfg):
    return lambda: create_strategy(cfg.strategy.name, cfg.strategy.params)


def cross_prefix_length(cfg, instrument) -> int:
    """Plus petit n tel que la strategie passe a +1 sur la n-ieme bougie."""
    all_prices = prices_down_up()
    agent = SignalAgent(factory(cfg), cfg.agents, instrument)
    for n in range(15, len(all_prices) + 1):
        view = agent.evaluate(make_candles(all_prices[:n]), None)
        if view.target == 1 and view.bars_since_change == 0:
            return n
    raise AssertionError("aucun croisement haussier trouve")


def client_for(fake) -> MT5Client:
    return MT5Client(_config(server_utc_offset=0.0), "EURUSD", mt5_module=fake)


def fresh_long_setup(cfg=None, fake=None):
    """Retourne (cfg, fake, client, candles) avec un croisement haussier sur la derniere bougie."""
    cfg = cfg or make_cfg()
    fake = fake or AgentFake()
    client = client_for(fake)
    n = cross_prefix_length(cfg, client.instrument)
    candles = make_candles(prices_down_up()[:n])
    fake.set_price(candles[-1].close)
    return cfg, fake, client, candles


def run(cfg, fake, client, candles, dry_run=False, now=NOW):
    return Supervisor(
        cfg, client, dry_run=dry_run, now=lambda: now, candles=candles, sync_delay=0.0
    ).run()


# ================================================================== grand-livre
class LedgerTests(unittest.TestCase):
    def _ledger(self, fake, **kw):
        client = client_for(fake)
        return BrokerLedger(client, magic=MAGIC, symbol=client.symbol, sync_delay=0.0, **kw)

    def test_peak_and_drawdown_rebuilt_from_deals(self):
        fake = AgentFake()
        # depot 1000 -> +150 -> -250 : solde 900, pic 1150
        fake.add_balance(60 * 24 * 5, 1000.0)
        fake.add_closed_trade(1, minutes_ago=60 * 24 * 3, net=150.0)
        fake.add_closed_trade(2, minutes_ago=60 * 24, net=-250.0)
        fake.account.balance, fake.account.equity = 900.0, 900.0
        view = self._ledger(fake).snapshot(NOW)
        self.assertAlmostEqual(view.peak_balance, 1150.0)
        self.assertAlmostEqual(view.drawdown_pct, (1150 - 900) / 1150 * 100, places=4)

    def test_track_since_resets_the_peak(self):
        fake = AgentFake()
        fake.add_balance(60 * 24 * 5, 1000.0)
        fake.add_closed_trade(1, minutes_ago=60 * 24 * 3, net=150.0)
        fake.add_closed_trade(2, minutes_ago=60 * 24, net=-250.0)
        fake.account.balance, fake.account.equity = 900.0, 900.0
        # reprise apres la perte (date + heure) : le pic repart du solde actuel
        since = (NOW - timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M")
        view = self._ledger(fake, track_since=since).snapshot(NOW)
        self.assertAlmostEqual(view.peak_balance, 900.0)
        self.assertAlmostEqual(view.drawdown_pct, 0.0)

    def test_track_since_before_the_loss_keeps_the_drawdown(self):
        fake = AgentFake()
        fake.add_closed_trade(1, minutes_ago=60 * 24, net=-250.0)
        fake.account.balance, fake.account.equity = 900.0, 900.0
        since = (NOW - timedelta(days=3)).date().isoformat()
        view = self._ledger(fake, track_since=since).snapshot(NOW)
        self.assertAlmostEqual(view.peak_balance, 1150.0)

    def test_day_stats_entries_and_losing_streak(self):
        fake = AgentFake()
        fake.add_closed_trade(1, minutes_ago=120, net=-5.0)   # aujourd'hui (10:07 UTC)
        fake.add_closed_trade(2, minutes_ago=50, net=-4.0)
        fake.add_closed_trade(3, minutes_ago=60 * 30, net=20.0)  # il y a >1 jour
        fake.account.balance, fake.account.equity = 1000.0, 1000.0
        view = self._ledger(fake).snapshot(NOW)
        self.assertEqual(view.entries_today, 2)
        self.assertEqual(view.losses_in_row_today, 2)
        self.assertAlmostEqual(view.day_pnl, -9.0)
        self.assertAlmostEqual(view.last_close_net, -4.0)
        self.assertEqual(view.last_close_time, NOW - timedelta(minutes=50))

    def test_unsynced_history_with_open_position_is_refused(self):
        fake = AgentFake()
        fake.add_position(10, with_deal=False)  # position sans deal d'entree = historique pas synchronise
        with self.assertRaisesRegex(RuntimeError, "non synchronise"):
            self._ledger(fake, ).snapshot(NOW)

    def test_none_with_success_code_means_empty(self):
        fake = AgentFake()
        fake.history_deals_get = lambda **kw: None
        fake.last_error = lambda: (1, "Success")
        fake.account.balance, fake.account.equity = 1000.0, 1000.0
        self.assertEqual(self._ledger(fake).snapshot(NOW).deals_seen, 0)
        fake.last_error = lambda: (-2, "Invalid params")
        with self.assertRaises(RuntimeError):
            self._ledger(fake).snapshot(NOW)

    def test_exit_deal_without_our_magic_still_counts_as_a_close(self):
        fake = AgentFake()
        fake.add_deal(position_id=1, entry=fake.DEAL_ENTRY_IN, minutes_ago=90, magic=MAGIC)
        fake.add_deal(position_id=1, entry=fake.DEAL_ENTRY_OUT, minutes_ago=40, profit=-6.0, magic=0)  # cloture manuelle
        fake.account.balance, fake.account.equity = 994.0, 994.0
        view = self._ledger(fake, loss_tolerance_pct=0.05).snapshot(NOW)
        self.assertEqual(view.last_close_time, NOW - timedelta(minutes=40))
        self.assertTrue(view.last_close_loss)
        self.assertEqual(view.losses_in_row_today, 1)

    def test_breakeven_exit_is_not_a_loss(self):
        fake = AgentFake()
        fake.add_deal(position_id=1, entry=fake.DEAL_ENTRY_IN, minutes_ago=90, magic=MAGIC)
        fake.add_deal(position_id=1, entry=fake.DEAL_ENTRY_OUT, minutes_ago=40, profit=-0.24, magic=MAGIC)  # spread
        fake.account.balance, fake.account.equity = 999.76, 999.76
        view = self._ledger(fake, loss_tolerance_pct=0.05).snapshot(NOW)
        self.assertFalse(view.last_close_loss)
        self.assertEqual(view.losses_in_row_today, 0)
        strict = self._ledger(fake, loss_tolerance_pct=0.0).snapshot(NOW)
        self.assertTrue(strict.last_close_loss)

    def test_withdrawal_is_not_a_drawdown_and_deposit_does_not_hide_one(self):
        fake = AgentFake()
        fake.add_balance(60 * 24 * 10, 1000.0)
        fake.add_balance(60 * 24 * 2, -300.0)   # retrait
        fake.account.balance, fake.account.equity = 700.0, 700.0
        view = self._ledger(fake).snapshot(NOW)
        self.assertAlmostEqual(view.drawdown_pct, 0.0)
        self.assertAlmostEqual(view.day_pnl, 0.0)

        fake2 = AgentFake()
        fake2.add_balance(60 * 24 * 10, 1000.0)
        fake2.add_closed_trade(1, minutes_ago=60 * 24 * 5, net=-100.0)
        fake2.add_balance(60 * 24 * 2, 500.0)   # depot apres la perte
        fake2.account.balance, fake2.account.equity = 1400.0, 1400.0
        # le depot ne masque pas la perte : -100 sur un pic equivalent de 1500
        self.assertAlmostEqual(self._ledger(fake2).snapshot(NOW).drawdown_pct, 100 / 1500 * 100, places=4)

    def test_foreign_and_duplicate_positions_are_separated(self):
        fake = AgentFake()
        fake.add_position(10, magic=MAGIC, minutes_ago=300)
        fake.add_position(11, magic=MAGIC, minutes_ago=100)
        fake.add_position(12, magic=0, minutes_ago=50)
        view = self._ledger(fake).snapshot(NOW)
        self.assertEqual([p.ticket for p in view.own_positions], [10, 11])  # la plus ancienne d'abord
        self.assertEqual([p.ticket for p in view.foreign_positions], [12])


# ======================================================================== marche
class MarketTests(unittest.TestCase):
    def _agent(self, **kw):
        return MarketAgent(AgentsConfig(**kw), timeframe_minutes=15, pip_size=0.0001, max_spread_pips=2.5)

    def test_fresh_candle_is_ok(self):
        view = self._agent().assess(make_candles(prices_down_up()), NOW, 1.2)
        self.assertTrue(view.verdict.allow_entry)
        self.assertTrue(view.data_fresh)

    def test_stale_candle_blocks_entries(self):
        late = NOW + timedelta(minutes=45)  # cron tres en retard
        view = self._agent().assess(make_candles(prices_down_up()), late, 1.2)
        self.assertFalse(view.verdict.allow_entry)
        self.assertFalse(view.data_fresh)
        self.assertIn("perimees", " ".join(view.verdict.reasons))

    def test_weekend_is_explained(self):
        sat = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)
        view = self._agent().assess(make_candles(prices_down_up(), sat - timedelta(hours=40)), sat, None)
        self.assertIn("week-end", " ".join(view.verdict.reasons))

    def test_future_timestamp_means_wrong_timezone(self):
        shifted = make_candles(prices_down_up(), LAST_OPEN + timedelta(hours=2))
        view = self._agent().assess(shifted, NOW, 1.2)
        self.assertFalse(view.verdict.allow_entry)
        self.assertIn("futur", " ".join(view.verdict.reasons))

    def test_wide_spread_and_session_filter(self):
        v = self._agent(trade_hours_utc=[12, 20]).assess(make_candles(prices_down_up()), NOW, 4.0).verdict
        text = " ".join(v.reasons)
        self.assertIn("spread", text)
        self.assertIn("session", text)

    def test_friday_rules(self):
        fri = datetime(2026, 11, 20, 20, 30, tzinfo=timezone.utc)
        candles = make_candles(prices_down_up(), fri - timedelta(minutes=23))
        agent = self._agent(friday_no_entry_hour_utc=19.0, friday_flatten_hour_utc=20.25)
        verdict = agent.assess(candles, fri, 1.0).verdict
        self.assertTrue(verdict.flatten)
        self.assertFalse(verdict.allow_entry)


# ========================================================================= signal
class SignalTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()
        self.client = client_for(AgentFake())
        self.n = cross_prefix_length(self.cfg, self.client.instrument)

    def _view(self, extra_bars, held=None, **agents):
        cfg = make_cfg(**agents)
        agent = SignalAgent(factory(cfg), cfg.agents, self.client.instrument)
        candles = make_candles(prices_down_up()[: self.n + extra_bars])
        return agent.evaluate(candles, held)

    def test_fresh_signal_allows_entry(self):
        view = self._view(0)
        self.assertEqual((view.target, view.bars_since_change), (1, 0))
        self.assertTrue(view.fresh)
        self.assertIsNotNone(view.entry)
        self.assertIsNotNone(view.stop_loss)

    def test_one_missed_run_is_tolerated(self):
        self.assertIsNotNone(self._view(1).entry)  # croisement il y a 1 bougie, fenetre = 2

    def test_old_signal_is_not_chased(self):
        view = self._view(5)
        self.assertEqual(view.target, 1)
        self.assertFalse(view.fresh)
        self.assertIsNone(view.entry)
        self.assertIn("ancien", view.note)

    def test_trend_mode_restores_state_based_entries(self):
        self.assertIsNotNone(self._view(5, entry_mode="trend").entry)

    def test_exit_follows_state_even_when_signal_is_old(self):
        view = self._view(5, held=Direction.SHORT)
        self.assertTrue(view.exit_needed)
        self.assertFalse(self._view(5, held=Direction.LONG).exit_needed)


# ========================================================================= risque
class RiskTests(unittest.TestCase):
    def _verdict(self, fake, *, closing=False, **agents):
        cfg = make_cfg(**agents)
        client = client_for(fake)
        ledger = BrokerLedger(client, magic=MAGIC, symbol=client.symbol, sync_delay=0.0).snapshot(NOW)
        return RiskAgent(cfg.agents, cfg.risk).evaluate(ledger, closing_open=closing)

    def test_clean_account_is_allowed(self):
        self.assertTrue(self._verdict(AgentFake()).allow_entry)

    def test_drawdown_forces_flatten_and_blocks(self):
        fake = AgentFake()
        fake.add_balance(60 * 24 * 5, 1000.0)
        fake.add_closed_trade(1, minutes_ago=60 * 24 * 2, net=-150.0)
        fake.account.balance, fake.account.equity = 850.0, 850.0  # -15 % depuis 1000
        v = self._verdict(fake)
        self.assertTrue(v.flatten)
        self.assertFalse(v.allow_entry)
        self.assertIn("DRAWDOWN", v.flatten_reasons[0])

    def test_daily_loss_limit(self):
        fake = AgentFake()
        fake.add_closed_trade(1, minutes_ago=300, net=-25.0)
        fake.account.balance, fake.account.equity = 975.0, 975.0
        v = self._verdict(fake, cooldown_minutes=0, cooldown_after_loss_minutes=0)
        self.assertFalse(v.allow_entry)
        self.assertIn("perte du jour", " ".join(v.reasons))

    def test_max_trades_per_day(self):
        fake = AgentFake()
        for i in range(3):
            fake.add_closed_trade(i + 1, minutes_ago=400 - 100 * i, net=1.0)
        v = self._verdict(fake, cooldown_minutes=0, cooldown_after_loss_minutes=0)
        self.assertIn("entree(s) aujourd'hui", " ".join(v.reasons))

    def test_cooldown_after_loss_is_longer(self):
        fake = AgentFake()
        fake.add_closed_trade(1, minutes_ago=60, net=-3.0)
        v = self._verdict(fake)  # 60 min < 120 min de repos apres perte
        self.assertFalse(v.allow_entry)
        fake2 = AgentFake()
        fake2.add_closed_trade(1, minutes_ago=60, net=+3.0)
        self.assertTrue(self._verdict(fake2).allow_entry)  # 60 min > 45 min apres un gain

    def test_losing_streak_pauses_the_day(self):
        fake = AgentFake()
        for i, mins in enumerate((400, 300, 200)):
            fake.add_closed_trade(i + 1, minutes_ago=mins, net=-1.0)
        v = self._verdict(fake, cooldown_minutes=0, cooldown_after_loss_minutes=0, max_trades_per_day=0)
        self.assertIn("pertes consecutives", " ".join(v.reasons))

    def test_open_position_blocks_a_second_one_unless_closing(self):
        fake = AgentFake()
        fake.add_position(5)
        self.assertFalse(self._verdict(fake).allow_entry)
        self.assertTrue(self._verdict(fake, closing=True).allow_entry)

    def test_foreign_position_blocks(self):
        fake = AgentFake()
        fake.add_position(6, magic=0)
        self.assertIn("etrangere", " ".join(self._verdict(fake).reasons))

    def test_max_hold_flatten(self):
        fake = AgentFake()
        fake.add_position(7, minutes_ago=60 * 80)
        v = self._verdict(fake)
        self.assertTrue(v.flatten)
        self.assertIn("80 h", v.flatten_reasons[0])


# ===================================================================== superviseur
class SupervisorTests(unittest.TestCase):
    def test_fresh_signal_opens_exactly_one_protected_position(self):
        cfg, fake, client, candles = fresh_long_setup()
        report = run(cfg, fake, client, candles)
        self.assertTrue(report.ok)
        self.assertEqual(len(fake.opens()), 1)
        request = fake.opens()[0]
        self.assertEqual(request["type"], fake.ORDER_TYPE_BUY)
        self.assertGreater(request["sl"], 0)
        self.assertGreater(request["tp"], 0)
        self.assertLess(request["sl"], request["price"] - 0.0003)
        self.assertEqual(request["magic"], MAGIC)
        self.assertTrue(request["comment"].startswith("bt2611"))
        self.assertEqual(len(fake.positions), 1)

    def test_running_twice_never_opens_twice(self):
        cfg, fake, client, candles = fresh_long_setup()
        run(cfg, fake, client, candles)
        run(cfg, fake, client_for(fake), candles)
        run(cfg, fake, client_for(fake), candles)
        self.assertEqual(len(fake.opens()), 1)
        self.assertEqual(len(fake.positions), 1)

    def test_same_candle_is_not_replayed_after_the_position_closed(self):
        cfg = make_cfg(cooldown_minutes=0, cooldown_after_loss_minutes=0, max_trades_per_day=0)
        cfg2, fake, client, candles = fresh_long_setup(cfg)
        run(cfg2, fake, client, candles)
        fake.positions.clear()  # SL/TP touche entre deux passages
        report = run(cfg2, fake, client_for(fake), candles)
        self.assertEqual(len(fake.opens()), 1)
        self.assertIn("deja execute", " ".join(a.detail for a in report.actions))

    def test_dry_run_sends_nothing(self):
        cfg, fake, client, candles = fresh_long_setup()
        report = run(cfg, fake, client, candles, dry_run=True)
        self.assertEqual(fake.requests, [])
        self.assertTrue(any(a.kind == "open" and a.dry_run for a in report.actions))

    def test_late_cron_with_stale_data_does_not_enter(self):
        cfg, fake, client, candles = fresh_long_setup()
        report = run(cfg, fake, client, candles, now=NOW + timedelta(minutes=40))
        self.assertEqual(fake.opens(), [])
        self.assertFalse(report.market.data_fresh)

    def test_price_that_ran_away_cancels_the_entry(self):
        cfg, fake, client, candles = fresh_long_setup()
        fake.set_price(candles[-1].close + 0.0040)  # +40 pips depuis la bougie
        report = run(cfg, fake, client, candles)
        self.assertEqual(fake.opens(), [])
        self.assertIn("prix parti", " ".join(a.detail for a in report.actions))

    def test_old_signal_in_a_trend_is_not_chased(self):
        cfg = make_cfg()
        fake = AgentFake()
        client = client_for(fake)
        n = cross_prefix_length(cfg, client.instrument)
        candles = make_candles(prices_down_up()[: n + 6])
        fake.set_price(candles[-1].close)
        run(cfg, fake, client, candles)
        self.assertEqual(fake.opens(), [])

    def test_open_position_blocks_new_entry_and_is_kept(self):
        cfg, fake, client, candles = fresh_long_setup()
        fake.add_position(3, type_=0, price=candles[-1].close, minutes_ago=20)
        run(cfg, fake, client, candles)
        self.assertEqual(fake.opens(), [])
        self.assertEqual(fake.closes(), [])
        self.assertEqual(len(fake.positions), 1)

    def test_duplicate_own_positions_are_reduced_to_one(self):
        cfg, fake, client, candles = fresh_long_setup()
        fake.add_position(3, price=candles[-1].close, minutes_ago=200)
        fake.add_position(4, price=candles[-1].close, minutes_ago=100)
        fake.add_position(5, price=candles[-1].close, minutes_ago=50)
        run(cfg, fake, client, candles)
        self.assertEqual([p.ticket for p in fake.positions], [3])
        self.assertEqual({c["position"] for c in fake.closes()}, {4, 5})

    def test_foreign_position_does_not_crash_and_blocks_entry(self):
        cfg, fake, client, candles = fresh_long_setup()
        fake.add_position(9, magic=0, price=candles[-1].close)
        report = run(cfg, fake, client, candles)
        self.assertEqual(fake.opens(), [])
        self.assertEqual(len(fake.positions), 1)
        self.assertTrue(report.ok)

    def test_position_without_stop_gets_one(self):
        cfg, fake, client, candles = fresh_long_setup()
        fake.add_position(3, price=candles[-1].close, sl=0.0, tp=0.0)
        run(cfg, fake, client, candles)
        sltp = fake.modifies()
        self.assertEqual(len(sltp), 1)
        self.assertLess(sltp[0]["sl"], candles[-1].close)
        self.assertGreater(sltp[0]["sl"], 0)

    def test_breakeven_after_one_r(self):
        cfg, fake, client, candles = fresh_long_setup()
        entry = 1.1000
        fake.add_position(3, price=entry, sl=entry - 0.0020, tp=entry + 0.0040)
        fake.set_price(entry + 0.0025)  # > 1R
        run(cfg, fake, client_for(fake), candles)
        moved = fake.modifies()
        self.assertEqual(len(moved), 1)
        self.assertAlmostEqual(moved[0]["sl"], entry, places=5)
        # idempotent : un 2e passage ne touche plus rien
        run(cfg, fake, client_for(fake), candles)
        self.assertEqual(len(fake.modifies()), 1)

    def test_no_breakeven_before_one_r(self):
        cfg, fake, client, candles = fresh_long_setup()
        fake.add_position(3, price=1.1000, sl=1.0980, tp=1.1040)
        fake.set_price(1.1010)
        run(cfg, fake, client, candles)
        self.assertEqual(fake.modifies(), [])

    def test_drawdown_closes_position_and_stays_flat(self):
        cfg, fake, client, candles = fresh_long_setup()
        fake.add_balance(60 * 24 * 5, 1000.0)
        fake.add_closed_trade(1, minutes_ago=60 * 24 * 2, net=-150.0)
        fake.account.balance, fake.account.equity = 850.0, 850.0
        fake.add_position(3, price=candles[-1].close, minutes_ago=20)
        report = run(cfg, fake, client, candles)
        self.assertEqual(len(fake.closes()), 1)
        self.assertEqual(fake.opens(), [])
        self.assertTrue(report.halted)
        # passage suivant : toujours a plat, toujours bloque
        run(cfg, fake, client_for(fake), candles)
        self.assertEqual(fake.opens(), [])

    def test_strategy_exit_closes_when_signal_turns(self):
        cfg, fake, client, candles = fresh_long_setup()
        fake.add_position(3, type_=1, price=candles[-1].close, minutes_ago=20)  # short tenu, signal long
        run(cfg, fake, client, candles)
        self.assertEqual(len(fake.closes()), 1)
        self.assertEqual(len(fake.opens()), 1)  # inversion : entree long dans la foulee
        self.assertEqual(fake.opens()[0]["type"], fake.ORDER_TYPE_BUY)

    def test_friday_evening_flattens_before_the_weekend(self):
        fri = datetime(2026, 11, 20, 20, 30, tzinfo=timezone.utc)
        cfg = make_cfg(friday_flatten_hour_utc=20.25)
        fake = AgentFake(now=fri)
        client = client_for(fake)
        candles = make_candles(prices_down_up(), fri - timedelta(minutes=30))
        fake.set_price(candles[-1].close)
        fake.add_position(3, price=candles[-1].close, minutes_ago=300)
        run(cfg, fake, client, candles, now=fri)
        self.assertEqual(len(fake.closes()), 1)
        self.assertEqual(fake.opens(), [])

    def test_safety_exit_works_even_with_stale_data(self):
        fri = datetime(2026, 11, 20, 20, 30, tzinfo=timezone.utc)
        cfg = make_cfg(friday_flatten_hour_utc=20.25)
        fake = AgentFake(now=fri)
        client = client_for(fake)
        candles = make_candles(prices_down_up(), fri - timedelta(hours=5))  # donnees tres vieilles
        fake.set_price(1.1000)
        fake.add_position(3, price=1.1000, minutes_ago=300)
        run(cfg, fake, client, candles, now=fri)
        self.assertEqual(len(fake.closes()), 1)

    def test_reversal_is_still_subject_to_the_daily_loss_limit(self):
        cfg = make_cfg(cooldown_minutes=0, cooldown_after_loss_minutes=0,
                       max_trades_per_day=0, max_consecutive_losses=0)
        cfg, fake, client, candles = fresh_long_setup(cfg)
        fake.add_closed_trade(1, minutes_ago=300, net=-19.0)  # jour a -1,9 % (limite 2 %)
        fake.account.balance, fake.account.equity = 981.0, 981.0
        # short tenu depuis plus bas : sa cloture sur signal long realise ~ -2,2 USD
        fake.add_position(3, type_=1, price=candles[-1].close - 0.0011, minutes_ago=60)
        report = run(cfg, fake, client, candles)
        self.assertEqual(len(fake.closes()), 1)   # la sortie sur signal a bien lieu
        self.assertEqual(fake.opens(), [])        # mais pas d'inversion : limite du jour franchie
        self.assertTrue(report.ok)

    def test_one_crossing_is_taken_only_once_even_two_runs_later(self):
        cfg = make_cfg(cooldown_minutes=0, cooldown_after_loss_minutes=0,
                       max_trades_per_day=0, max_consecutive_losses=0, max_daily_loss_pct=0)
        fake = AgentFake()
        client = client_for(fake)
        n = cross_prefix_length(cfg, client.instrument)
        candles = make_candles(prices_down_up()[: n + 1])  # croisement il y a 1 bougie : encore frais
        crossing = candles[n - 1].time
        stamp = f"bt{crossing:%y%m%d%H%M}"
        fake.add_deal(position_id=50, entry=fake.DEAL_ENTRY_IN, minutes_ago=20,
                      comment=f"{stamp} L sma", magic=MAGIC)
        fake.add_deal(position_id=50, entry=fake.DEAL_ENTRY_OUT, minutes_ago=10, profit=-5.0, magic=MAGIC)
        fake.set_price(candles[-1].close)
        report = run(cfg, fake, client, candles)
        self.assertEqual(fake.opens(), [])
        self.assertIn("deja execute", " ".join(a.detail for a in report.actions))

    def test_unplaceable_stop_closes_the_position(self):
        cfg, fake, client, candles = fresh_long_setup()
        fake.add_position(3, price=candles[-1].close, sl=0.0, tp=0.0)
        fake.reject_sltp = True
        report = run(cfg, fake, client, candles)
        self.assertEqual(len(fake.closes()), 1)       # jamais sans stop entre deux passages
        self.assertFalse(report.ok)                   # et le job passe en erreur : on est prevenu
        self.assertEqual(fake.positions, [])

    def test_report_is_readable_markdown(self):
        cfg, fake, client, candles = fresh_long_setup()
        text = run(cfg, fake, client, candles).markdown()
        self.assertIn("| Marche |", text)
        self.assertIn("| Risque |", text)
        self.assertIn("open: ok", text)


# ================================================= regression : MT5Broker.close
class CloseRegressionTests(unittest.TestCase):
    def test_close_survives_delayed_deal_history(self):
        """Avant correctif, `time.sleep` plantait (le parametre `time` masquait le module)."""
        fake = AgentFake()
        client = client_for(fake)
        fake.add_position(1, price=1.1000)
        broker = MT5Broker(client, Config().account, magic=MAGIC, deviation=20)
        fake.delay_history = 2  # l'historique n'est pas pret aux 2 premiers essais
        trade = broker.close(1, 1.1000, NOW, "test", 1.0)
        self.assertIsNotNone(trade)
        self.assertEqual(fake.positions, [])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
