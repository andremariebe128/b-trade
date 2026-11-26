"""Types communs aux sous-agents."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Verdict:
    """Avis d'un agent : peut-on ouvrir ? faut-il tout fermer ? pourquoi ?"""

    agent: str
    allow_entry: bool = True
    flatten: bool = False
    reasons: list[str] = field(default_factory=list)  # ce qui bloque / force
    flatten_reasons: list[str] = field(default_factory=list)  # ce qui impose la cloture
    notes: list[str] = field(default_factory=list)    # informations utiles
    data: dict = field(default_factory=dict)

    def block(self, reason: str) -> None:
        self.allow_entry = False
        self.reasons.append(reason)

    def force_flatten(self, reason: str) -> None:
        self.allow_entry = False
        self.flatten = True
        self.reasons.append(reason)
        self.flatten_reasons.append(reason)

    def merge(self, other: "Verdict") -> None:
        if not other.allow_entry:
            self.allow_entry = False
        if other.flatten:
            self.flatten = True
            self.flatten_reasons.extend(other.flatten_reasons)
        self.reasons.extend(f"[{other.agent}] {r}" for r in other.reasons)

    def line(self) -> str:
        if self.flatten:
            state = "CLOTURE"
        elif self.allow_entry:
            state = "ok"
        else:
            state = "BLOQUE"
        detail = "; ".join(self.reasons or self.notes) or "-"
        return f"{self.agent}: {state} ({detail})"
