"""Metriques de performance d'une courbe d'equity et des trades."""

from __future__ import annotations

import math
from datetime import datetime

from .models import Trade
from .timeframes import bars_per_year


def drawdown_series(equity_values: list[float]) -> list[float]:
    out: list[float] = []
    peak = equity_values[0] if equity_values else 0.0
    for value in equity_values:
        peak = max(peak, value)
        if peak > 0:
            out.append((value - peak) / peak * 100.0)
        else:
            out.append(0.0)
    return out


def max_drawdown(equity_values: list[float]) -> tuple[float, float]:
    """Retourne (drawdown max en %, drawdown max en valeur absolue)."""
    if not equity_values:
        return 0.0, 0.0
    peak = equity_values[0]
    worst_pct = 0.0
    worst_abs = 0.0
    for value in equity_values:
        peak = max(peak, value)
        if peak > 0:
            pct = (peak - value) / peak * 100.0
            if pct > worst_pct:
                worst_pct = pct
                worst_abs = peak - value
    return worst_pct, worst_abs


def _std(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    return math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))


def _finite(value: float):
    return value if math.isfinite(value) else None


def compute_metrics(
    equity_curve: list[tuple[datetime, float]],
    trades: list[Trade],
    initial_balance: float,
    timeframe: str,
    start: datetime | None = None,
    end: datetime | None = None,
) -> dict:
    values = [value for _, value in equity_curve]
    final = values[-1] if values else initial_balance
    start = start or (equity_curve[0][0] if equity_curve else None)
    end = end or (equity_curve[-1][0] if equity_curve else None)

    net = final - initial_balance
    ret = net / initial_balance if initial_balance > 0 else 0.0

    years = 0.0
    if start and end and end > start:
        years = (end - start).total_seconds() / (365.25 * 24 * 3600)
    if years > 0 and final > 0 and initial_balance > 0:
        cagr = (final / initial_balance) ** (1.0 / years) - 1.0
    else:
        cagr = 0.0

    returns = [
        values[i] / values[i - 1] - 1.0
        for i in range(1, len(values))
        if values[i - 1] > 0
    ]
    periods = bars_per_year(timeframe)
    mean_ret = sum(returns) / len(returns) if returns else 0.0
    std_ret = _std(returns)
    downside = math.sqrt(
        sum(min(r, 0.0) ** 2 for r in returns) / len(returns)
    ) if returns else 0.0
    sharpe = mean_ret / std_ret * math.sqrt(periods) if std_ret > 0 else 0.0
    sortino = mean_ret / downside * math.sqrt(periods) if downside > 0 else 0.0

    dd_pct, dd_abs = max_drawdown(values)
    calmar = cagr * 100.0 / dd_pct if dd_pct > 0 else 0.0
    recovery = ret * 100.0 / dd_pct if dd_pct > 0 else 0.0

    nets = [t.net_pnl for t in trades]
    wins = [p for p in nets if p > 0]
    losses = [p for p in nets if p < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = gross_profit / gross_loss if gross_loss > 0 else (
        float("inf") if gross_profit > 0 else 0.0
    )

    count = len(nets)
    win_rate = len(wins) / count * 100.0 if count else 0.0
    avg_win = gross_profit / len(wins) if wins else 0.0
    avg_loss = -gross_loss / len(losses) if losses else 0.0
    payoff = avg_win / abs(avg_loss) if avg_loss != 0 else 0.0
    expectancy = sum(nets) / count if count else 0.0

    max_win_streak = max_loss_streak = cur_win = cur_loss = 0
    for pnl in nets:
        if pnl > 0:
            cur_win += 1
            cur_loss = 0
        elif pnl < 0:
            cur_loss += 1
            cur_win = 0
        else:
            cur_win = cur_loss = 0
        max_win_streak = max(max_win_streak, cur_win)
        max_loss_streak = max(max_loss_streak, cur_loss)

    durations = [t.duration.total_seconds() / 3600.0 for t in trades]

    return {
        "initial_balance": round(initial_balance, 2),
        "final_equity": round(final, 2),
        "net_profit": round(net, 2),
        "return_pct": round(ret * 100.0, 2),
        "cagr_pct": round(cagr * 100.0, 2),
        "max_drawdown_pct": round(dd_pct, 2),
        "max_drawdown_abs": round(dd_abs, 2),
        "sharpe": round(sharpe, 2),
        "sortino": round(sortino, 2),
        "calmar": round(calmar, 2),
        "recovery_factor": round(recovery, 2),
        "trades": count,
        "win_rate_pct": round(win_rate, 2),
        "profit_factor": _finite(round(profit_factor, 2)) if math.isfinite(profit_factor) else profit_factor,
        "expectancy": round(expectancy, 2),
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
        "payoff_ratio": round(payoff, 2),
        "gross_profit": round(gross_profit, 2),
        "gross_loss": round(-gross_loss, 2),
        "best_trade": round(max(nets), 2) if nets else 0.0,
        "worst_trade": round(min(nets), 2) if nets else 0.0,
        "max_win_streak": max_win_streak,
        "max_loss_streak": max_loss_streak,
        "avg_duration_hours": round(sum(durations) / len(durations), 2) if durations else 0.0,
        "years": round(years, 3),
        "_equity_values": values,
        "_drawdown_series": drawdown_series(values),
    }
