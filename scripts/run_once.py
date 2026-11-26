"""Un seul passage du bot : adapte a un declenchement periodique (cron).

Contrairement a `btrade mt5 run`, ce script ne reste pas en attente : il
charge le warmup, traite la derniere bougie close, gere la position existante
(adoptee par son magic), puis s'arrete. La position reste chez le broker,
protegee par son SL/TP, jusqu'au prochain passage.

Usage :
    python -u scripts/run_once.py configs/live_1000usd.toml
    python -u scripts/run_once.py configs/live_1000usd.toml --dry-run

C'est le mode utilise par le workflow GitHub Actions (toutes les 15 minutes).
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from btrade.cli import setup_logging  # noqa: E402
from btrade.config import load_config  # noqa: E402
from btrade.feeds import MT5Feed  # noqa: E402
from btrade.live import build_live_session  # noqa: E402
from btrade.mt5_client import MT5Client  # noqa: E402
from btrade.strategies import create_strategy  # noqa: E402
from btrade.timeframes import normalize_timeframe  # noqa: E402

logger = logging.getLogger("btrade.run_once")


def main() -> int:
    parser = argparse.ArgumentParser(description="Un passage du bot B_Trade sur MT5")
    parser.add_argument("config", help="fichier TOML")
    parser.add_argument("--dry-run", action="store_true", help="aucun ordre envoye")
    args = parser.parse_args()

    setup_logging()
    cfg = load_config(args.config)
    cfg.data.timeframe = normalize_timeframe(cfg.data.timeframe)
    cfg.validate()

    dry_run = True if args.dry_run else cfg.mt5.dry_run
    client = MT5Client(cfg.mt5, cfg.data.symbol, require_demo=cfg.mt5.demo_only)
    if not dry_run:
        client.check_trading_ready()

    logger.info(
        "Passage unique | compte %s | balance %.2f | equity %.2f | symbole %s",
        getattr(client.account, "login", "?"),
        float(getattr(client.account, "balance", 0.0)),
        float(getattr(client.account, "equity", 0.0)),
        cfg.data.symbol,
    )

    strategy = create_strategy(cfg.strategy.name, cfg.strategy.params)
    session, broker = build_live_session(cfg, client, strategy, dry_run=dry_run)

    # warmup + 1 : la derniere bougie close est traitee comme bougie de trade
    # (index > warmup_bars), sans etre comptee deux fois dans les indicateurs.
    feed = MT5Feed(
        cfg.data.symbol,
        cfg.data.timeframe,
        cfg.backtest.warmup_bars + 1,
        cfg.mt5.poll_seconds,
        client=client,
    )

    try:
        candles = feed.history()
        if not candles:
            logger.warning("Aucune bougie MT5 disponible (marche ferme ?).")
            return 0
        for candle in candles:
            session.process(candle)
        session.finish(candles[-1])
    finally:
        feed.close()
        client.shutdown()

    closed = len(broker.trades)
    logger.info(
        "Passage termine | bougie %s | equity %.2f | %d cloture(s) | %s",
        candles[-1].time.strftime("%Y-%m-%d %H:%M"),
        broker.equity,
        closed,
        _position_text(broker),
    )
    for trade in broker.trades:
        logger.info(
            "  %s %s %.2f lots | %.5f -> %.5f | %+.2f USD | %s",
            trade.direction.label,
            trade.symbol,
            trade.lots,
            trade.entry_price,
            trade.exit_price,
            trade.net_pnl,
            trade.reason_out,
        )
    return 0


def _position_text(broker) -> str:
    pos = broker.position
    if pos is None:
        return "flat"
    return f"{pos.direction.label} {pos.lots:.2f} lots @ {pos.entry_price:.5f} (ticket {pos.id})"


if __name__ == "__main__":
    raise SystemExit(main())
