"""Registre des strategies disponibles."""

from __future__ import annotations

from typing import Any

from .base import Strategy
from .bollinger import BollingerStrategy
from .donchian import DonchianStrategy
from .ema_cross import EmaCrossStrategy
from .macd import MacdStrategy
from .rsi_reversion import RsiReversionStrategy
from .sma_cross import SmaCrossStrategy

STRATEGIES: dict[str, type[Strategy]] = {
    cls.name: cls
    for cls in (
        SmaCrossStrategy,
        EmaCrossStrategy,
        RsiReversionStrategy,
        BollingerStrategy,
        DonchianStrategy,
        MacdStrategy,
    )
}


def create_strategy(name: str, params: dict[str, Any] | None = None) -> Strategy:
    key = name.strip().lower()
    if key not in STRATEGIES:
        raise ValueError(
            f"Strategie inconnue: {name!r}. Disponibles: {', '.join(sorted(STRATEGIES))}"
        )
    return STRATEGIES[key](**(params or {}))


def available_strategies() -> list[type[Strategy]]:
    return [STRATEGIES[k] for k in sorted(STRATEGIES)]
