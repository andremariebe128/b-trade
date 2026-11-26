"""Conversion du PnL vers la devise du compte."""

from __future__ import annotations

import logging

from .models import Instrument

logger = logging.getLogger(__name__)
_warned: set[str] = set()


def quote_to_account_rate(
    instrument: Instrument,
    account_currency: str,
    price: float,
    conversions: dict[str, float] | None = None,
) -> float:
    """Retourne le nombre d'unites de devise du compte pour 1 unite de devise quote.

    Exemples (compte USD, prix = quote par base) :
      - EURUSD : quote = USD                -> 1.0
      - USDJPY : base = USD (prix 150)      -> 1 / 150 = 0.00667
      - EURGBP : table de conversion GBPUSD -> 1.27
    """
    account = account_currency.strip().upper()

    if instrument.quote == account:
        return 1.0
    if instrument.base == account and price > 0:
        return 1.0 / price

    conv = conversions or {}
    direct = f"{instrument.quote}{account}"
    if conv.get(direct, 0) > 0:
        return float(conv[direct])

    inverse = f"{account}{instrument.quote}"
    if conv.get(inverse, 0) > 0:
        return 1.0 / float(conv[inverse])

    key = f"{instrument.quote}/{account}"
    if key not in _warned:
        _warned.add(key)
        logger.warning(
            "Aucun taux %s -> %s trouve ; taux 1.0 utilise (PnL approximatif). "
            "Ajoutez la paire dans [account.conversion].",
            instrument.quote,
            account,
        )
    return 1.0
