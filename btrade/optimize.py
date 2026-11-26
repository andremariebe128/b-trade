"""Optimisation de parametres par recherche sur grille."""

from __future__ import annotations

import itertools
import logging
from dataclasses import dataclass

from .backtest import run_backtest
from .config import Config
from .data import load_candles
from .models import Candle
from .results import RunResult

logger = logging.getLogger(__name__)


@dataclass
class OptimizationEntry:
    params: dict
    metrics: dict
    result: RunResult


def grid_search(
    cfg: Config,
    candles: list[Candle] | None = None,
    top: int = 10,
) -> list[OptimizationEntry]:
    grid = cfg.optimize.grid
    if not grid:
        raise ValueError(
            "Aucune grille definie. Renseignez [optimize.grid] dans la configuration."
        )

    objective = cfg.optimize.objective
    if candles is None:
        candles = load_candles(cfg)

    keys = list(grid.keys())
    combos = list(itertools.product(*(grid[k] for k in keys)))
    logger.info(
        "Optimisation: %d combinaisons, objectif=%s, trades min=%d",
        len(combos),
        objective,
        cfg.optimize.min_trades,
    )

    entries: list[OptimizationEntry] = []
    engine_logger = logging.getLogger("btrade.engine")
    backtest_logger = logging.getLogger("btrade.backtest")
    previous_engine_level = engine_logger.level
    previous_backtest_level = backtest_logger.level
    engine_logger.setLevel(logging.ERROR)
    backtest_logger.setLevel(logging.ERROR)
    try:
        for index, combo in enumerate(combos, start=1):
            params = {**cfg.strategy.params, **dict(zip(keys, combo))}
            try:
                result = run_backtest(
                    cfg, candles=candles, strategy_params=params
                )
            except ValueError as exc:
                logger.warning("Combinaison ignoree %s: %s", params, exc)
                continue

            metrics = result.clean_metrics()
            score = metrics.get(objective)
            if score is None:
                continue
            if cfg.optimize.min_trades and metrics.get("trades", 0) < cfg.optimize.min_trades:
                continue
            entries.append(OptimizationEntry(params=params, metrics=metrics, result=result))

            if index % 10 == 0 or index == len(combos):
                logger.info("  %d/%d combinaisons evaluees", index, len(combos))
    finally:
        engine_logger.setLevel(previous_engine_level)
        backtest_logger.setLevel(previous_backtest_level)

    entries.sort(
        key=lambda e: (e.metrics.get(objective) is not None, e.metrics.get(objective) or float("-inf")),
        reverse=True,
    )
    return entries[:top]
