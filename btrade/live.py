"""Trading en direct sur un compte de demonstration (MetaTrader 5 ou OANDA).

La boucle est commune aux deux courtiers : seule la construction du broker et
du flux de bougies change. Les ordres sont envoyes au broker, les stops et
take profits restent proteges cote serveur.
"""

from __future__ import annotations

import logging
from typing import Callable

from .config import Config
from .engine import FILL_CLOSE, Session, SessionSettings
from .feeds import Feed, MT5Feed, OandaFeed
from .mt5_broker import MT5Broker
from .mt5_client import MT5Client
from .oanda import OandaBroker, OandaClient
from .results import RunResult, build_result
from .risk import RiskManager
from .strategies import create_strategy

logger = logging.getLogger(__name__)

StatusCallback = Callable[[dict], None]


def _log_mt5_account(client: MT5Client, dry_run: bool) -> None:
    ai = client.account
    mode = "DRY-RUN (aucun ordre envoye)" if dry_run else "DEMO (ordres reels)"
    logger.info("=" * 78)
    logger.info("B_Trade sur MetaTrader 5 — mode %s", mode)
    logger.info(
        "Compte %s | %s | %s | levier 1:%s",
        getattr(ai, "login", "?"),
        getattr(ai, "server", "?"),
        getattr(ai, "currency", "?"),
        getattr(ai, "leverage", "?"),
    )
    logger.info(
        "Balance %.2f | equity %.2f | marge libre %.2f",
        float(getattr(ai, "balance", 0.0)),
        float(getattr(ai, "equity", 0.0)),
        float(getattr(ai, "margin_free", 0.0)),
    )
    info = client.symbol_info
    logger.info(
        "Symbole %s | digits %s | contrat %s | lot min %s (pas %s) | stops level %s",
        client.symbol,
        getattr(info, "digits", "?"),
        getattr(info, "trade_contract_size", "?"),
        getattr(info, "volume_min", "?"),
        getattr(info, "volume_step", "?"),
        getattr(info, "trade_stops_level", "?"),
    )
    logger.info("Fuseau serveur : UTC%+g", client.server_utc_offset)
    logger.info("=" * 78)


def _log_oanda_account(client: OandaClient, broker: OandaBroker, dry_run: bool) -> None:
    mode = "DRY-RUN (aucun ordre envoye)" if dry_run else "PRACTICE (ordres reels)"
    logger.info("=" * 78)
    logger.info("B_Trade sur OANDA v20 — mode %s", mode)
    logger.info(
        "Compte %s | %s | %s | levier 1:%s",
        client.account_id,
        "practice" if client.is_demo else "LIVE",
        client.currency,
        client.leverage,
    )
    logger.info(
        "Balance %.2f | equity %.2f | marge libre %.2f",
        broker.balance,
        broker.equity,
        client.margin_free,
    )
    instrument = broker.instrument
    logger.info(
        "Instrument %s | digits %s | contrat %s | lot min %s (pas %s) | spread %.1f pips",
        instrument.symbol,
        instrument.digits,
        instrument.contract_size,
        instrument.min_lot,
        instrument.lot_step,
        broker.spread_pips,
    )
    logger.info("=" * 78)


def _build_session(cfg: Config, broker, strategy) -> Session:
    risk = RiskManager(cfg.risk, broker.instrument, broker.leverage)
    settings = SessionSettings(
        fill_mode=FILL_CLOSE,
        warmup_bars=cfg.backtest.warmup_bars,
        close_at_end=False,  # on laisse la position protegee par son SL/TP
        max_drawdown_pct=cfg.risk.max_drawdown_pct,
        trailing_stop_pips=cfg.risk.trailing_stop_pips,
        trailing_start_pips=cfg.risk.trailing_start_pips,
        max_spread_pips=cfg.risk.max_spread_pips,
        account_currency=broker.currency,
        conversions=cfg.account.conversion,
    )
    return Session(
        instrument=broker.instrument,
        strategy=strategy,
        broker=broker,
        risk=risk,
        settings=settings,
    )


def build_live_session(
    cfg: Config,
    client: MT5Client,
    strategy,
    *,
    dry_run: bool,
) -> tuple[Session, MT5Broker]:
    """Construit une session MetaTrader 5 (compatibilite scripts/run_once.py)."""
    broker = MT5Broker(
        client,
        cfg.account,
        magic=cfg.mt5.magic,
        deviation=cfg.mt5.deviation,
        dry_run=dry_run,
    )
    return _build_session(cfg, broker, strategy), broker


def build_oanda_session(
    cfg: Config,
    client: OandaClient,
    strategy,
    *,
    dry_run: bool,
) -> tuple[Session, OandaBroker]:
    broker = OandaBroker(client, cfg.account, dry_run=dry_run)
    return _build_session(cfg, broker, strategy), broker


def _position_text(broker) -> str:
    pos = broker.position
    if pos is None:
        return "flat"
    return (
        f"{pos.direction.label} {pos.lots:.5f} lots @ {pos.entry_price:.5f} "
        f"(trade {pos.id})"
    )


def _notify(callback: StatusCallback | None, **values) -> None:
    if callback is None:
        return
    try:
        callback(values)
    except Exception:  # pragma: no cover - un callback ne doit pas casser le bot
        logger.debug("Callback de statut en erreur", exc_info=True)


def _run_stream(
    cfg: Config,
    broker,
    feed: Feed,
    strategy,
    *,
    dry_run: bool,
    mode: str,
    status: StatusCallback | None = None,
) -> RunResult:
    session = _build_session(cfg, broker, strategy)
    processed = 0
    interrupted = False
    last_candle = None
    status_every = max(1, cfg.paper.status_every)

    try:
        for candle in feed.history():
            session.process(candle)
            last_candle = candle
        logger.info(
            "Warmup termine (%d bougies). Equity %.2f %s. En attente de bougies closes...",
            len(feed.history()),
            broker.equity,
            broker.currency,
        )
        _notify(
            status,
            status="running",
            phase="stream",
            equity=round(broker.equity, 2),
            position=_position_text(broker),
            cycles=0,
        )

        for candle in feed.stream():
            session.process(candle)
            last_candle = candle
            processed += 1

            if processed % status_every == 0:
                logger.info(
                    "[%s] %s | %s | equity %.2f | spread %.1f pips | %s",
                    candle.time.strftime("%Y-%m-%d %H:%M"),
                    cfg.data.symbol,
                    cfg.data.timeframe,
                    broker.equity,
                    broker.spread_pips,
                    _position_text(broker),
                )

            _notify(
                status,
                status="halted" if session.halted else "running",
                phase="stream",
                last_candle=candle.time.isoformat(),
                equity=round(broker.equity, 2),
                position=_position_text(broker),
                cycles=processed,
            )

            if session.halted:
                logger.warning("Trading arrete par le controle de drawdown.")
                break
            if cfg.paper.max_bars and processed >= cfg.paper.max_bars:
                logger.info("Limite de %d bougies atteinte.", cfg.paper.max_bars)
                break
    except KeyboardInterrupt:
        interrupted = True
        logger.warning("Interruption demandee, arret propre (position conservee).")
    finally:
        feed.close()

    if last_candle is None:
        raise RuntimeError("Aucune bougie traitee")

    session.finish(last_candle)
    result = build_result(
        session,
        cfg,
        mode=mode,
        strategy_name=cfg.strategy.name,
        params=strategy.params,
    )
    if interrupted:
        logger.warning("Session live interrompue apres %d bougies.", processed)
    else:
        logger.info("Session live terminee (%d bougies en flux).", processed)
    return result


def _run_live_mt5(
    cfg: Config,
    *,
    dry_run: bool | None = None,
    status: StatusCallback | None = None,
) -> RunResult:
    dry_run = cfg.mt5.dry_run if dry_run is None else bool(dry_run)
    client = MT5Client(cfg.mt5, cfg.data.symbol, require_demo=cfg.mt5.demo_only)
    try:
        if not dry_run:
            client.check_trading_ready()
        _log_mt5_account(client, dry_run)

        strategy = create_strategy(cfg.strategy.name, cfg.strategy.params)
        broker = MT5Broker(
            client,
            cfg.account,
            magic=cfg.mt5.magic,
            deviation=cfg.mt5.deviation,
            dry_run=dry_run,
        )
        feed = MT5Feed(
            cfg.data.symbol,
            cfg.data.timeframe,
            cfg.backtest.warmup_bars,
            cfg.mt5.poll_seconds,
            client=client,
        )
        return _run_stream(
            cfg,
            broker,
            feed,
            strategy,
            dry_run=dry_run,
            mode="live_dry_run" if dry_run else "live_demo",
            status=status,
        )
    finally:
        client.shutdown()


def _run_live_oanda(
    cfg: Config,
    *,
    dry_run: bool | None = None,
    status: StatusCallback | None = None,
) -> RunResult:
    dry_run = cfg.oanda.dry_run if dry_run is None else bool(dry_run)
    client = OandaClient(cfg.oanda, cfg.data.symbol, require_demo=cfg.oanda.demo_only)
    try:
        strategy = create_strategy(cfg.strategy.name, cfg.strategy.params)
        broker = OandaBroker(client, cfg.account, dry_run=dry_run)
        _log_oanda_account(client, broker, dry_run)
        feed = OandaFeed(
            cfg.data.symbol,
            cfg.data.timeframe,
            cfg.backtest.warmup_bars,
            cfg.paper.poll_seconds,
            client=client,
        )
        return _run_stream(
            cfg,
            broker,
            feed,
            strategy,
            dry_run=dry_run,
            mode="live_dry_run" if dry_run else "live_demo",
            status=status,
        )
    finally:
        client.shutdown()


def run_live(
    cfg: Config,
    *,
    dry_run: bool | None = None,
    status: StatusCallback | None = None,
) -> RunResult:
    provider = (cfg.data.provider or "").lower()
    if provider == "oanda":
        return _run_live_oanda(cfg, dry_run=dry_run, status=status)
    return _run_live_mt5(cfg, dry_run=dry_run, status=status)
