"""Un passage « multi-agents » du bot, concu pour le cron GitHub Actions.

Contrairement a ``run_once.py`` (qui rejoue la strategie et rouvre une position
des qu'on est a plat), ce script confie la decision a des sous-agents qui
relisent tout l'etat chez le broker : un passage retarde, rate ou rejoue ne
peut ni dupliquer une position ni oublier une protection.

Usage :
    python -u scripts/agent_once.py configs/live_1000usd.toml
    python -u scripts/agent_once.py configs/live_1000usd.toml --dry-run

Codes de sortie : 0 passage correct (meme sans action), 1 echec apres toutes les
tentatives ou ordre refuse, 2 configuration / compte invalide (pas de nouvelle
tentative).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from btrade.agents import RunReport, Supervisor  # noqa: E402
from btrade.cli import setup_logging  # noqa: E402
from btrade.config import Config, load_config  # noqa: E402
from btrade.mt5_client import MT5Client, MT5NotDemoError  # noqa: E402
from btrade.timeframes import normalize_timeframe  # noqa: E402

logger = logging.getLogger("btrade.agent_once")


def write_summary(text: str) -> None:
    """Ecrit dans le resume du job GitHub (visible dans l'onglet Actions)."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    except OSError:  # pragma: no cover - le resume est facultatif
        logger.debug("Impossible d'ecrire le resume GitHub", exc_info=True)


def one_attempt(cfg: Config, dry_run: bool) -> RunReport:
    client = MT5Client(cfg.mt5, cfg.data.symbol, require_demo=cfg.mt5.demo_only)
    try:
        if not dry_run:
            client.check_trading_ready()
        return Supervisor(cfg, client, dry_run=dry_run).run()
    finally:
        client.shutdown()


def main() -> int:
    parser = argparse.ArgumentParser(description="Un passage multi-agents de B_Trade sur MT5")
    parser.add_argument("config", help="fichier TOML")
    parser.add_argument("--dry-run", action="store_true", help="aucun ordre envoye")
    args = parser.parse_args()

    setup_logging()
    try:
        cfg = load_config(args.config)
        cfg.data.timeframe = normalize_timeframe(cfg.data.timeframe)
        cfg.validate()
    except (OSError, ValueError, TypeError) as exc:
        print(f"::error::Configuration invalide : {exc}")
        return 2

    env_dry = os.environ.get("BTRADE_DRY_RUN", "").strip().lower() in {"1", "true", "yes"}
    dry_run = args.dry_run or env_dry or cfg.mt5.dry_run

    last_error = ""
    for attempt in range(1, cfg.agents.attempts + 1):
        try:
            report = one_attempt(cfg, dry_run)
        except MT5NotDemoError as exc:
            print(f"::error::Compte refuse : {exc}")
            write_summary(f"### B_Trade\n**Compte refuse** : {exc}\n")
            return 2
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            logger.exception("Tentative %d/%d en echec", attempt, cfg.agents.attempts)
            if attempt < cfg.agents.attempts:
                time.sleep(cfg.agents.retry_delay_seconds)
            continue

        write_summary(report.markdown())
        if report.halted:
            print("::warning::DRAWDOWN MAX atteint : trading arrete (voir agents.track_since)")
        if not report.ok:
            print("::error::Au moins un ordre a echoue (voir les actions du passage)")
            return 1
        logger.info("Passage termine.")
        return 0

    print(f"::error::Passage impossible apres {cfg.agents.attempts} tentatives : {last_error}")
    write_summary(f"### B_Trade\n**Echec** apres {cfg.agents.attempts} tentatives : `{last_error}`\n")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
