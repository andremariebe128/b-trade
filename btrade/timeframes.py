"""Utilitaires de timeframes."""

from __future__ import annotations

from datetime import timedelta

TIMEFRAME_MINUTES: dict[str, int] = {
    "M1": 1,
    "M5": 5,
    "M15": 15,
    "M30": 30,
    "H1": 60,
    "H4": 240,
    "D1": 1440,
    "W1": 10080,
}

# Le forex est ouvert ~252 jours par an, 24h/24.
_TRADING_DAYS = 252
_MINUTES_PER_DAY = 24 * 60


def normalize_timeframe(timeframe: str) -> str:
    tf = timeframe.strip().upper()
    if tf not in TIMEFRAME_MINUTES:
        raise ValueError(
            f"Timeframe inconnu: {timeframe!r}. Valeurs: {', '.join(TIMEFRAME_MINUTES)}"
        )
    return tf


def timeframe_minutes(timeframe: str) -> int:
    return TIMEFRAME_MINUTES[normalize_timeframe(timeframe)]


def timeframe_delta(timeframe: str) -> timedelta:
    return timedelta(minutes=timeframe_minutes(timeframe))


def bars_per_year(timeframe: str) -> float:
    return _TRADING_DAYS * _MINUTES_PER_DAY / timeframe_minutes(timeframe)
