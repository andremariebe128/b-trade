"""Agent Risque : combien a-t-on le droit de perdre, d'ouvrir, de garder ?

Toutes les limites se calculent depuis le grand-livre (etat relu chez le
broker) : elles survivent donc aux redemarrages, aux passages rates et aux
rejeux du cron.
"""

from __future__ import annotations

from datetime import timedelta

from ..config import AgentsConfig, RiskConfig
from .ledger import LedgerView
from .verdict import Verdict


class RiskAgent:
    def __init__(self, cfg: AgentsConfig, risk: RiskConfig) -> None:
        self.cfg = cfg
        self.risk = risk

    def evaluate(
        self,
        ledger: LedgerView,
        *,
        closing_open: bool = False,
        skip_cooldown: bool = False,
    ) -> Verdict:
        """``skip_cooldown`` : inversion de strategie (la cloture etait voulue, pas subie)."""
        v = Verdict("Risque")
        cfg, now = self.cfg, ledger.now

        # 1. Kill switch : drawdown depuis le pic de solde realise.
        limit = self.risk.max_drawdown_pct
        v.data["drawdown_pct"] = round(ledger.drawdown_pct, 2)
        if limit > 0 and ledger.drawdown_pct >= limit:
            v.force_flatten(
                f"DRAWDOWN MAX {ledger.drawdown_pct:.1f}% >= {limit:g}% : trading arrete "
                "(pour reprendre : agents.track_since = date et heure UTC actuelles)"
            )

        # 2. Perte du jour (UTC).
        if cfg.max_daily_loss_pct and ledger.day_pnl_pct <= -cfg.max_daily_loss_pct:
            v.block(
                f"perte du jour {ledger.day_pnl_pct:.2f}% <= -{cfg.max_daily_loss_pct:g}%"
            )

        # 3. Nombre d'entrees du jour.
        if cfg.max_trades_per_day and ledger.entries_today >= cfg.max_trades_per_day:
            v.block(f"{ledger.entries_today} entree(s) aujourd'hui (max {cfg.max_trades_per_day})")

        # 4. Serie de pertes : pause jusqu'au lendemain (UTC).
        if cfg.max_consecutive_losses and ledger.losses_in_row_today >= cfg.max_consecutive_losses:
            v.block(
                f"{ledger.losses_in_row_today} pertes consecutives aujourd'hui : pause jusqu'a demain"
            )

        # 5. Temps de repos apres une cloture (plus long apres une perte).
        if ledger.last_close_time is not None and not skip_cooldown:
            rest = (
                cfg.cooldown_after_loss_minutes if ledger.last_close_loss else cfg.cooldown_minutes
            )
            elapsed = (now - ledger.last_close_time) / timedelta(minutes=1)
            if rest and elapsed < rest:
                v.block(
                    f"repos apres {'perte' if ledger.last_close_loss else 'cloture'} : "
                    f"{elapsed:.0f}/{rest:g} min"
                )

        # 6. Positions : une seule, aucune etrangere sur le symbole.
        open_count = len(ledger.own_positions) - (1 if closing_open else 0)
        if open_count >= cfg.max_open_positions:
            v.block(f"{len(ledger.own_positions)} position(s) deja ouverte(s)")
        if ledger.foreign_positions:
            v.block(
                f"{len(ledger.foreign_positions)} position(s) etrangere(s) sur le symbole "
                "(autre magic : ouverture manuelle ?)"
            )

        # 7. Duree de detention maximale.
        if cfg.max_hold_hours and ledger.own_opened:
            held_hours = (now - ledger.own_opened[0]) / timedelta(hours=1)
            v.data["held_hours"] = round(held_hours, 1)
            if held_hours >= cfg.max_hold_hours:
                v.force_flatten(
                    f"position ouverte depuis {held_hours:.0f} h (max {cfg.max_hold_hours:g} h)"
                )

        return v
