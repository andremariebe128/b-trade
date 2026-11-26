"""Broker MetaTrader 5 : execution reelle sur compte de demonstration.

Le broker reprend l'interface de :class:`PaperBroker` mais delegue les ordres
au terminal. Les stops et take profits sont places cote serveur : le bot peut
donc s'arreter sans laisser une position sans protection.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime

from .broker import PaperBroker
from .config import AccountConfig
from .models import Direction, Position, Trade
from .mt5_client import MT5Client, constant

logger = logging.getLogger(__name__)

# Les methodes open/close ont un parametre `time` (datetime) qui masque le
# module : on garde un alias sur sleep pour pouvoir attendre en toute securite.
_sleep = time.sleep


def _positive(value) -> float:
    return float(value) if value else 0.0


class MT5Broker(PaperBroker):
    """Envoie les ordres au terminal MT5 (ou simule en mode ``dry_run``)."""

    def __init__(
        self,
        client: MT5Client,
        account_cfg: AccountConfig,
        *,
        magic: int,
        deviation: int,
        dry_run: bool = False,
    ) -> None:
        super().__init__(client.instrument, account_cfg)
        self.client = client
        self.mt5 = client.mt5
        self.symbol = client.symbol
        self.magic = int(magic)
        self.deviation = int(deviation)
        self.dry_run = bool(dry_run)

        ai = client.account
        self.currency = str(getattr(ai, "currency", account_cfg.currency))
        self.leverage = max(1, int(getattr(ai, "leverage", account_cfg.leverage)))
        self.balance = float(getattr(ai, "balance", account_cfg.initial_balance))
        self.equity = float(getattr(ai, "equity", self.balance))
        self.margin_used = float(getattr(ai, "margin", 0.0) or 0.0)
        self.initial_balance = self.equity
        self.peak_equity = self.equity

        self._ticket = 0
        self._entry_reason = ""
        self._filling = client.filling_modes()
        self._done_codes = {
            constant(self.mt5, "TRADE_RETCODE_DONE"),
            constant(self.mt5, "TRADE_RETCODE_DONE_PARTIAL"),
            constant(self.mt5, "TRADE_RETCODE_PLACED"),
        }
        self._requote_codes = {
            constant(self.mt5, "TRADE_RETCODE_REQUOTE"),
            constant(self.mt5, "TRADE_RETCODE_PRICE_CHANGED"),
            constant(self.mt5, "TRADE_RETCODE_PRICE_OFF"),
        }
        self._invalid_fill = constant(self.mt5, "TRADE_RETCODE_INVALID_FILL")

        self._update_spread()
        if not self.dry_run:
            self._adopt_existing_position()

    # ------------------------------------------------------------- adoption
    def _adopt_existing_position(self) -> None:
        positions = self.mt5.positions_get(symbol=self.symbol) or []
        if not positions:
            return

        adoptable = [p for p in positions if int(getattr(p, "magic", 0)) == self.magic]
        others = [p for p in positions if int(getattr(p, "magic", 0)) != self.magic]
        if others:
            raise RuntimeError(
                f"Position(s) ouverte(s) sur {self.symbol} sans le magic {self.magic} "
                f"(tickets: {', '.join(str(p.ticket) for p in others)}). "
                "Sur un compte netting, le bot fusionnerait avec elles. "
                "Fermez-les ou utilisez le meme mt5.magic avant de demarrer."
            )
        if len(adoptable) > 1:
            raise RuntimeError(
                f"Plusieurs positions portent le magic {self.magic} sur {self.symbol}. "
                "Compte hedging non supporte : gardez une seule position."
            )

        raw = adoptable[0]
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
        logger.warning(
            "Position existante adoptee : ticket %s, %s %.2f lots @ %.5f (SL %s / TP %s)",
            position.id,
            position.direction.label,
            position.lots,
            position.entry_price,
            position.stop_loss,
            position.take_profit,
        )

    # ---------------------------------------------------------------- etat
    def _refresh_account(self) -> None:
        ai = self.mt5.account_info()
        if ai is None:
            return
        self.balance = float(getattr(ai, "balance", self.balance))
        self.equity = float(getattr(ai, "equity", self.equity))
        self.margin_used = float(getattr(ai, "margin", self.margin_used) or 0.0)
        self.leverage = max(1, int(getattr(ai, "leverage", self.leverage)))
        self.currency = str(getattr(ai, "currency", self.currency))
        self.peak_equity = max(self.peak_equity, self.equity)

    def _update_spread(self) -> None:
        try:
            tick = self.client.tick()
        except Exception as exc:  # marche ferme, connexion perdue, week-end
            logger.debug("Tick indisponible (%s), dernier spread conserve", exc)
            return
        self.spread = float(tick.ask) - float(tick.bid)
        self.spread_pips = self.spread / self.instrument.pip_size
        self.last_bid = float(tick.bid)

    def _live_position(self, ticket: int):
        if not ticket:
            return None
        found = self.mt5.positions_get(ticket=int(ticket))
        return found[0] if found else None

    def _find_new_position(self, order_ticket: int):
        found = self.mt5.positions_get(ticket=int(order_ticket))
        if found:
            return found[0]
        for raw in self.mt5.positions_get(symbol=self.symbol) or []:
            if int(getattr(raw, "magic", 0)) == self.magic:
                return raw
        return None

    # -------------------------------------------------------------- pricing
    def estimate_fill(self, bid: float, direction: Direction) -> float:
        self._update_spread()
        if self.dry_run:
            return super().estimate_fill(bid, direction)
        tick = self.client.tick()
        if direction is Direction.LONG:
            return self.instrument.round_price(float(tick.ask))
        return self.instrument.round_price(float(tick.bid))

    def exit_fill(self, bid: float, direction: Direction) -> float:
        if self.dry_run:
            return super().exit_fill(bid, direction)
        tick = self.client.tick()
        if direction is Direction.LONG:
            return self.instrument.round_price(float(tick.bid))
        return self.instrument.round_price(float(tick.ask))

    # ----------------------------------------------------------------- mark
    def mark(self, bid: float) -> None:
        self._update_spread()
        if self.dry_run:
            super().mark(float(bid))
        else:
            self._refresh_account()

    # ---------------------------------------------------------------- ordre
    def _send(self, request: dict):
        """Envoie une requete avec retries requote / mode de remplissage."""
        request = dict(request)
        attempts = max(1, self.client.cfg.max_retries)
        for attempt in range(1, attempts + 1):
            try:
                result = self.mt5.order_send(request)
            except Exception as exc:  # pragma: no cover - protection runtime
                logger.error("order_send a leve une exception: %s", exc)
                return None

            if result is None:
                logger.error(
                    "order_send a retourne None (tentative %d/%d): %s",
                    attempt,
                    attempts,
                    self.mt5.last_error(),
                )
                continue

            code = int(getattr(result, "retcode", -1))
            if code in self._done_codes:
                return result

            if code in self._requote_codes and attempt < attempts:
                logger.warning(
                    "Requote (retcode %s), nouvelle tentative %d/%d",
                    code,
                    attempt + 1,
                    attempts,
                )
                self._refresh_price(request)
                _sleep(0.2)
                continue

            if code == self._invalid_fill and len(self._filling) > 1:
                self._filling.append(self._filling.pop(0))
                request["type_filling"] = self._filling[0]
                logger.warning(
                    "Mode de remplissage refuse (retcode %s), essai avec %s",
                    code,
                    self._filling[0],
                )
                continue

            logger.error(
                "Ordre refuse: retcode=%s comment=%r (tentative %d/%d)",
                code,
                getattr(result, "comment", ""),
                attempt,
                attempts,
            )
            return None
        return None

    def _refresh_price(self, request: dict) -> None:
        tick = self.client.tick()
        is_buy = int(request.get("type", 0)) == 0
        request["price"] = float(tick.ask if is_buy else tick.bid)

    def _open_request(self, direction: Direction, lots: float, stop_loss, take_profit, reason: str) -> dict:
        tick = self.client.tick()
        is_buy = direction is Direction.LONG
        return {
            "action": constant(self.mt5, "TRADE_ACTION_DEAL"),
            "symbol": self.symbol,
            "volume": float(lots),
            "type": constant(self.mt5, "ORDER_TYPE_BUY") if is_buy else constant(self.mt5, "ORDER_TYPE_SELL"),
            "price": float(tick.ask if is_buy else tick.bid),
            "sl": float(stop_loss or 0.0),
            "tp": float(take_profit or 0.0),
            "deviation": self.deviation,
            "magic": self.magic,
            "comment": (reason or "btrade")[:31],
            "type_time": constant(self.mt5, "ORDER_TIME_GTC"),
            "type_filling": self._filling[0],
        }

    def open(
        self,
        direction: Direction,
        lots: float,
        bid: float,
        time: datetime,
        stop_loss: float | None,
        take_profit: float | None,
        reason: str,
        quote_rate: float,
    ) -> Position | None:
        if self.dry_run:
            self._update_spread()
            return super().open(direction, lots, bid, time, stop_loss, take_profit, reason, quote_rate)

        self._update_spread()
        if self.spread_pips > 1_000:  # garde-fou contre un tick aberrant
            logger.error("Spread aberrant (%.1f pips), ordre annule", self.spread_pips)
            return None

        request = self._open_request(direction, lots, stop_loss, take_profit, reason)
        result = self._send(request)
        if result is None:
            return None

        raw = self._find_new_position(int(getattr(result, "order", 0) or 0))
        if raw is None:
            logger.error(
                "Ordre execute (deal %s) mais position introuvable sur %s",
                getattr(result, "deal", "?"),
                self.symbol,
            )
            return None

        position = Position(
            id=int(raw.ticket),
            symbol=self.symbol,
            direction=direction,
            lots=float(raw.volume),
            entry_price=float(raw.price_open),
            entry_time=self.client.to_utc(raw.time),
            stop_loss=_positive(raw.sl) or None,
            take_profit=_positive(raw.tp) or None,
            entry_reason=reason,
            commission=0.0,
            quote_rate=quote_rate,
        )
        self.positions[position.id] = position
        self._ticket = position.id
        self._entry_reason = reason
        self._refresh_account()
        logger.info(
            "Ouverture MT5 : ticket %s %s %.2f lots @ %.5f (SL %s / TP %s, spread %.1f pips)",
            position.id,
            direction.label,
            position.lots,
            position.entry_price,
            position.stop_loss,
            position.take_profit,
            self.spread_pips,
        )
        return position

    def modify(self, position_id: int, stop_loss: float | None = None, take_profit: float | None = None) -> None:
        if self.dry_run:
            super().modify(position_id, stop_loss, take_profit)
            return

        pos = self.positions.get(position_id)
        if pos is None:
            return
        if self._live_position(position_id) is None:
            logger.debug("Modification ignoree : position %s deja fermee.", position_id)
            return
        sl = self.instrument.round_price(stop_loss) if stop_loss is not None else _positive(pos.stop_loss)
        tp = self.instrument.round_price(take_profit) if take_profit is not None else _positive(pos.take_profit)
        request = {
            "action": constant(self.mt5, "TRADE_ACTION_SLTP"),
            "symbol": self.symbol,
            "position": int(position_id),
            "sl": float(sl or 0.0),
            "tp": float(tp or 0.0),
            "magic": self.magic,
        }
        result = self._send(request)
        if result is None:
            return
        if stop_loss is not None:
            pos.stop_loss = self.instrument.round_price(stop_loss)
        if take_profit is not None:
            pos.take_profit = self.instrument.round_price(take_profit)
        logger.info("Stops mis a jour (ticket %s): SL %s / TP %s", position_id, pos.stop_loss, pos.take_profit)

    # ----------------------------------------------------------- historique
    def _deal_reason(self, code, fallback: str | None = None) -> str:
        mapping = {
            constant(self.mt5, "DEAL_REASON_SL"): "stop_loss",
            constant(self.mt5, "DEAL_REASON_TP"): "take_profit",
            constant(self.mt5, "DEAL_REASON_SO"): "stop_out",
            constant(self.mt5, "DEAL_REASON_CLIENT"): "manual",
            constant(self.mt5, "DEAL_REASON_EXPERT"): "expert",
        }
        return fallback or mapping.get(code, "closed")

    def _trade_from_history(self, ticket: int, position: Position, reason: str | None = None) -> Trade | None:
        deals = self.mt5.history_deals_get(position=int(ticket)) or []
        if not deals:
            return None

        entry_in = constant(self.mt5, "DEAL_ENTRY_IN")
        entry_out = constant(self.mt5, "DEAL_ENTRY_OUT")
        entry_out_by = constant(self.mt5, "DEAL_ENTRY_OUT_BY")
        entries = [d for d in deals if int(getattr(d, "entry", -1)) == entry_in]
        exits = [d for d in deals if int(getattr(d, "entry", -1)) in (entry_out, entry_out_by)]
        if not exits:
            return None

        entry = entries[0] if entries else None
        exit_deal = exits[-1]
        entry_price = float(getattr(entry, "price", position.entry_price)) if entry else position.entry_price
        exit_price = float(exit_deal.price)

        gross = sum(float(getattr(d, "profit", 0.0) or 0.0) for d in deals)
        swap = sum(float(getattr(d, "swap", 0.0) or 0.0) for d in deals)
        # MT5 exprime les commissions en negatif : on les ramene en cout positif.
        commission = -sum(float(getattr(d, "commission", 0.0) or 0.0) for d in deals)
        exit_time = self.client.to_utc(exit_deal.time)
        pips = (exit_price - entry_price) * position.direction.sign / self.instrument.pip_size

        return Trade(
            id=int(ticket),
            symbol=self.symbol,
            direction=position.direction,
            lots=float(exit_deal.volume),
            entry_price=entry_price,
            exit_price=exit_price,
            entry_time=position.entry_time,
            exit_time=exit_time,
            gross_pnl=gross,
            commission=commission,
            swap=swap,
            pips=pips,
            reason_in=position.entry_reason,
            reason_out=self._deal_reason(getattr(exit_deal, "reason", None), reason),
            stop_loss=position.stop_loss,
            take_profit=position.take_profit,
        )

    def close(
        self,
        position_id: int,
        bid: float,
        time: datetime,
        reason: str,
        quote_rate: float | None = None,
    ) -> Trade | None:
        if self.dry_run:
            return super().close(position_id, bid, time, reason, quote_rate)

        pos = self.positions.get(position_id)
        if pos is None:
            logger.warning("Fermeture demandee sur un ticket inconnu: %s", position_id)
            return None

        tick = self.client.tick()
        is_long = pos.direction is Direction.LONG
        request = {
            "action": constant(self.mt5, "TRADE_ACTION_DEAL"),
            "symbol": self.symbol,
            "position": int(position_id),
            "volume": float(pos.lots),
            "type": constant(self.mt5, "ORDER_TYPE_SELL") if is_long else constant(self.mt5, "ORDER_TYPE_BUY"),
            "price": float(tick.bid if is_long else tick.ask),
            "deviation": self.deviation,
            "magic": self.magic,
            "comment": (reason or "close")[:31],
            "type_time": constant(self.mt5, "ORDER_TIME_GTC"),
            "type_filling": self._filling[0],
        }
        result = self._send(request)
        if result is None:
            return None

        close_price = float(getattr(result, "price", request["price"]) or request["price"])
        trade = None
        for _ in range(5):
            trade = self._trade_from_history(position_id, pos, reason)
            if trade is not None:
                break
            _sleep(0.1)
        if trade is None:
            trade = self._fallback_trade(pos, close_price, time, reason)

        del self.positions[position_id]
        self._ticket = 0
        self.trades.append(trade)
        self._refresh_account()
        logger.info(
            "Fermeture MT5 : ticket %s @ %.5f | %+.2f %s | %s",
            position_id,
            trade.exit_price,
            trade.net_pnl,
            self.currency,
            trade.reason_out,
        )
        if self.on_trade:
            self.on_trade(trade)
        return trade

    def _fallback_trade(self, pos: Position, price: float, time: datetime, reason: str) -> Trade:
        gross = pos.gross_pnl(price, self.instrument.contract_size, pos.quote_rate)
        pips = (price - pos.entry_price) * pos.direction.sign / self.instrument.pip_size
        return Trade(
            id=pos.id,
            symbol=self.symbol,
            direction=pos.direction,
            lots=pos.lots,
            entry_price=pos.entry_price,
            exit_price=price,
            entry_time=pos.entry_time,
            exit_time=time,
            gross_pnl=gross,
            commission=0.0,
            swap=pos.swap,
            pips=pips,
            reason_in=pos.entry_reason,
            reason_out=reason,
            stop_loss=pos.stop_loss,
            take_profit=pos.take_profit,
        )

    # ------------------------------------------------------------- stops
    def check_stops(self, candle, quote_rate: float) -> list[Trade]:
        if self.dry_run:
            return super().check_stops(candle, quote_rate)

        pos = self.position
        if pos is None:
            return []

        live = self._live_position(pos.id)
        if live is not None:
            pos.lots = float(live.volume)
            pos.stop_loss = _positive(live.sl) or None
            pos.take_profit = _positive(live.tp) or None
            self._refresh_account()
            return []

        # La position a disparu : SL, TP ou stop-out cote serveur.
        trade = self._trade_from_history(pos.id, pos)
        if trade is None:
            logger.warning(
                "Position %s introuvable et aucun deal de cloture retrouve.", pos.id
            )
            return []

        del self.positions[pos.id]
        self._ticket = 0
        self.trades.append(trade)
        self._refresh_account()
        logger.info(
            "Cloture serveur : ticket %s | %s | %+.2f %s",
            pos.id,
            trade.reason_out,
            trade.net_pnl,
            self.currency,
        )
        if self.on_trade:
            self.on_trade(trade)
        return [trade]

    def apply_swap(self) -> None:
        # Le swap est applique par le broker : rien a simuler.
        return None

    def check_margin(self, candle, quote_rate: float) -> list[Trade]:
        # Le stop-out est gere par le serveur.
        return []

    # -------------------------------------------------------------- resume
    def snapshot(self) -> dict:
        snap = super().snapshot()
        snap.update(
            {
                "mode": "dry_run" if self.dry_run else "mt5",
                "ticket": self._ticket or None,
                "spread_pips": round(self.spread_pips, 2),
                "account": self.client.account_snapshot(),
            }
        )
        return snap
