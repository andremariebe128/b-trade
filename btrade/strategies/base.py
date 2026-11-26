"""Base commune aux strategies."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, ClassVar

from ..models import Candle, Direction, Instrument, Signal


@dataclass(frozen=True, slots=True)
class BarContext:
    candle: Candle
    position: Direction | None
    equity: float
    index: int
    instrument: Instrument


class Strategy(ABC):
    """Strategie evenementielle.

    `on_bar` est appelee a chaque bougie close. Elle retourne :
      - None : aucune action
      - Signal(0) : fermer la position courante
      - Signal(1/-1) : viser une position longue/courte

    Le helper `_resolve` ne renvoie un signal que lorsque la cible change,
    qu'une position doit etre (re)ouverte apres un stop, ou qu'une position
    opposee doit etre retournee. Le moteur applique le signal a l'ouverture
    de la bougie suivante (backtest) ou immediatement (paper).
    """

    name: ClassVar[str] = "base"
    description: ClassVar[str] = ""
    default_params: ClassVar[dict[str, Any]] = {}

    def __init__(self, **params: Any) -> None:
        unknown = set(params) - set(self.default_params)
        if unknown:
            raise ValueError(
                f"Parametres inconnus pour la strategie {self.name}: {sorted(unknown)}"
            )
        self.params: dict[str, Any] = {**self.default_params, **params}
        self._target = 0

    @property
    def target(self) -> int:
        """Direction visee a l'issue de la derniere bougie (-1, 0 ou 1)."""
        return self._target

    @abstractmethod
    def on_bar(self, ctx: BarContext) -> Signal | None:
        """Retourne un signal ou None."""

    def _resolve(
        self,
        ctx: BarContext,
        target: int,
        reason: str,
        stop_loss: float | None = None,
        take_profit: float | None = None,
    ) -> Signal | None:
        changed = target != self._target
        self._target = target

        if target != 0 and ctx.position is None:
            return Signal(target, reason, stop_loss, take_profit)
        if target != 0 and ctx.position is not None and ctx.position.sign != target:
            return Signal(target, reason, stop_loss, take_profit)
        if target == 0 and ctx.position is not None:
            return Signal(0, reason)
        if changed:
            return Signal(target, reason, stop_loss, take_profit)
        return None

    def info(self) -> dict[str, Any]:
        return {"name": self.name, "params": dict(self.params)}


def _period(value: Any, key: str, minimum: int = 1) -> int:
    try:
        period = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} doit etre un entier: {value!r}") from exc
    if period < minimum:
        raise ValueError(f"{key} doit etre >= {minimum}")
    return period


def _positive(value: Any, key: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} doit etre un nombre: {value!r}") from exc
    if number <= 0:
        raise ValueError(f"{key} doit etre > 0")
    return number
