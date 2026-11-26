"""Construction des specifications d'instruments a partir du symbole."""

from __future__ import annotations

import re

from .models import Instrument

# (contract_size, pip_size, digits)
_METALS: dict[str, tuple[float, float, int]] = {
    "XAUUSD": (100.0, 0.01, 2),
    "XAGUSD": (5000.0, 0.001, 3),
}

_ALLOWED_OVERRIDES = {
    "contract_size",
    "pip_size",
    "digits",
    "min_lot",
    "lot_step",
    "max_lot",
}


def build_instrument(symbol: str, overrides: dict | None = None) -> Instrument:
    """Construit un Instrument a partir d'un symbole type EURUSD / EURUSD.r / USDJPY."""
    raw = symbol.strip().upper()
    letters = re.sub(r"[^A-Z]", "", raw)
    if len(letters) < 6:
        raise ValueError(
            f"Symbole de devise invalide: {symbol!r} (attendu: 6 lettres, ex. EURUSD)"
        )
    base, quote = letters[:3], letters[3:6]
    pair = base + quote

    if pair in _METALS:
        contract_size, pip_size, digits = _METALS[pair]
    else:
        contract_size = 100_000.0
        pip_size = 0.01 if quote == "JPY" else 0.0001
        digits = 3 if quote == "JPY" else 5

    params: dict = {
        "contract_size": contract_size,
        "pip_size": pip_size,
        "digits": digits,
    }
    if overrides:
        clean = {k: v for k, v in overrides.items() if k in _ALLOWED_OVERRIDES and v is not None}
        params.update(clean)

    return Instrument(symbol=raw, base=base, quote=quote, **params)
