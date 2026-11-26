"""Analyse du rendement journalier sur donnees MT5 reelles.

Rejoue la configuration donnee sur l'historique M15 disponible dans le
terminal MetaTrader 5, puis agrege l'equity par jour pour montrer la
distribution des rendements quotidiens (moyenne, mediane, quartiles,
pire et meilleur jour, part de journees positives).

Usage :
    python scripts/analyse_journaliere.py configs/live_10usd.toml
    python scripts/analyse_journaliere.py configs/live_1000usd.toml --bars 60000
"""

from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from btrade.backtest import run_backtest  # noqa: E402
from btrade.config import load_config  # noqa: E402


def quantile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    pos = (len(ordered) - 1) * q
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def main() -> int:
    parser = argparse.ArgumentParser(description="Rendement journalier sur donnees MT5")
    parser.add_argument("config")
    parser.add_argument("--bars", type=int, default=60000, help="bougies M15 a charger")
    args = parser.parse_args()

    cfg = load_config(args.config)
    cfg.data.provider = "mt5"
    cfg.data.bars = args.bars
    cfg.mt5.dry_run = True

    result = run_backtest(cfg)

    by_day: dict = {}
    for moment, equity in result.equity_curve:
        by_day[moment.date()] = equity

    days = sorted(by_day)
    returns = [
        (by_day[days[i]] / by_day[days[i - 1]] - 1.0) * 100.0
        for i in range(1, len(days))
        if by_day[days[i - 1]] > 0
    ]

    start_equity = result.equity_curve[0][1] if result.equity_curve else cfg.account.initial_balance
    total = (result.final_equity / start_equity - 1.0) * 100.0 if start_equity else 0.0
    positives = sum(1 for r in returns if r > 0)
    flats = sum(1 for r in returns if r == 0)

    print()
    print("=" * 74)
    print(f" {Path(args.config).name} | {result.symbol} {result.timeframe} | {result.strategy}")
    print(f" {days[0]} -> {days[-1]} | {len(days)} jours de bourse | {len(result.trades)} trades")
    print("=" * 74)
    print(f" capital initial          : {start_equity:,.2f} {cfg.account.currency}")
    print(f" capital final            : {result.final_equity:,.2f} {cfg.account.currency}")
    print(f" rendement total          : {total:+.2f} %")
    print(f" drawdown max             : {result.metrics.get('max_drawdown_pct', 0):.2f} %")
    print()
    print(" RENDEMENT JOURNALIER (en % du capital)")
    print(f"  moyenne                : {statistics.mean(returns):+.3f} %")
    print(f"  mediane                : {statistics.median(returns):+.3f} %")
    print(f"  ecart-type             : {statistics.pstdev(returns):.3f} %")
    print(f"  10e centile            : {quantile(returns, 0.10):+.3f} %")
    print(f"  25e centile            : {quantile(returns, 0.25):+.3f} %")
    print(f"  75e centile            : {quantile(returns, 0.75):+.3f} %")
    print(f"  90e centile            : {quantile(returns, 0.90):+.3f} %")
    print(f"  pire journee           : {min(returns):+.3f} %")
    print(f"  meilleure journee      : {max(returns):+.3f} %")
    print(f"  journees positives     : {positives / len(returns) * 100:.1f} %")
    print(f"  journees sans trade    : {flats / len(returns) * 100:.1f} %")
    print(f"  pire serie de pertes   : {_worst_streak(returns)} jours")
    print("=" * 74)
    print()
    return 0


def _worst_streak(returns: list[float]) -> int:
    worst = current = 0
    for value in returns:
        if value < 0:
            current += 1
            worst = max(worst, current)
        else:
            current = 0
    return worst


if __name__ == "__main__":
    raise SystemExit(main())
