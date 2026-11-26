"""Paper trading : bougies closes en flux, execution simulee locale."""

from __future__ import annotations

import logging

from .backtest import build_session
from .config import Config
from .engine import FILL_CLOSE
from .feeds import build_feed
from .results import RunResult, build_result
from .strategies import create_strategy

logger = logging.getLogger(__name__)


def run_paper(cfg: Config) -> RunResult:
    strategy = create_strategy(cfg.strategy.name, cfg.strategy.params)
    session = build_session(cfg, strategy, fill_mode=FILL_CLOSE)

    feed = build_feed(cfg, cfg.backtest.warmup_bars)
    last_candle = None
    processed = 0
    interrupted = False

    try:
        history = feed.history()
        for candle in history:
            session.process(candle)
            last_candle = candle
        logger.info(
            "Warmup termine (%d bougies). Equity: %.2f %s",
            len(history),
            session.broker.equity,
            cfg.account.currency,
        )

        status_every = max(1, cfg.paper.status_every)
        for candle in feed.stream():
            session.process(candle)
            last_candle = candle
            processed += 1

            if processed % status_every == 0:
                snap = session.snapshot()
                position = snap.get("open_position")
                pos_txt = (
                    f"{position['direction']} {position['lots']} lots @ {position['entry']}"
                    if position
                    else "flat"
                )
                logger.info(
                    "[%s] %s | bougie #%d | equity %.2f | %s",
                    candle.time.strftime("%Y-%m-%d %H:%M"),
                    cfg.data.symbol,
                    processed,
                    snap["equity"],
                    pos_txt,
                )

            if cfg.paper.max_bars and processed >= cfg.paper.max_bars:
                logger.info("Limite de %d bougies atteinte.", cfg.paper.max_bars)
                break
    except KeyboardInterrupt:
        interrupted = True
        logger.warning("Interruption demandee, arret propre...")
    finally:
        feed.close()

    if last_candle is None:
        raise RuntimeError("Aucune bougie traitee")

    session.finish(last_candle)
    result = build_result(
        session,
        cfg,
        mode="paper",
        strategy_name=cfg.strategy.name,
        params=strategy.params,
    )
    if interrupted:
        logger.warning("Session paper interrompue apres %d bougies.", processed)
    else:
        logger.info("Session paper terminee (%d bougies en flux).", processed)
    return result
