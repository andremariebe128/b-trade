"""B_Trade - bot de trading Forex (backtest, paper trading, donnees MT5)."""

from __future__ import annotations

__version__ = "1.0.0"

from .config import Config, load_config
from .models import Candle, Direction, Instrument, Position, Signal, Trade

__all__ = [
    "__version__",
    "Config",
    "load_config",
    "Candle",
    "Direction",
    "Instrument",
    "Position",
    "Signal",
    "Trade",
]
