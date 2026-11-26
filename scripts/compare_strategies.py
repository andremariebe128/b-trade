"""Compare les strategies disponibles sur les donnees MT5 reelles.

Chaque strategie est rejouee avec ses parametres par defaut sur le meme
historique M15, avec les couts reels du compte (spread 0,8 pip) et la meme
gestion du risque. Le coupe-circuit est desactive pour mesurer la strategie
brute, pas la protection.

Usage :
    python scripts/compare_strategies.py configs/live_1000usd.toml
    python scripts/compare_strategies.py configs/live_1000usd.toml --bars 60000
"""

from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from btrade.backtest import run_backtest  # noqa: E402
from btrade.config import load_config  # noqa: E402
from btrade.strategies.registry import available_strategies  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Comparaison des strategies sur donnees MT5")
    parser.add_argument("config")
    parser.add_argument("--bars", type=int, default=60000, help="bougies M15 a charger")
    args = parser.parse_args()

    base = load_config(args.config)
    base.data.provider = "mt5"
    base.data.bars = args.bars
    base.mt5.dry_run = True
    base.risk.max_drawdown_pct = 0.0

    start = base.account.initial_balance
    rows = []

    for cls in available_strategies():
        cfg = load_config(args.config)
        cfg.data.provider = "mt5"
        cfg.data.bars = args.bars
        cfg.mt5.dry_run = True
        cfg.risk.max_drawdown_pct = 0.0
        cfg.strategy.name = cls.name
        cfg.strategy.params = {}

        result = run_backtest(cfg)
        pnls = [t.net_pnl for t in result.trades]
        wins = sum(1 for p in pnls if p > 0)
        rows.append(
            {
                "strategie": cls.name,
                "trades": len(result.trades),
                "final": result.final_equity,
                "rendement": (result.final_equity / start - 1.0) * 100.0,
                "dd": result.metrics.get("max_drawdown_pct", 0.0),
                "gagnants": (wins / len(pnls) * 100.0) if pnls else 0.0,
                "pnl_trade": statistics.mean(pnls) if pnls else 0.0,
            }
        )

    rows.sort(key=lambda r: r["rendement"], reverse=True)

    print()
    print("=" * 92)
    print(f" Comparaison des strategies | {args.bars} bougies M15 | capital {start:,.2f} | coupe-circuit off")
    print("=" * 92)
    print(f" {'strategie':<14}{'trades':>7}{'final':>11}{'rendement':>12}{'DD max':>9}{'gagnants':>10}{'PnL/trade':>11}")
    print("-" * 92)
    for r in rows:
        print(
            f" {r['strategie']:<14}{r['trades']:>7}{r['final']:>11,.2f}"
            f"{r['rendement']:>11.2f}%{r['dd']:>8.2f}%{r['gagnants']:>9.1f}%{r['pnl_trade']:>11.3f}"
        )
    print("=" * 92)
    print(" Rappel : un resultat positif sur cet historique n'est pas une garantie.")
    print(" Seul un walk-forward (optimisation sur une fenetre, test sur la suivante)")
    print(" permet de distinguer un edge reel d'un surapprentissage.")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
