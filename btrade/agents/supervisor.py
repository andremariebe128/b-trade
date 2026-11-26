"""Superviseur : orchestre les sous-agents pour UN passage du cron.

Ordre d'un passage :

    1. donnees     bougies closes + spread
    2. grand-livre etat relu chez le broker (positions, pertes du jour, drawdown)
    3. Marche      donnees fraiches ? session ? spread ? week-end ?
    4. Signal      signal frais ? la position tenue est-elle encore alignee ?
    5. Risque      limites du jour, repos, drawdown, doublons
    6. Execution   doublons -> sorties -> protection / break-even -> entree
    7. compte rendu (journal + resume GitHub)

Les sorties et les protections passent toujours avant les entrees, et une
sortie « de securite » (drawdown, vendredi soir, duree max) ne depend jamais de
la fraicheur des donnees.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from ..config import Config
from ..feeds import MT5Feed
from ..models import Candle, Direction
from ..mt5_client import MT5Client
from ..risk import RiskManager
from ..strategies import create_strategy
from ..timeframes import timeframe_minutes
from .execution import Action, AgentBroker, ExecutionAgent
from .ledger import BrokerLedger, LedgerView
from .market import MarketAgent, MarketView
from .risk_agent import RiskAgent
from .signal_agent import SignalAgent, SignalView
from .verdict import Verdict

logger = logging.getLogger(__name__)


@dataclass
class RunReport:
    started: datetime
    symbol: str
    dry_run: bool
    balance: float = 0.0
    equity: float = 0.0
    ledger: LedgerView | None = None
    market: MarketView | None = None
    signal: SignalView | None = None
    verdicts: list[Verdict] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)
    position: str = "a plat"
    halted: bool = False

    @property
    def ok(self) -> bool:
        return all(a.ok for a in self.actions)

    @property
    def traded(self) -> bool:
        return any(a.kind in {"open", "close"} and a.ok for a in self.actions)

    def markdown(self) -> str:
        mode = "DRY-RUN" if self.dry_run else "DEMO"
        lines = [
            f"### B_Trade {self.symbol} - {self.started:%Y-%m-%d %H:%M} UTC ({mode})",
            "",
            f"- Solde **{self.balance:.2f}** | equity **{self.equity:.2f}** | position : {self.position}",
        ]
        if self.ledger is not None:
            lg = self.ledger
            lines.append(
                f"- Jour : {lg.day_pnl:+.2f} ({lg.day_pnl_pct:+.2f}%) | entrees {lg.entries_today} "
                f"| pertes de suite {lg.losses_in_row_today} | drawdown {lg.drawdown_pct:.2f}%"
            )
        if self.signal is not None:
            sg = self.signal
            lines.append(f"- Signal : cible {sg.target:+d} - {sg.note}")
        lines += ["", "| Agent | Avis |", "|---|---|"]
        lines += [f"| {v.agent} | {v.line().split(': ', 1)[1]} |" for v in self.verdicts]
        if self.actions:
            lines += ["", "**Actions**", ""]
            lines += [f"- {a.line()}" for a in self.actions]
        else:
            lines += ["", "_Aucune action ce passage._"]
        return "\n".join(lines) + "\n"


class Supervisor:
    def __init__(
        self,
        cfg: Config,
        client: MT5Client,
        *,
        dry_run: bool,
        now: Callable[[], datetime] | None = None,
        candles: list[Candle] | None = None,
        sync_delay: float = 3.0,
    ) -> None:
        self.sync_delay = sync_delay
        self.cfg = cfg
        self.client = client
        self.dry_run = dry_run
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._candles = candles

    # ------------------------------------------------------------ donnees
    def _load_candles(self) -> list[Candle]:
        if self._candles is not None:
            return self._candles
        cfg = self.cfg
        feed = MT5Feed(
            cfg.data.symbol,
            cfg.data.timeframe,
            cfg.backtest.warmup_bars + 1,
            cfg.mt5.poll_seconds,
            client=self.client,
            owns_client=False,
        )
        return feed.history()

    def _spread_pips(self) -> float | None:
        try:
            return self.client.spread_pips()
        except Exception as exc:  # marche ferme : pas de tick
            logger.info("Spread indisponible (%s)", exc)
            return None

    # -------------------------------------------------------------- passage
    def run(self) -> RunReport:
        cfg, client = self.cfg, self.client
        now = self._now()
        instrument = client.instrument
        report = RunReport(started=now, symbol=client.symbol, dry_run=self.dry_run)

        candles = self._load_candles()
        ledger_agent = BrokerLedger(
            client,
            magic=cfg.mt5.magic,
            symbol=client.symbol,
            lookback_days=cfg.agents.ledger_lookback_days,
            track_since=cfg.agents.track_since,
            loss_tolerance_pct=cfg.agents.loss_tolerance_pct,
            sync_delay=self.sync_delay,
        )
        ledger = ledger_agent.snapshot(now)
        report.ledger, report.balance, report.equity = ledger, ledger.balance, ledger.equity

        market_agent = MarketAgent(
            cfg.agents,
            timeframe_minutes=timeframe_minutes(cfg.data.timeframe),
            pip_size=instrument.pip_size,
            max_spread_pips=cfg.risk.max_spread_pips,
        )
        market = market_agent.assess(candles, now, self._spread_pips())
        report.market = market

        broker = AgentBroker(
            client,
            cfg.account,
            magic=cfg.mt5.magic,
            deviation=cfg.mt5.deviation,
            dry_run=False,  # l'agent d'execution gere lui-meme le dry-run
        )
        held = broker.direction
        report.position = _position_text(broker)

        signal_agent = SignalAgent(
            lambda: create_strategy(cfg.strategy.name, cfg.strategy.params),
            cfg.agents,
            instrument,
        )
        signal = signal_agent.evaluate(candles, held)
        report.signal = signal

        # --- decision de sortie (avant de juger les entrees)
        risk_agent = RiskAgent(cfg.agents, cfg.risk)
        close_reason: str | None = None
        if held is not None:
            safety = Verdict("Securite")
            safety.merge(market.verdict)
            safety.merge(risk_agent.evaluate(ledger))
            if safety.flatten:
                close_reason = f"securite: {safety.flatten_reasons[0]}"[:60]
            elif signal.exit_needed and market.data_fresh:
                close_reason = "signal: strategie " + ("a plat" if signal.target == 0 else "inversee")
        closing = close_reason is not None

        risk = risk_agent.evaluate(ledger, closing_open=closing)
        report.halted = any("DRAWDOWN" in r for r in risk.flatten_reasons)

        total = Verdict("Decision")
        total.merge(market.verdict)
        total.merge(risk)
        report.verdicts = [market.verdict, Verdict("Signal", notes=[signal.note]), risk]

        # --- execution : doublons -> sorties -> protection -> entree
        sizing = RiskManager(cfg.risk, instrument, broker.leverage)
        execution = ExecutionAgent(cfg, client, broker, sizing, dry_run=self.dry_run)
        execution.reconcile_extras(ledger)

        reversal = False
        if closing:
            closed_ok = execution.close_position(close_reason, now)
            # Inversion de strategie : la perte vient d'etre realisee, elle doit etre
            # visible des limites du jour avant d'ouvrir dans l'autre sens. On relit
            # donc le livre et on re-juge le risque (sans repos : la sortie etait voulue).
            if closed_ok and not self.dry_run and close_reason.startswith("signal"):
                reversal = True
                ledger = ledger_agent.snapshot(self._now())
                report.ledger = ledger
                risk = risk_agent.evaluate(ledger, skip_cooldown=True)
                total = Verdict("Decision")
                total.merge(market.verdict)
                total.merge(risk)
                report.verdicts = [market.verdict, Verdict("Signal", notes=[signal.note]), risk]
        elif broker.position is not None:
            execution.protect()
            if broker.position is not None:
                execution.manage()

        # Jamais d'entree tant qu'une position reste ouverte (sauf inversion reussie).
        still_open = broker.position is not None and not (self.dry_run and closing)
        if signal.entry is not None and not still_open:
            if total.allow_entry:
                opened = execution.open_position(signal, market, ledger, now)
                if opened and not self.dry_run:
                    execution.protect()  # verifie que le SL est bien pose chez le broker
            else:
                logger.info("Entree bloquee : %s", "; ".join(total.reasons))

        report.actions = execution.actions
        if not self.dry_run:
            report.position = _position_text(broker)
        logger.info("%s", report.markdown())
        return report


def _position_text(broker) -> str:
    pos = broker.position
    if pos is None:
        return "a plat"
    return f"{pos.direction.label} {pos.lots:.2f} lot @ {pos.entry_price:.5f} (ticket {pos.id})"
