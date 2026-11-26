"""Gestion du risque : dimensionnement des positions et calcul des stops."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass

from .config import RiskConfig
from .models import Direction, Instrument, Signal

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RiskDecision:
    approved: bool
    lots: float = 0.0
    stop_loss: float | None = None
    take_profit: float | None = None
    risk_amount: float = 0.0
    reason: str = ""


class RiskManager:
    def __init__(self, cfg: RiskConfig, instrument: Instrument, leverage: int = 30) -> None:
        self.cfg = cfg
        self.instrument = instrument
        self.leverage = max(1, int(leverage))

    def build(
        self,
        direction: Direction,
        fill_price: float,
        equity: float,
        quote_rate: float,
        free_margin: float,
        signal: Signal,
    ) -> RiskDecision:
        if equity <= 0:
            return RiskDecision(False, reason="equity nulle ou negative")

        sign = direction.sign
        min_distance = self.instrument.pip_size

        sl = signal.stop_loss
        if sl is not None:
            if (sign > 0 and sl >= fill_price) or (sign < 0 and sl <= fill_price):
                logger.debug(
                    "Stop du signal du mauvais cote, ignore: %.5f (fill %.5f)", sl, fill_price
                )
                sl = None

        if sl is None:
            distance = self.cfg.default_stop_pips * self.instrument.pip_size
        else:
            distance = abs(fill_price - sl)
        distance = max(distance, min_distance)
        if sl is None:
            sl = self.instrument.round_price(fill_price - sign * distance)

        tp = signal.take_profit
        if tp is not None:
            if (sign > 0 and tp <= fill_price) or (sign < 0 and tp >= fill_price):
                logger.debug("Take profit du signal du mauvais cote, ignore: %.5f", tp)
                tp = None
        if tp is None and self.cfg.risk_reward > 0:
            tp = self.instrument.round_price(fill_price + sign * distance * self.cfg.risk_reward)

        per_lot_loss = distance * self.instrument.contract_size * quote_rate
        if per_lot_loss <= 0 or not math.isfinite(per_lot_loss):
            return RiskDecision(False, reason="perte par lot invalide")

        if self.cfg.mode == "fixed":
            lots = self.instrument.floor_lots(self.cfg.fixed_lot)
            risk_amount = per_lot_loss * lots
        else:
            risk_amount = equity * self.cfg.risk_per_trade_pct / 100.0
            lots = self.instrument.floor_lots(risk_amount / per_lot_loss)

        if lots < self.instrument.min_lot:
            return RiskDecision(
                False,
                stop_loss=sl,
                take_profit=tp,
                risk_amount=risk_amount,
                reason=(
                    f"taille minimale non atteinte ({lots:.2f} lot < "
                    f"{self.instrument.min_lot:.2f})"
                ),
            )

        # Verification de la marge disponible.
        margin_per_lot = self.instrument.contract_size * fill_price * quote_rate / self.leverage
        if margin_per_lot > 0:
            max_lots = self.instrument.floor_lots(free_margin * 0.95 / margin_per_lot)
            if max_lots < lots:
                lots = max_lots
            if lots < self.instrument.min_lot:
                return RiskDecision(
                    False,
                    stop_loss=sl,
                    take_profit=tp,
                    risk_amount=risk_amount,
                    reason="marge disponible insuffisante",
                )

        lots = min(lots, self.instrument.max_lot)
        if lots <= 0:
            return RiskDecision(False, reason="lot nul")

        return RiskDecision(
            True,
            lots=lots,
            stop_loss=sl,
            take_profit=tp,
            risk_amount=risk_amount,
            reason="ok",
        )
