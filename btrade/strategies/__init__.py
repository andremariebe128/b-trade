"""Strategies de trading."""

from .base import BarContext, Strategy
from .registry import STRATEGIES, available_strategies, create_strategy

__all__ = [
    "BarContext",
    "Strategy",
    "STRATEGIES",
    "available_strategies",
    "create_strategy",
]
