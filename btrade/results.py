"""Resultat d'execution commun au backtest et au paper trading."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime

from .metrics import compute_metrics
from .models import Trade


@dataclass
class RunResult:
    mode: str
    symbol: str
    timeframe: str
    strategy: str
    params: dict
    start: datetime
    end: datetime
    initial_balance: float
    final_equity: float
    equity_curve: list[tuple[datetime, float]]
    trades: list[Trade]
    metrics: dict
    config: dict = field(default_factory=dict)

    def clean_metrics(self) -> dict:
        return {k: v for k, v in self.metrics.items() if not k.startswith("_")}

    def as_dict(self) -> dict:
        def sanitize(value):
            if isinstance(value, float) and not math.isfinite(value):
                return None
            return value

        return {
            "mode": self.mode,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "strategy": self.strategy,
            "params": self.params,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "initial_balance": self.initial_balance,
            "final_equity": self.final_equity,
            "metrics": {k: sanitize(v) for k, v in self.clean_metrics().items()},
            "trades_count": len(self.trades),
        }


def build_result(session, cfg, mode: str, strategy_name: str, params: dict) -> RunResult:
    equity_curve = session.equity_curve
    start = equity_curve[0][0] if equity_curve else datetime.min
    end = equity_curve[-1][0] if equity_curve else datetime.min
    metrics = compute_metrics(
        equity_curve,
        session.broker.trades,
        session.broker.initial_balance,
        cfg.data.timeframe,
        start,
        end,
    )
    return RunResult(
        mode=mode,
        symbol=cfg.data.symbol,
        timeframe=cfg.data.timeframe,
        strategy=strategy_name,
        params=dict(params),
        start=start,
        end=end,
        initial_balance=session.broker.initial_balance,
        final_equity=session.broker.equity,
        equity_curve=equity_curve,
        trades=list(session.broker.trades),
        metrics=metrics,
        config=cfg.to_dict(),
    )
