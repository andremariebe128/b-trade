"""Agent Signal : la strategie donne-t-elle un signal *frais* ?

La strategie d'origine raisonne par etat (« je veux etre long tant que SMA20 >
SMA50 ») et rouvre donc une position a chaque passage ou elle est a plat. Avec
un cron qui demarre a froid, cela donnerait une entree au hasard au premier
passage, puis une re-entree immediate apres chaque stop.

Cet agent rejoue la strategie sur l'historique et mesure *depuis combien de
bougies* la direction visee a change. En mode ``fresh`` on n'entre que sur un
changement recent (un passage rate reste tolere grace a ``fresh_window_bars``) ;
les sorties, elles, se decident sur l'etat courant pour ne jamais rester pris.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from ..config import AgentsConfig
from ..models import Candle, Direction, Instrument, Signal
from ..strategies.base import BarContext, Strategy


@dataclass
class SignalView:
    target: int                       # direction visee a la derniere bougie (-1/0/1)
    bars_since_change: int | None     # 0 = changement sur la derniere bougie
    change_time: datetime | None      # ouverture de la bougie ou la direction a change
    fresh: bool
    stop_loss: float | None
    take_profit: float | None
    reason: str
    exit_needed: bool                 # la position tenue n'est plus alignee
    entry: Signal | None              # signal d'entree autorise (None = pas d'entree)
    note: str

    @property
    def direction(self) -> Direction | None:
        return Direction(self.target) if self.target else None


class SignalAgent:
    def __init__(
        self,
        strategy_factory: Callable[[], Strategy],
        cfg: AgentsConfig,
        instrument: Instrument,
    ) -> None:
        self.factory = strategy_factory
        self.cfg = cfg
        self.instrument = instrument

    def evaluate(self, candles: list[Candle], held: Direction | None) -> SignalView:
        strategy = self.factory()
        last_change: int | None = None
        last_signal: Signal | None = None

        for i, candle in enumerate(candles):
            before = strategy.target
            ctx = BarContext(
                candle=candle,
                position=None,          # on mesure l'etat de la strategie, pas la position
                equity=0.0,
                index=i + 1,
                instrument=self.instrument,
            )
            last_signal = strategy.on_bar(ctx)
            if strategy.target != before:
                last_change = i

        target = strategy.target
        n = len(candles)
        since = (n - 1 - last_change) if last_change is not None else None
        fresh = since is not None and since < self.cfg.fresh_window_bars

        exit_needed = held is not None and target != held.sign

        entry: Signal | None = None
        note = ""
        if target == 0:
            note = "strategie a plat"
        elif held is not None and held.sign == target:
            note = "position deja alignee avec la strategie"
        elif self.cfg.entry_mode == "trend":
            entry = self._entry(target, last_signal)
            note = "mode trend : entree sur l'etat courant"
        elif fresh:
            entry = self._entry(target, last_signal)
            note = f"signal frais (change il y a {since} bougie(s))"
        else:
            age = "jamais" if since is None else f"il y a {since} bougies"
            note = f"signal ancien (dernier changement {age}) : on attend un nouveau croisement"

        return SignalView(
            target=target,
            bars_since_change=since,
            change_time=candles[last_change].time if last_change is not None else None,
            fresh=fresh,
            stop_loss=getattr(last_signal, "stop_loss", None),
            take_profit=getattr(last_signal, "take_profit", None),
            reason=getattr(last_signal, "reason", "") or "",
            exit_needed=exit_needed,
            entry=entry,
            note=note,
        )

    @staticmethod
    def _entry(target: int, last_signal: Signal | None) -> Signal:
        if last_signal is not None and last_signal.direction == target:
            return last_signal
        return Signal(target, "etat strategie")
