"""Couche OANDA v20 (REST) pour un compte de demonstration.

OANDA est utilise pour tourner sur un hebergeur Linux (Render) : contrairement
au module ``MetaTrader5``, l'API v20 est du HTTP pur et fonctionne partout.

Le broker reprend l'interface de :class:`PaperBroker`. Les stops et take
profits sont places cote serveur des l'ouverture du trade : le bot peut
s'arreter (mise en veille Render, redeploiement) sans laisser une position
sans protection. Au redemarrage, la position est adoptee.
"""

from __future__ import annotations

import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from .broker import PaperBroker
from .config import AccountConfig, OandaConfig
from .instruments import build_instrument
from .models import Candle, Direction, Instrument, Position, Trade

logger = logging.getLogger(__name__)

PRACTICE_URL = "https://api-fxpractice.oanda.com"
LIVE_URL = "https://api-fxtrade.oanda.com"

# Granularites acceptees par /v3/instruments/{instrument}/candles.
GRANULARITIES = {"M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1"}

_NS_PATTERN = re.compile(r"(\.\d{6})\d+")


class OandaError(RuntimeError):
    """Appel OANDA refuse ou reponse invalide."""


class OandaNotDemoError(RuntimeError):
    """Le compte OANDA connecte n'est pas un compte practice."""


def parse_time(value: str) -> datetime:
    """Convertit un horodatage RFC3339 OANDA en datetime UTC."""
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # OANDA renvoie parfois des nanosecondes : fromisoformat en accepte 6 max.
    text = _NS_PATTERN.sub(r"\1", text)
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_time(value: datetime) -> str:
    """Formate un datetime en RFC3339 (parametres from/to de l'API)."""
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _price(value: Any) -> float | None:
    """Lit le prix d'un sous-objet OANDA (stopLossOrder, takeProfitOrder...)."""
    if not value:
        return None
    try:
        return float(value.get("price"))
    except (TypeError, ValueError, AttributeError):
        return None


def _number(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class OandaClient:
    """Client REST OANDA v20 et description de l'instrument negocie."""

    def __init__(
        self,
        cfg: OandaConfig,
        symbol: str,
        *,
        http=None,
        require_demo: bool = True,
        auto_initialize: bool = True,
    ) -> None:
        self.cfg = cfg
        self.requested_symbol = symbol
        self.token = (os.environ.get("OANDA_API_TOKEN") or cfg.token or "").strip()
        self.account_id = (os.environ.get("OANDA_ACCOUNT_ID") or cfg.account_id or "").strip()
        self.env = (os.environ.get("OANDA_ENV") or cfg.env or "practice").lower()
        self.is_demo = self.env == "practice"
        self.base_url = PRACTICE_URL if self.is_demo else LIVE_URL
        self.timeout = max(1.0, float(cfg.timeout))
        self.max_retries = max(1, int(cfg.max_retries))
        self.tag = (cfg.tag or "btrade").strip() or "btrade"
        self.require_demo = bool(require_demo)

        self.symbol = symbol.strip().upper()
        self.instrument: Instrument | None = None
        self.account: dict = {}
        self.currency = "USD"
        self.balance = 0.0
        self.equity = 0.0
        self.margin_used = 0.0
        self.margin_free = 0.0
        self.leverage = 20

        self._owns_http = http is None
        self.http = http if http is not None else requests.Session()
        self.http.headers.update(
            {
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "Accept-Datetime-Format": "RFC3339",
                "User-Agent": "B_Trade/1.0",
            }
        )
        if auto_initialize:
            self.initialize()

    # ------------------------------------------------------------ connexion
    def initialize(self) -> None:
        if not self.token:
            raise OandaError(
                "Token OANDA manquant. Renseignez OANDA_API_TOKEN (ou [oanda].token). "
                "Le token se genere dans 'Manage API Access' du compte practice."
            )
        if not self.account_id:
            raise OandaError(
                "Identifiant de compte OANDA manquant. Renseignez OANDA_ACCOUNT_ID "
                "(ou [oanda].account_id)."
            )
        if self.cfg.demo_only and self.require_demo and not self.is_demo:
            raise OandaNotDemoError(
                f"oanda.env={self.env!r} : B_Trade refuse de trader autre chose qu'un "
                "compte practice. Utilisez OANDA_ENV=practice, ou desactivez "
                "oanda.demo_only en connaissance de cause."
            )
        self.refresh_account()
        self._resolve_instrument()
        logger.info(
            "OANDA connecte : compte %s (%s), symbole %s, balance %.2f %s, levier 1:%d",
            self.account_id,
            "practice" if self.is_demo else "LIVE",
            self.symbol,
            self.balance,
            self.currency,
            self.leverage,
        )

    def shutdown(self) -> None:
        if self._owns_http:
            try:
                self.http.close()
            except Exception:  # pragma: no cover - arret best effort
                pass

    # --------------------------------------------------------------- compte
    def refresh_account(self) -> dict:
        data = self._get(f"/v3/accounts/{self.account_id}/summary")
        account = data.get("account") or {}
        if not account:
            raise OandaError("Reponse de compte OANDA vide.")
        self.account = account
        self.currency = str(account.get("currency", "USD"))
        self.balance = _number(account.get("balance"))
        unrealized = _number(account.get("unrealizedPL"))
        self.equity = _number(account.get("NAV"), self.balance + unrealized)
        self.margin_used = _number(account.get("marginUsed"))
        self.margin_free = _number(account.get("marginAvailable"), self.equity - self.margin_used)
        margin_rate = _number(account.get("marginRate"), 0.05) or 0.05
        self.leverage = max(1, min(1000, int(round(1.0 / margin_rate))))
        return account

    def account_snapshot(self) -> dict:
        return {
            "id": self.account_id,
            "env": self.env,
            "demo": self.is_demo,
            "currency": self.currency,
            "balance": self.balance,
            "equity": self.equity,
            "margin_used": self.margin_used,
            "margin_free": self.margin_free,
            "leverage": self.leverage,
            "open_trade_count": self.account.get("openTradeCount"),
        }

    def _resolve_instrument(self) -> None:
        data = self._get(f"/v3/accounts/{self.account_id}/instruments")
        instruments = data.get("instruments") or []
        wanted = self.symbol
        raw = next((item for item in instruments if item.get("name") == wanted), None)
        if raw is None:
            # Accepte aussi EURUSD -> EUR_USD.
            normalized = re.sub(r"[^A-Z]", "", wanted)
            raw = next(
                (
                    item
                    for item in instruments
                    if re.sub(r"[^A-Z]", "", str(item.get("name", "")).upper()) == normalized
                ),
                None,
            )
        if raw is None:
            raise OandaError(
                f"Instrument introuvable chez OANDA : {self.requested_symbol}. "
                "Utilisez le nom v20, par exemple EUR_USD."
            )

        self.symbol = str(raw.get("name"))
        fallback = build_instrument(self.symbol)
        digits = int(raw.get("displayPrecision", fallback.digits))
        pip_location = int(raw.get("pipLocation", -4 if fallback.pip_size == 0.0001 else -2))
        pip_size = 10.0 ** pip_location
        contract_size = 100_000.0
        unit_precision = max(0, int(raw.get("tradeUnitsPrecision", 0)))
        lot_step = (10.0 ** -unit_precision) / contract_size
        min_units = max(1.0, _number(raw.get("minimumTradeSize"), 1.0))
        max_units = max(min_units, _number(raw.get("maximumOrderUnits"), 100_000_000.0))

        self.instrument = Instrument(
            symbol=self.symbol,
            base=fallback.base,
            quote=fallback.quote,
            contract_size=contract_size,
            pip_size=pip_size,
            digits=digits,
            min_lot=min_units / contract_size,
            lot_step=max(lot_step, 1e-8),
            max_lot=max_units / contract_size,
        )

    # --------------------------------------------------------------- marche
    def pricing(self) -> tuple[float, float, bool]:
        data = self._get(
            f"/v3/accounts/{self.account_id}/pricing",
            params={"instruments": self.symbol},
        )
        prices = data.get("prices") or []
        if not prices:
            raise OandaError(f"Aucun prix OANDA pour {self.symbol} (marche ferme ?).")
        entry = prices[0]
        bids = entry.get("bids") or []
        asks = entry.get("asks") or []
        bid = _number(bids[0].get("price")) if bids else _number(entry.get("closeoutBid"))
        ask = _number(asks[0].get("price")) if asks else _number(entry.get("closeoutAsk"))
        if bid <= 0 or ask <= 0:
            raise OandaError(f"Prix OANDA invalides pour {self.symbol}: bid={bid}, ask={ask}")
        return bid, ask, bool(entry.get("tradeable", True))

    def candles(self, timeframe: str, count: int) -> list[Candle]:
        """Dernieres bougies *closes* (la bougie en formation est ecartee)."""
        granularity = timeframe.upper()
        if granularity not in GRANULARITIES:
            raise ValueError(f"Timeframe non supporte par OANDA: {timeframe}")
        wanted = max(1, int(count))
        data = self._get(
            f"/v3/instruments/{self.symbol}/candles",
            params={
                "granularity": granularity,
                "count": min(wanted + 1, 5000),
                "price": "M",
            },
        )
        result: list[Candle] = []
        for row in data.get("candles") or []:
            if not row.get("complete", False):
                continue
            mid = row.get("mid") or row.get("bid") or row.get("ask") or {}
            try:
                result.append(
                    Candle(
                        time=parse_time(row["time"]),
                        open=float(mid["o"]),
                        high=float(mid["h"]),
                        low=float(mid["l"]),
                        close=float(mid["c"]),
                        volume=_number(row.get("volume")),
                    )
                )
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning("Bougie OANDA ignoree (%s): %s", exc, row)
        return result[-wanted:]

    def open_trades(self) -> list[dict]:
        data = self._get(f"/v3/accounts/{self.account_id}/openTrades")
        return [
            trade
            for trade in (data.get("trades") or [])
            if str(trade.get("instrument")) == self.symbol
        ]

    # -------------------------------------------------------------- ordres
    def market_order(
        self,
        units: int,
        stop_loss: float | None,
        take_profit: float | None,
        reason: str,
    ) -> dict:
        order: dict[str, Any] = {
            "type": "MARKET",
            "instrument": self.symbol,
            "units": str(int(units)),
            "timeInForce": "FOK",
            "positionFill": "DEFAULT",
            "clientExtensions": {
                "tag": self.tag[:128],
                "comment": (reason or "btrade")[:128],
            },
        }
        if stop_loss is not None:
            order["stopLossOnFill"] = {
                "price": self._format_price(stop_loss),
                "timeInForce": "GTC",
            }
        if take_profit is not None:
            order["takeProfitOnFill"] = {
                "price": self._format_price(take_profit),
                "timeInForce": "GTC",
            }
        return self._post(f"/v3/accounts/{self.account_id}/orders", {"order": order})

    def close_trade(self, trade_id: int) -> dict:
        return self._put(
            f"/v3/accounts/{self.account_id}/trades/{int(trade_id)}/close",
            {"units": "ALL"},
        )

    def set_dependent_orders(
        self,
        trade_id: int,
        stop_loss: float | None = None,
        take_profit: float | None = None,
    ) -> dict:
        body: dict[str, Any] = {}
        if stop_loss is not None:
            body["stopLoss"] = {
                "price": self._format_price(stop_loss),
                "timeInForce": "GTC",
            }
        if take_profit is not None:
            body["takeProfit"] = {
                "price": self._format_price(take_profit),
                "timeInForce": "GTC",
            }
        if not body:
            return {}
        return self._put(
            f"/v3/accounts/{self.account_id}/trades/{int(trade_id)}/orders",
            body,
        )

    def find_close_transaction(
        self, trade_id: int, since: datetime
    ) -> tuple[dict, dict] | None:
        """Retrouve la transaction qui a ferme un trade (SL/TP ou closeout)."""
        params = {
            "from": format_time(since),
            "to": format_time(datetime.now(timezone.utc)),
            "type": "ORDER_FILL",
            "pageSize": 500,
        }
        data = self._get(f"/v3/accounts/{self.account_id}/transactions", params=params)
        pages = data.get("pages")
        if not pages:
            pages = [data]
        for page in pages:
            for transaction in page.get("transactions") or []:
                for closed in transaction.get("tradesClosed") or []:
                    if int(_number(closed.get("tradeID"), -1)) == int(trade_id):
                        return transaction, closed
        return None

    def _format_price(self, value: float) -> str:
        digits = self.instrument.digits if self.instrument else 5
        return f"{float(value):.{digits}f}"

    # ----------------------------------------------------------------- HTTP
    def _get(self, path: str, *, params: dict | None = None) -> dict:
        return self._request("GET", path, params=params)

    def _post(self, path: str, body: dict) -> dict:
        return self._request("POST", path, body=body)

    def _put(self, path: str, body: dict) -> dict:
        return self._request("PUT", path, body=body)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        body: dict | None = None,
    ) -> dict:
        url = self.base_url + path
        last_error: str = ""
        for attempt in range(1, self.max_retries + 1):
            try:
                response = self.http.request(
                    method,
                    url,
                    params=params,
                    json=body,
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:
                last_error = f"reseau: {exc}"
                logger.warning(
                    "OANDA %s %s indisponible (tentative %d/%d): %s",
                    method,
                    path,
                    attempt,
                    self.max_retries,
                    exc,
                )
                if attempt < self.max_retries:
                    time.sleep(min(2 ** attempt, 10))
                continue

            status = int(getattr(response, "status_code", 0))
            if status == 429 or 500 <= status < 600:
                last_error = f"HTTP {status}"
                logger.warning(
                    "OANDA %s %s -> %s (tentative %d/%d)",
                    method,
                    path,
                    status,
                    attempt,
                    self.max_retries,
                )
                if attempt < self.max_retries:
                    time.sleep(min(2 ** attempt, 10))
                continue

            if status >= 400:
                detail = (getattr(response, "text", "") or "")[:300]
                raise OandaError(f"OANDA {method} {path} -> HTTP {status}: {detail}")

            if not getattr(response, "content", b""):
                return {}
            try:
                return response.json()
            except ValueError as exc:
                raise OandaError(f"Reponse OANDA non JSON sur {path}: {exc}") from exc

        raise OandaError(f"OANDA {method} {path} a echoue apres {self.max_retries} essais ({last_error})")


class OandaBroker(PaperBroker):
    """Envoie les ordres a OANDA (ou simule en mode ``dry_run``)."""

    def __init__(self, client: OandaClient, account_cfg: AccountConfig, *, dry_run: bool = False) -> None:
        if client.instrument is None:
            raise RuntimeError("Client OANDA non initialise.")
        super().__init__(client.instrument, account_cfg)
        self.client = client
        self.symbol = client.symbol
        self.dry_run = bool(dry_run)

        client.refresh_account()
        self.currency = client.currency
        self.leverage = client.leverage
        self.balance = client.balance
        self.equity = client.equity
        self.margin_used = client.margin_used
        self.initial_balance = self.equity
        self.peak_equity = self.equity
        self._last_ask: float | None = None
        self._tradeable = True

        self._update_spread()
        if not self.dry_run:
            self._adopt_existing_position()

    # ------------------------------------------------------------- adoption
    def _adopt_existing_position(self) -> None:
        trades = self.client.open_trades()
        if not trades:
            return
        if len(trades) > 1:
            raise RuntimeError(
                f"{len(trades)} trades OANDA ouverts sur {self.symbol} "
                f"(ids: {', '.join(str(t.get('id')) for t in trades)}). "
                "B_Trade ne gere qu'une position nette : fermez les autres trades "
                "avant de demarrer."
            )

        raw = trades[0]
        units = _number(raw.get("currentUnits"), _number(raw.get("initialUnits")))
        if units == 0:
            return
        direction = Direction.LONG if units > 0 else Direction.SHORT
        position = Position(
            id=int(raw["id"]),
            symbol=self.symbol,
            direction=direction,
            lots=abs(units) / self.instrument.contract_size,
            entry_price=_number(raw.get("price")),
            entry_time=parse_time(raw["openTime"]),
            stop_loss=_price(raw.get("stopLossOrder")),
            take_profit=_price(raw.get("takeProfitOrder")),
            entry_reason="adopted",
            quote_rate=1.0,
        )
        self.positions[position.id] = position
        logger.warning(
            "Trade OANDA existant adopte : id %s, %s %.5f lots @ %.5f (SL %s / TP %s)",
            position.id,
            direction.label,
            position.lots,
            position.entry_price,
            position.stop_loss,
            position.take_profit,
        )

    # ---------------------------------------------------------------- etat
    def _refresh_account(self) -> None:
        try:
            self.client.refresh_account()
        except OandaError as exc:
            logger.warning("Rafraichissement du compte OANDA impossible: %s", exc)
            return
        self.balance = self.client.balance
        self.equity = self.client.equity
        self.margin_used = self.client.margin_used
        self.leverage = self.client.leverage
        self.currency = self.client.currency
        self.peak_equity = max(self.peak_equity, self.equity)

    def _update_spread(self) -> None:
        try:
            bid, ask, tradeable = self.client.pricing()
        except OandaError as exc:
            logger.debug("Prix OANDA indisponible (%s), dernier spread conserve", exc)
            return
        self.spread = ask - bid
        self.spread_pips = self.spread / self.instrument.pip_size
        self.last_bid = bid
        self._last_ask = ask
        self._tradeable = tradeable

    def _quote(self, fallback_bid: float) -> tuple[float, float]:
        self._update_spread()
        if self.last_bid is None or self._last_ask is None:
            return fallback_bid, fallback_bid + self.spread
        return self.last_bid, self._last_ask

    # -------------------------------------------------------------- pricing
    def estimate_fill(self, bid: float, direction: Direction) -> float:
        live_bid, live_ask = self._quote(bid)
        price = live_ask if direction is Direction.LONG else live_bid
        return self.instrument.round_price(price)

    def exit_fill(self, bid: float, direction: Direction) -> float:
        live_bid, live_ask = self._quote(bid)
        price = live_bid if direction is Direction.LONG else live_ask
        return self.instrument.round_price(price)

    # ----------------------------------------------------------------- mark
    def mark(self, bid: float) -> None:
        if self.dry_run:
            live_bid, _ = self._quote(bid)
            super().mark(live_bid)
        else:
            self._update_spread()
            self._refresh_account()

    # ---------------------------------------------------------------- ordre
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
            return super().open(
                direction, lots, bid, time, stop_loss, take_profit, reason, quote_rate
            )

        self._update_spread()
        if not self._tradeable:
            logger.warning("OANDA indique %s non negociable, ordre annule", self.symbol)
            return None
        if self.spread_pips > 1_000:
            logger.error("Spread OANDA aberrant (%.1f pips), ordre annule", self.spread_pips)
            return None

        units = int(round(lots * self.instrument.contract_size))
        if units <= 0:
            return None
        signed_units = units if direction is Direction.LONG else -units

        try:
            data = self.client.market_order(signed_units, stop_loss, take_profit, reason)
        except OandaError as exc:
            logger.error("Ordre OANDA refuse: %s", exc)
            return None

        fill = data.get("orderFillTransaction")
        if not fill:
            reject = data.get("orderRejectTransaction") or {}
            logger.error(
                "Ordre OANDA rejete: %s (%s)",
                reject.get("rejectReason", "raison inconnue"),
                reject.get("rejectReason", ""),
            )
            return None

        opened = fill.get("tradesOpened") or []
        if not opened:
            logger.error(
                "Ordre OANDA rempli (transaction %s) mais aucun trade ouvert",
                fill.get("id", "?"),
            )
            return None

        raw = opened[0]
        position = Position(
            id=int(raw["tradeID"]),
            symbol=self.symbol,
            direction=direction,
            lots=abs(_number(raw.get("units"), signed_units)) / self.instrument.contract_size,
            entry_price=_number(raw.get("price"), _number(fill.get("price"))),
            entry_time=parse_time(fill.get("time") or raw.get("openTime")),
            stop_loss=stop_loss,
            take_profit=take_profit,
            entry_reason=reason,
            commission=0.0,
            quote_rate=quote_rate,
        )
        self.positions[position.id] = position
        self._refresh_account()
        logger.info(
            "Ouverture OANDA : trade %s %s %.5f lots @ %.5f (SL %s / TP %s, spread %.1f pips)",
            position.id,
            direction.label,
            position.lots,
            position.entry_price,
            position.stop_loss,
            position.take_profit,
            self.spread_pips,
        )
        return position

    def modify(
        self,
        position_id: int,
        stop_loss: float | None = None,
        take_profit: float | None = None,
    ) -> None:
        if self.dry_run:
            super().modify(position_id, stop_loss, take_profit)
            return

        pos = self.positions.get(position_id)
        if pos is None or (stop_loss is None and take_profit is None):
            return
        if not self._trade_exists(position_id):
            logger.debug("Modification ignoree : trade OANDA %s deja ferme.", position_id)
            return
        try:
            self.client.set_dependent_orders(position_id, stop_loss, take_profit)
        except OandaError as exc:
            logger.error("Modification SL/TP OANDA refusee: %s", exc)
            return
        if stop_loss is not None:
            pos.stop_loss = self.instrument.round_price(stop_loss)
        if take_profit is not None:
            pos.take_profit = self.instrument.round_price(take_profit)
        logger.info(
            "Stops mis a jour (trade %s): SL %s / TP %s",
            position_id,
            pos.stop_loss,
            pos.take_profit,
        )

    def _trade_exists(self, trade_id: int) -> bool:
        try:
            trades = self.client.open_trades()
        except OandaError:
            return True  # en cas de doute, on tente la modification
        return any(int(t.get("id", 0)) == int(trade_id) for t in trades)

    # ----------------------------------------------------------- historique
    def _reason_from_transaction(self, value: str | None) -> str:
        reason = str(value or "").upper()
        mapping = {
            "STOP_LOSS_ORDER": "stop_loss",
            "TAKE_PROFIT_ORDER": "take_profit",
            "MARGIN_CLOSEOUT": "stop_out",
        }
        if reason in mapping:
            return mapping[reason]
        if "MARKET_ORDER" in reason:
            return "manual"
        return "closed_server"

    def _trade_from_fill(self, pos: Position, fill: dict, reason: str) -> Trade:
        closed = fill.get("tradesClosed") or []
        realized = sum(_number(item.get("realizedPL")) for item in closed)
        financing = sum(_number(item.get("financing")) for item in closed)
        units = sum(abs(_number(item.get("units"))) for item in closed)
        exit_price = _number(fill.get("price"))
        if exit_price <= 0 and closed:
            exit_price = _number(closed[0].get("price"))
        if exit_price <= 0:
            exit_price = pos.entry_price
        if not closed and fill.get("pl") is None:
            realized = pos.gross_pnl(
                exit_price, self.instrument.contract_size, pos.quote_rate
            )
        lots = units / self.instrument.contract_size if units > 0 else pos.lots
        pips = (exit_price - pos.entry_price) * pos.direction.sign / self.instrument.pip_size
        return Trade(
            id=pos.id,
            symbol=self.symbol,
            direction=pos.direction,
            lots=lots,
            entry_price=pos.entry_price,
            exit_price=exit_price,
            entry_time=pos.entry_time,
            exit_time=parse_time(fill.get("time")) if fill.get("time") else pos.entry_time,
            gross_pnl=realized,
            commission=0.0,
            swap=financing,
            pips=pips,
            reason_in=pos.entry_reason,
            reason_out=reason,
            stop_loss=pos.stop_loss,
            take_profit=pos.take_profit,
        )

    def _finalize(self, pos: Position, trade: Trade) -> None:
        self.positions.pop(pos.id, None)
        self.trades.append(trade)
        self._refresh_account()
        logger.info(
            "Fermeture OANDA : trade %s @ %.5f | %+.2f %s | %s",
            pos.id,
            trade.exit_price,
            trade.net_pnl,
            self.currency,
            trade.reason_out,
        )
        if self.on_trade:
            self.on_trade(trade)

    def _reconcile(self, pos: Position) -> Trade | None:
        since = pos.entry_time - timedelta(hours=2)
        try:
            found = self.client.find_close_transaction(pos.id, since)
        except OandaError as exc:
            logger.warning("Historique OANDA indisponible pour le trade %s: %s", pos.id, exc)
            return None
        if found is None:
            return None
        transaction, closed = found
        fill = {
            "price": closed.get("price"),
            "time": transaction.get("time"),
            "tradesClosed": [closed],
        }
        trade = self._trade_from_fill(
            pos, fill, self._reason_from_transaction(transaction.get("reason"))
        )
        self._finalize(pos, trade)
        return trade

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
            logger.warning("Fermeture demandee sur un trade OANDA inconnu: %s", position_id)
            return None

        try:
            data = self.client.close_trade(position_id)
        except OandaError as exc:
            logger.warning(
                "Fermeture OANDA impossible pour %s (%s), reconciliation", position_id, exc
            )
            return self._reconcile(pos)

        fill = data.get("orderFillTransaction") or {}
        trade = self._trade_from_fill(pos, fill, reason)
        self._finalize(pos, trade)
        return trade

    # ------------------------------------------------------------- stops
    def check_stops(self, candle: Candle, quote_rate: float) -> list[Trade]:
        if self.dry_run:
            return super().check_stops(candle, quote_rate)

        pos = self.position
        if pos is None:
            return []

        try:
            live_trades = self.client.open_trades()
        except OandaError as exc:
            logger.warning("Lecture des trades OANDA impossible: %s", exc)
            return []

        match = next((t for t in live_trades if int(t.get("id", 0)) == pos.id), None)
        if match is not None:
            pos.lots = (
                abs(_number(match.get("currentUnits"), _number(match.get("initialUnits"))))
                / self.instrument.contract_size
                or pos.lots
            )
            live_sl = _price(match.get("stopLossOrder"))
            live_tp = _price(match.get("takeProfitOrder"))
            if live_sl is not None:
                pos.stop_loss = live_sl
            if live_tp is not None:
                pos.take_profit = live_tp
            self._refresh_account()
            return []

        # Le trade a disparu : SL, TP, closeout ou fermeture manuelle.
        trade = self._reconcile(pos)
        if trade is None:
            logger.warning(
                "Trade OANDA %s introuvable et aucune transaction de cloture retrouvee : "
                "position locale abandonnee.",
                pos.id,
            )
            trade = self._trade_from_fill(
                pos,
                {"price": candle.close, "time": candle.time.isoformat(), "tradesClosed": []},
                "closed_server",
            )
            self._finalize(pos, trade)
        return [trade]

    def apply_swap(self) -> None:
        # Le financement est applique par OANDA dans le solde du compte.
        return None

    def check_margin(self, candle: Candle, quote_rate: float) -> list[Trade]:
        # Le stop-out est gere par OANDA.
        return []

    # -------------------------------------------------------------- resume
    def snapshot(self) -> dict:
        snap = super().snapshot()
        snap.update(
            {
                "mode": "dry_run" if self.dry_run else "oanda",
                "trade_id": self.position.id if self.position else None,
                "spread_pips": round(self.spread_pips, 2),
                "account": self.client.account_snapshot(),
            }
        )
        return snap
