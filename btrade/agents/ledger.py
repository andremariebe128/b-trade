"""Grand-livre : reconstruit l'etat du compte depuis l'historique du broker.

Un passage du cron ne se souvient de rien. Pour appliquer des limites
quotidiennes, un temps de repos apres une perte ou un arret sur drawdown, on
relit donc les deals du compte (`history_deals_get`). Aucun fichier d'etat,
aucun stockage externe : le broker fait foi.
"""

from __future__ import annotations

import logging
import time as _time
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timedelta, timezone

from ..config import parse_track_since
from ..mt5_client import MT5Client, constant

logger = logging.getLogger(__name__)


@dataclass
class OwnTrade:
    position_id: int
    opened: datetime | None
    closed: datetime
    net: float


@dataclass
class LedgerView:
    now: datetime
    balance: float
    equity: float
    day_start: datetime
    day_start_balance: float
    day_pnl: float
    day_pnl_pct: float
    entries_today: int
    entry_comments: set[str]
    last_close_time: datetime | None
    last_close_net: float
    last_close_loss: bool            # perte reelle (au-dela de la tolerance break-even)
    losses_in_row_today: int
    peak_balance: float
    drawdown_pct: float
    own_positions: list = field(default_factory=list)      # positions brutes MT5 (notre magic)
    own_opened: list[datetime] = field(default_factory=list)  # heure d'ouverture UTC (meme ordre)
    foreign_positions: list = field(default_factory=list)  # autres magics sur le symbole
    deals_seen: int = 0


def utc_day_start(now: datetime) -> datetime:
    return datetime.combine(now.date(), dtime.min, tzinfo=timezone.utc)


class BrokerLedger:
    def __init__(
        self,
        client: MT5Client,
        *,
        magic: int,
        symbol: str,
        lookback_days: int = 60,
        track_since: str = "",
        loss_tolerance_pct: float = 0.0,
        sync_retries: int = 2,
        sync_delay: float = 3.0,
    ) -> None:
        self.client = client
        self.mt5 = client.mt5
        self.magic = int(magic)
        self.symbol = symbol
        self.lookback_days = max(1, int(lookback_days))
        self.track_since = track_since
        self.loss_tolerance_pct = max(0.0, float(loss_tolerance_pct))
        self.sync_retries = max(0, int(sync_retries))
        self.sync_delay = max(0.0, float(sync_delay))

    # ------------------------------------------------------------ lecture
    def _listify(self, raw, what: str) -> list:
        """Certaines versions de MT5 renvoient None pour « aucun resultat ».

        None accompagne d'un code d'erreur « succes » (1) ou « ok » (0) vaut une
        liste vide ; tout autre code est une vraie erreur.
        """
        if raw is not None:
            return list(raw)
        error = self.mt5.last_error()
        code = error[0] if isinstance(error, (tuple, list)) and error else error
        if code in (0, 1):
            return []
        raise RuntimeError(f"{what} a echoue : {error}")

    def _fetch_deals(self, now: datetime) -> list:
        # Les horodatages MT5 sont en heure serveur : on elargit la fenetre
        # puis on refiltre nous-memes apres conversion en vrai UTC.
        start = now - timedelta(days=self.lookback_days + 1)
        end = now + timedelta(days=2)
        select = getattr(self.mt5, "history_select", None)
        if callable(select):  # force la synchronisation de l'historique local
            try:
                select(start, end)
            except Exception:  # facultatif
                logger.debug("history_select a echoue", exc_info=True)
        # Le vrai module MT5 refuse parfois certaines formes d'arguments
        # (« Invalid arguments », -2) selon les versions. On essaie donc plusieurs
        # combinaisons (fenetre, type de date, appel nomme ou positionnel) et on
        # garde la premiere qui repond. Le journal dit laquelle a fonctionne.
        windows = [
            ("fenetre complete", start, end),
            ("jusqu'a maintenant", start, now),
            ("7 derniers jours", now - timedelta(days=7), now),
        ]
        styles = [
            ("datetime", lambda d: d),
            ("datetime naif", lambda d: d.replace(tzinfo=None)),
            ("timestamp", lambda d: int(d.timestamp())),
        ]
        failures: list[str] = []
        last_error = None
        for wname, w_from, w_to in windows:
            for sname, conv in styles:
                for call in ("nomme", "positionnel"):
                    f, t = conv(w_from), conv(w_to)
                    try:
                        if call == "nomme":
                            raw = self.mt5.history_deals_get(date_from=f, date_to=t)
                        else:
                            raw = self.mt5.history_deals_get(f, t)
                    except Exception as exc:
                        last_error = exc
                        failures.append(f"{wname}/{sname}/{call}: {exc}")
                        continue
                    if raw is None:
                        error = self.mt5.last_error()
                        code = error[0] if isinstance(error, (tuple, list)) and error else error
                        if code in (0, 1):
                            return []
                        last_error = error
                        failures.append(f"{wname}/{sname}/{call}: {error}")
                        continue
                    if failures:
                        logger.warning(
                            "history_deals_get OK avec %s/%s/%s apres %d echecs",
                            wname, sname, call, len(failures),
                        )
                    return list(raw)
        logger.error("history_deals_get : toutes les formes ont echoue : %s", " | ".join(failures))
        raise RuntimeError(f"history_deals_get a echoue : {last_error}")

    def _is_ours(self, deal) -> bool:
        magic = getattr(deal, "magic", None)
        if magic is None or int(magic) != self.magic:
            return False
        symbol = getattr(deal, "symbol", None)
        return symbol is None or str(symbol) == "" or str(symbol) == self.symbol

    def snapshot(self, now: datetime) -> LedgerView:
        """Etat du compte. Refuse de repondre si l'historique semble incomplet.

        Un terminal fraichement demarre peut n'avoir encore synchronise aucun
        deal : on croirait alors a un compte vierge (pas de repos, pas de
        drawdown, pas de deduplication). Si une position est ouverte, son deal
        d'entree DOIT figurer dans l'historique ; sinon on patiente puis on leve.
        """
        for attempt in range(self.sync_retries + 1):
            view, seen_positions = self._build(now)
            missing = [
                int(p.ticket) for p in view.own_positions if int(p.ticket) not in seen_positions
            ]
            if not missing:
                return view
            if attempt < self.sync_retries:
                logger.warning(
                    "Historique des deals incomplet (positions %s absentes) : nouvel essai",
                    missing,
                )
                _time.sleep(self.sync_delay)
        raise RuntimeError(
            f"historique des deals non synchronise : positions {missing} sans deal d'entree. "
            "Passage abandonne par prudence."
        )

    def _build(self, now: datetime) -> tuple[LedgerView, set[int]]:
        mt5 = self.mt5
        account = mt5.account_info()
        if account is None:
            raise RuntimeError("account_info() indisponible : terminal deconnecte ?")
        balance = float(account.balance)
        equity = float(account.equity)

        entry_in = constant(mt5, "DEAL_ENTRY_IN")
        entry_out = constant(mt5, "DEAL_ENTRY_OUT")
        entry_out_by = constant(mt5, "DEAL_ENTRY_OUT_BY")
        entry_inout = constant(mt5, "DEAL_ENTRY_INOUT")
        deal_buy = getattr(mt5, "DEAL_TYPE_BUY", 0)
        deal_sell = getattr(mt5, "DEAL_TYPE_SELL", 1)
        # Flux externes (depots, retraits, credit, bonus, corrections) : ils
        # changent le solde sans etre du trading. On les ignore pour le pic et le P&L.
        flow_types = {
            getattr(mt5, "DEAL_TYPE_BALANCE", 2),
            getattr(mt5, "DEAL_TYPE_CREDIT", 3),
            getattr(mt5, "DEAL_TYPE_CORRECTION", 5),
            getattr(mt5, "DEAL_TYPE_BONUS", 6),
        }

        def is_flow(deal) -> bool:
            dtype = getattr(deal, "type", None)
            return dtype is not None and int(dtype) in flow_types

        def pid_of(deal) -> int:
            return int(getattr(deal, "position_id", getattr(deal, "position", 0)) or 0)

        day_start = utc_day_start(now)
        window_start = now - timedelta(days=self.lookback_days)
        if self.track_since:
            window_start = max(window_start, parse_track_since(self.track_since))

        rows = []  # (time_utc, net, deal)
        for deal in self._fetch_deals(now):
            when = self.client.to_utc(int(getattr(deal, "time", 0)))
            if when < window_start:
                continue
            net = (
                float(getattr(deal, "profit", 0.0) or 0.0)
                + float(getattr(deal, "swap", 0.0) or 0.0)
                + float(getattr(deal, "commission", 0.0) or 0.0)
                + float(getattr(deal, "fee", 0.0) or 0.0)
            )
            rows.append((when, net, deal))
        rows.sort(key=lambda r: r[0])

        # --- pic de solde realise : on remonte le temps depuis le solde actuel.
        # Un depot ou retrait compte pour 0 : relativement a aujourd'hui, le
        # solde « comme si » il n'avait pas eu lieu, donc ni faux drawdown (retrait)
        # ni drawdown masque (depot).
        balances = []
        after = 0.0  # somme des deals de trading plus recents que celui examine
        for _when, net, deal in reversed(rows):
            balances.append(balance - after)  # solde APRES ce deal
            after += 0.0 if is_flow(deal) else net
        balances.append(balance - after)      # solde au debut de la fenetre
        balances.append(balance)
        peak = max(balances)
        drawdown = (peak - equity) / peak * 100.0 if peak > 0 else 0.0

        # --- jour courant : resultat du trading realise aujourd'hui + flottant
        today_all = sum(net for when, net, _ in rows if when >= day_start)
        today_trading = sum(
            net for when, net, deal in rows if when >= day_start and not is_flow(deal)
        )
        day_start_balance = balance - today_all
        day_pnl = today_trading + (equity - balance)
        day_pnl_pct = day_pnl / day_start_balance * 100.0 if day_start_balance > 0 else 0.0

        # --- nos propres trades. Une position est a nous si son deal d'ENTREE porte
        # notre magic ; ses deals de sortie sont retrouves par position_id, car une
        # cloture manuelle ou un stop-out peut avoir un magic different (0).
        own_pids: set[int] = set()
        comments: set[str] = set()
        entries_today = 0
        for when, _net, deal in rows:
            if not self._is_ours(deal) or is_flow(deal):
                continue
            if int(getattr(deal, "entry", -1)) != entry_in:
                continue
            own_pids.add(pid_of(deal))
            comment = str(getattr(deal, "comment", "") or "")
            if comment and when >= now - timedelta(days=3):
                comments.add(comment)
            if when >= day_start:
                entries_today += 1

        groups: dict[int, list] = {}
        seen_positions: set[int] = set()
        for when, net, deal in rows:
            pid = pid_of(deal)
            if pid:
                seen_positions.add(pid)
            if pid not in own_pids or is_flow(deal):
                continue
            dtype = getattr(deal, "type", None)
            if dtype is not None and int(dtype) not in (deal_buy, deal_sell):
                continue
            groups.setdefault(pid, []).append((when, net, deal))

        closed: list[OwnTrade] = []
        for pid, items in groups.items():
            outs = [
                it for it in items
                if int(getattr(it[2], "entry", -1)) in (entry_out, entry_out_by, entry_inout)
            ]
            if not outs:
                continue
            ins = [it for it in items if int(getattr(it[2], "entry", -1)) == entry_in]
            closed.append(
                OwnTrade(
                    position_id=pid,
                    opened=ins[0][0] if ins else None,
                    closed=max(it[0] for it in outs),
                    net=sum(it[1] for it in items),
                )
            )
        closed.sort(key=lambda t: t.closed)

        # Une sortie a break-even coute le spread/la commission : ce n'est pas une
        # « perte » au sens du repos et de la serie de pertes.
        tolerance = balance * self.loss_tolerance_pct / 100.0

        def is_loss(trade: OwnTrade) -> bool:
            return trade.net < -tolerance

        last = closed[-1] if closed else None
        streak = 0
        for trade in reversed(closed):
            if trade.closed < day_start or not is_loss(trade):
                break
            streak += 1

        own, foreign = self._positions()
        view = LedgerView(
            now=now,
            balance=balance,
            equity=equity,
            day_start=day_start,
            day_start_balance=day_start_balance,
            day_pnl=day_pnl,
            day_pnl_pct=day_pnl_pct,
            entries_today=entries_today,
            entry_comments=comments,
            last_close_time=last.closed if last else None,
            last_close_net=last.net if last else 0.0,
            last_close_loss=is_loss(last) if last else False,
            losses_in_row_today=streak,
            peak_balance=peak,
            drawdown_pct=max(0.0, drawdown),
            own_positions=own,
            own_opened=[self.client.to_utc(int(getattr(p, "time", 0))) for p in own],
            foreign_positions=foreign,
            deals_seen=len(rows),
        )
        return view, seen_positions

    def _positions(self) -> tuple[list, list]:
        raw = self._listify(self.mt5.positions_get(symbol=self.symbol), "positions_get")
        own = [p for p in raw if int(getattr(p, "magic", 0)) == self.magic]
        foreign = [p for p in raw if int(getattr(p, "magic", 0)) != self.magic]
        own.sort(key=lambda p: int(getattr(p, "time", 0)))  # la plus ancienne d'abord
        return own, foreign
