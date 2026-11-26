"""Agent Execution : envoie les ordres, de facon idempotente et protegee.

Regles :
  * un ordre d'entree porte l'horodatage de la bougie qui l'a declenche ; si cet
    horodatage figure deja dans l'historique du compte, on n'envoie rien ;
  * toute position doit avoir un stop-loss serveur ; sinon on le pose, ou on
    cloture si le prix l'a deja depasse ;
  * apres +1R de gain, le stop passe a l'entree (break-even) : un passage rate
    ne peut plus transformer un gagnant en perdant ;
  * en ``dry_run`` rien n'est envoye, les intentions sont seulement journalisees.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from ..config import Config
from ..fx import quote_to_account_rate
from ..models import Direction, Position
from ..mt5_broker import MT5Broker, _positive
from ..mt5_client import MT5Client, constant
from ..risk import RiskManager
from .ledger import LedgerView
from .market import MarketView
from .signal_agent import SignalView

logger = logging.getLogger(__name__)


@dataclass
class Action:
    kind: str          # open | close | protect | breakeven | trail | reconcile | skip
    ok: bool
    detail: str
    dry_run: bool = False

    def line(self) -> str:
        tag = "DRY-RUN " if self.dry_run else ""
        status = "ok" if self.ok else "ECHEC"
        return f"{tag}{self.kind}: {status} - {self.detail}"


class AgentBroker(MT5Broker):
    """MT5Broker tolerant : adopte la position la plus ancienne sans lever d'erreur.

    Le superviseur gere lui-meme les doublons (fermeture) et refuse d'ouvrir
    quand des positions etrangeres existent ; le broker ne doit donc pas
    faire echouer tout le passage a leur vue.
    """

    def _adopt_existing_position(self) -> None:
        positions = self.mt5.positions_get(symbol=self.symbol) or []
        own = sorted(
            (p for p in positions if int(getattr(p, "magic", 0)) == self.magic),
            key=lambda p: int(getattr(p, "time", 0)),
        )
        foreign = [p for p in positions if int(getattr(p, "magic", 0)) != self.magic]
        if foreign:
            logger.warning(
                "%d position(s) etrangere(s) sur %s (autre magic) : ignorees, aucune entree.",
                len(foreign),
                self.symbol,
            )
        if not own:
            return
        if len(own) > 1:
            logger.warning(
                "%d positions portent le magic %s : la plus ancienne est adoptee.",
                len(own),
                self.magic,
            )
        raw = own[0]
        direction = Direction.LONG if int(raw.type) == 0 else Direction.SHORT
        position = Position(
            id=int(raw.ticket),
            symbol=self.symbol,
            direction=direction,
            lots=float(raw.volume),
            entry_price=float(raw.price_open),
            entry_time=self.client.to_utc(raw.time),
            stop_loss=_positive(raw.sl) or None,
            take_profit=_positive(raw.tp) or None,
            entry_reason="adopted",
            quote_rate=1.0,
        )
        self.positions[position.id] = position
        self._ticket = position.id
        self._entry_reason = "adopted"
        logger.info(
            "Position adoptee : ticket %s %s %.2f lots @ %.5f (SL %s / TP %s)",
            position.id,
            direction.label,
            position.lots,
            position.entry_price,
            position.stop_loss,
            position.take_profit,
        )

    def close_raw(self, raw, reason: str) -> bool:
        """Ferme une position brute MT5 (doublon) sans l'avoir adoptee."""
        tick = self.client.tick()
        is_long = int(raw.type) == 0
        request = {
            "action": constant(self.mt5, "TRADE_ACTION_DEAL"),
            "symbol": self.symbol,
            "position": int(raw.ticket),
            "volume": float(raw.volume),
            "type": constant(self.mt5, "ORDER_TYPE_SELL") if is_long else constant(self.mt5, "ORDER_TYPE_BUY"),
            "price": float(tick.bid if is_long else tick.ask),
            "deviation": self.deviation,
            "magic": self.magic,
            "comment": reason[:31],
            "type_time": constant(self.mt5, "ORDER_TIME_GTC"),
            "type_filling": self._filling[0],
        }
        return self._send(request) is not None


class ExecutionAgent:
    def __init__(
        self,
        cfg: Config,
        client: MT5Client,
        broker: AgentBroker,
        risk_manager: RiskManager,
        *,
        dry_run: bool,
    ) -> None:
        self.cfg = cfg
        self.client = client
        self.broker = broker
        self.risk_manager = risk_manager
        self.instrument = broker.instrument
        self.dry_run = dry_run
        self.actions: list[Action] = []

    # ------------------------------------------------------------- helpers
    def _log(self, kind: str, ok: bool, detail: str) -> Action:
        action = Action(kind, ok, detail, self.dry_run)
        self.actions.append(action)
        (logger.info if ok else logger.error)("%s", action.line())
        return action

    def _quote_rate(self, price: float) -> float:
        return quote_to_account_rate(
            self.instrument, self.broker.currency, price, self.cfg.account.conversion
        )

    def _price_against(self, direction: Direction) -> float:
        """Prix auquel on sortirait maintenant (bid pour un long, ask pour un short)."""
        tick = self.client.tick()
        return float(tick.bid if direction is Direction.LONG else tick.ask)

    # --------------------------------------------------------- doublons
    def reconcile_extras(self, ledger: LedgerView) -> None:
        extras = ledger.own_positions[1:]
        if not extras:
            return
        if not self.cfg.agents.close_foreign_extra:
            self._log("reconcile", False, f"{len(extras)} position(s) en double laissee(s)")
            return
        for raw in extras:
            ticket = int(raw.ticket)
            if self.dry_run:
                self._log("reconcile", True, f"fermerait le doublon {ticket}")
                continue
            ok = self.broker.close_raw(raw, "btrade dup")
            self._log("reconcile", ok, f"doublon {ticket} {'ferme' if ok else 'NON ferme'}")

    # ------------------------------------------------------ protection
    def protect(self) -> None:
        """Garantit un stop-loss serveur sur la position tenue."""
        pos = self.broker.position
        if pos is None or not self.cfg.agents.ensure_stop_loss or pos.stop_loss:
            return
        risk = self.cfg.risk
        sign = pos.direction.sign
        distance = risk.default_stop_pips * self.instrument.pip_size
        sl = self.instrument.round_price(pos.entry_price - sign * distance)
        tp = pos.take_profit
        if tp is None and risk.risk_reward > 0:
            tp = self.instrument.round_price(pos.entry_price + sign * distance * risk.risk_reward)

        price = self._price_against(pos.direction)
        if (price - sl) * sign <= 0:
            self._log("protect", True, f"ticket {pos.id} sans SL et deja au-dela de {sl} : cloture")
            self.close_position("no_sl_breached")
            return
        if self.dry_run:
            self._log("protect", True, f"poserait SL {sl} / TP {tp} sur le ticket {pos.id}")
            return
        for attempt in (1, 2):
            self.broker.modify(pos.id, sl, tp)
            placed = bool(self.broker.position and self.broker.position.stop_loss)
            if placed:
                break
        self._log("protect", placed, f"SL {sl} / TP {tp} sur le ticket {pos.id}")
        if not placed:
            # Jamais de position sans stop entre deux passages : on cloture.
            self.close_position("no_sl_unplaceable")

    def manage(self) -> None:
        """Break-even puis trailing eventuel."""
        pos = self.broker.position
        if pos is None or pos.stop_loss is None:
            return
        sign = pos.direction.sign
        price = self._price_against(pos.direction)
        pip = self.instrument.pip_size
        gained = (price - pos.entry_price) * sign

        a = self.cfg.agents
        at_loss_side = (pos.stop_loss - pos.entry_price) * sign < 0
        if a.breakeven_at_r and at_loss_side:
            risk_distance = abs(pos.entry_price - pos.stop_loss)
            if risk_distance > 0 and gained >= a.breakeven_at_r * risk_distance:
                new_sl = self.instrument.round_price(pos.entry_price)
                if (price - new_sl) * sign > pip:
                    self._set_stop(pos, new_sl, "breakeven")
                    return

        trail = self.cfg.risk.trailing_stop_pips
        start = self.cfg.risk.trailing_start_pips
        if trail > 0 and gained >= start * pip:
            new_sl = self.instrument.round_price(price - sign * trail * pip)
            better = (new_sl - pos.stop_loss) * sign > 1e-12
            if better and (price - new_sl) * sign > pip:
                self._set_stop(pos, new_sl, "trail")

    def _set_stop(self, pos: Position, new_sl: float, kind: str) -> None:
        if self.dry_run:
            self._log(kind, True, f"deplacerait le SL du ticket {pos.id} : {pos.stop_loss} -> {new_sl}")
            return
        old = pos.stop_loss
        self.broker.modify(pos.id, new_sl, pos.take_profit)
        ok = pos.stop_loss is not None and abs(pos.stop_loss - new_sl) < 1e-9
        self._log(kind, ok, f"SL du ticket {pos.id} : {old} -> {new_sl}")

    # ------------------------------------------------------------ sortie
    def close_position(self, reason: str, now: datetime | None = None) -> bool:
        pos = self.broker.position
        if pos is None:
            return True
        if self.dry_run:
            self._log("close", True, f"fermerait le ticket {pos.id} ({reason})")
            return True
        price = self._price_against(pos.direction)
        trade = self.broker.close(
            pos.id, price, now or datetime.now().astimezone(), reason, self._quote_rate(price)
        )
        if trade is None:
            self._log("close", False, f"ticket {pos.id} NON ferme ({reason})")
            return False
        self._log("close", True, f"ticket {pos.id} ferme ({reason}) : {trade.net_pnl:+.2f} {self.broker.currency}")
        return True

    # ----------------------------------------------------------- entree
    def open_position(
        self,
        signal: SignalView,
        market: MarketView,
        ledger: LedgerView,
        now: datetime,
    ) -> bool | None:
        """Ouvre la position voulue. Retourne None si l'entree est ecartee."""
        direction = signal.direction
        candle = market.last_candle
        if direction is None or signal.entry is None or candle is None:
            return None

        # L'empreinte porte sur la bougie du CROISEMENT (pas la derniere bougie) :
        # un meme croisement reste « frais » 2 passages et ne doit etre pris qu'une fois,
        # meme si la position a ete stoppee entre-temps.
        crossing = signal.change_time or candle.time
        stamp = f"bt{crossing:%y%m%d%H%M}"
        if any(c.startswith(stamp) for c in ledger.entry_comments):
            self._log("skip", True, f"croisement de {crossing:%H:%M} deja execute ({stamp})")
            return None

        tick = self.client.tick()
        pip = self.instrument.pip_size

        # Derive : le cron peut arriver en retard, le prix a pu fuir. On la juge
        # AVANT le dimensionnement, par rapport au stop prevu par la strategie.
        frac = self.cfg.agents.max_entry_drift_stop_fraction
        planned_sl = signal.entry.stop_loss
        planned = (
            abs(candle.close - planned_sl)
            if planned_sl is not None
            else self.cfg.risk.default_stop_pips * pip
        )
        adverse = (float(tick.bid) - candle.close) * direction.sign
        if frac > 0 and planned > 0 and adverse > frac * planned:
            self._log(
                "skip",
                True,
                f"prix parti de {adverse / pip:.1f} pips depuis la bougie "
                f"(> {frac:g} x stop prevu {planned / pip:.1f} pips) : entree annulee",
            )
            return None

        fill = self.broker.estimate_fill(candle.close, direction)
        rate = self._quote_rate(fill)
        decision = self.risk_manager.build(
            direction, fill, self.broker.equity, rate, self.broker.free_margin, signal.entry
        )
        if not decision.approved:
            self._log("skip", True, f"taille refusee : {decision.reason}")
            return None

        reason = f"{stamp} {'L' if direction is Direction.LONG else 'S'} {signal.reason}"[:31]
        detail = (
            f"{direction.label} {decision.lots:.2f} lot @ {fill:.5f} | SL {decision.stop_loss} | "
            f"TP {decision.take_profit} | risque {decision.risk_amount:.2f} {self.broker.currency}"
        )
        if self.dry_run:
            self._log("open", True, f"ouvrirait {detail}")
            return True

        position = self.broker.open(
            direction,
            decision.lots,
            candle.close,
            now,
            decision.stop_loss,
            decision.take_profit,
            reason,
            rate,
        )
        if position is None:
            self._log("open", False, f"ordre refuse : {detail}")
            return False
        self._log("open", True, f"ticket {position.id} : {detail}")
        return True
