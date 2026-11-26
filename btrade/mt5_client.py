"""Connexion MetaTrader 5, resolution de symboles et garde-fous.

Ce module centralise tout ce qui touche au terminal : initialisation, lecture
du compte, specification du symbole, detection du fuseau serveur et protection
contre l'envoi d'ordres sur un compte reel.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from .config import MT5Config
from .instruments import build_instrument
from .models import Instrument

logger = logging.getLogger(__name__)

# Codes d'erreur renvoyes par mt5.initialize().
_ERROR_API_DISABLED = -6
_ERROR_IPC_TIMEOUT = -10003

# Valeurs de repli si la constante n'existe pas dans le module installe.
_DEFAULTS = {
    "ACCOUNT_TRADE_MODE_DEMO": 0,
    "ACCOUNT_TRADE_MODE_CONTEST": 1,
    "ACCOUNT_TRADE_MODE_REAL": 2,
    "ORDER_FILLING_FOK": 0,
    "ORDER_FILLING_IOC": 1,
    "ORDER_FILLING_RETURN": 2,
    "SYMBOL_FILLING_FOK": 1,
    "SYMBOL_FILLING_IOC": 2,
}


class MT5Unavailable(RuntimeError):
    """Le module Python ou le terminal MetaTrader 5 est indisponible."""


class MT5NotDemoError(RuntimeError):
    """Le compte connecte n'est pas un compte de demonstration."""


def import_mt5():
    """Importe MetaTrader5 en transformant l'absence du module en erreur claire."""
    try:
        import MetaTrader5 as mt5  # type: ignore
    except ImportError as exc:  # pragma: no cover - depend de la machine
        raise MT5Unavailable(
            "Le module MetaTrader5 n'est pas installe. "
            "Installez-le avec: pip install MetaTrader5 (Windows uniquement)."
        ) from exc
    return mt5


def constant(mt5, name: str):
    """Retourne une constante MT5 avec une valeur de repli documentee."""
    return getattr(mt5, name, _DEFAULTS.get(name))


def pip_size_for_digits(digits: int) -> float:
    """Taille d'un pip pour un nombre de decimales donne (5/3 -> 10^(n-1))."""
    if digits in (3, 5):
        return 10.0 ** (-(digits - 1))
    return 10.0 ** (-digits)


def explain_initialize_error(error) -> str:
    """Traduit les echecs d'initialisation les plus courants."""
    code = error[0] if isinstance(error, (tuple, list)) and error else error
    detail = f" (code {code})" if code is not None else ""
    if code == _ERROR_API_DISABLED:
        return (
            "Acces API refuse par le terminal" + detail + ". Deux causes possibles :\n"
            "  1) Aucun compte n'est connecte dans le terminal. Verifiez le coin "
            "inferieur droit de MT5 (connexion au courtier) et regardez les "
            "journaux : 'Outils > Journal'. Un message 'authorization failed "
            "(Invalid account)' signifie que le compte demo a expire : il faut "
            "en ouvrir un nouveau ('Fichier > Ouvrir un compte').\n"
            "  2) L'API Python est desactivee : 'Outils > Options > Expert "
            "Advisors', cochez 'Autoriser le trading algorithmique' et decochez "
            "'Desactiver le trading automatique via l'API Python', puis "
            "redemarrez le terminal."
        )
    if code == _ERROR_IPC_TIMEOUT:
        return (
            "Delai IPC depasse" + detail + ". "
            "Verifiez que le terminal MetaTrader 5 est demarre et connecte."
        )
    return f"Echec d'initialisation MetaTrader 5{detail}."


class MT5Client:
    """Connexion active au terminal et description du symbole negocie."""

    def __init__(
        self,
        cfg: MT5Config,
        symbol: str,
        *,
        mt5_module=None,
        require_demo: bool = True,
        auto_initialize: bool = True,
    ) -> None:
        self.cfg = cfg
        self.requested_symbol = symbol
        self.mt5 = mt5_module if mt5_module is not None else import_mt5()
        self.require_demo = bool(require_demo)
        self.initialized = False
        self.symbol = symbol
        self.symbol_info = None
        self.instrument: Instrument | None = None
        self.account = None
        self.terminal = None
        self.is_demo = False
        self.server_utc_offset = float(cfg.server_utc_offset or 0.0)
        if auto_initialize:
            self.initialize()

    # ------------------------------------------------------------ connexion
    def initialize(self) -> None:
        # Les variables d'environnement permettent de deployer sur un hote
        # distant (GitHub Actions, VPS) sans modifier les fichiers de config.
        path = os.environ.get("BTRADE_MT5_PATH") or self.cfg.path
        login = int(os.environ.get("BTRADE_MT5_LOGIN") or self.cfg.login or 0)
        password = os.environ.get("BTRADE_MT5_PASSWORD") or self.cfg.password
        server = os.environ.get("BTRADE_MT5_SERVER") or self.cfg.server

        kwargs: dict[str, Any] = {}
        if path:
            kwargs["path"] = path
        if login:
            kwargs.update(login=login, password=password, server=server)
        # Hote distant (GitHub Actions) : terminal portable + delai de connexion
        # allonge (defaut MT5 : 60 s, parfois trop court -> « IPC timeout »).
        if os.environ.get("BTRADE_MT5_PORTABLE", "").strip().lower() in {"1", "true", "yes"}:
            kwargs["portable"] = True
        if os.environ.get("BTRADE_MT5_TIMEOUT_MS", "").strip():
            kwargs["timeout"] = int(os.environ["BTRADE_MT5_TIMEOUT_MS"])

        last_error: Any = None
        for attempt in range(1, self.cfg.max_retries + 1):
            if self.mt5.initialize(**kwargs):
                self.initialized = True
                break
            last_error = self.mt5.last_error()
            logger.warning(
                "Echec d'initialisation MT5 (tentative %d/%d): %s",
                attempt,
                self.cfg.max_retries,
                last_error,
            )
            if isinstance(last_error, (tuple, list)) and last_error and last_error[0] == _ERROR_API_DISABLED:
                # Inutile de reessayer : il faut modifier les options du terminal.
                break
        if not self.initialized:
            raise MT5Unavailable(explain_initialize_error(last_error))

        self.terminal = self.mt5.terminal_info()
        self.account = self.mt5.account_info()
        if self.account is None:
            raise MT5Unavailable("Aucun compte connecte dans le terminal MetaTrader 5.")

        self._check_account()
        self.symbol = self.resolve_symbol(self.requested_symbol)
        if not self.mt5.symbol_select(self.symbol, True):
            raise MT5Unavailable(f"Impossible de selectionner le symbole {self.symbol}.")
        self.symbol_info = self.mt5.symbol_info(self.symbol)
        if self.symbol_info is None:
            raise MT5Unavailable(f"Specifications indisponibles pour {self.symbol}.")
        self.instrument = self._build_instrument()
        self.server_utc_offset = self._detect_server_offset()

        logger.info(
            "MT5 connecte : compte %s (%s), symbole %s, fuseau serveur UTC%+g",
            getattr(self.account, "login", "?"),
            "demo" if self.is_demo else "NON DEMO",
            self.symbol,
            self.server_utc_offset,
        )

    def shutdown(self) -> None:
        if not self.initialized:
            return
        try:
            self.mt5.shutdown()
        except Exception:  # pragma: no cover - arret best effort
            pass
        finally:
            self.initialized = False

    # ------------------------------------------------------------- compte
    def _check_account(self) -> None:
        mode = getattr(self.account, "trade_mode", None)
        demo_mode = constant(self.mt5, "ACCOUNT_TRADE_MODE_DEMO")
        self.is_demo = mode == demo_mode

        if self.is_demo:
            return
        if self.require_demo and self.cfg.demo_only:
            mode_txt = {
                constant(self.mt5, "ACCOUNT_TRADE_MODE_CONTEST"): "concours",
                constant(self.mt5, "ACCOUNT_TRADE_MODE_REAL"): "reel",
            }.get(mode, f"inconnu ({mode!r})")
            raise MT5NotDemoError(
                f"Compte {getattr(self.account, 'login', '?')} de type {mode_txt} : "
                "B_Trade refuse de trader autre chose qu'un compte de demonstration. "
                "Utilisez un compte demo, ou desactivez mt5.demo_only en connaissance de cause."
            )

    def check_trading_ready(self) -> None:
        """Verifie que le terminal autorise l'envoi d'ordres."""
        terminal_allowed = getattr(self.terminal, "trade_allowed", True)
        account_allowed = getattr(self.account, "trade_allowed", True)
        expert_allowed = getattr(self.account, "trade_expert", True)
        if not terminal_allowed:
            raise MT5Unavailable(
                "Le trading algorithmique est desactive dans le terminal. "
                "Cliquez sur 'Algo Trading' dans la barre d'outils."
            )
        if not account_allowed:
            raise MT5Unavailable(
                "Le trading est desactive pour ce compte (cote broker ou terminal)."
            )
        if not expert_allowed:
            raise MT5Unavailable(
                "Les expert advisors / API ne sont pas autorises pour ce compte. "
                "Verifiez Outils > Options > Expert Advisors."
            )

    # ------------------------------------------------------------- symbole
    def resolve_symbol(self, requested: str) -> str:
        """Trouve le nom exact du symbole (suffixes type Exness 'EURUSDm')."""
        requested = requested.strip()
        candidates = [requested]
        suffix = self.cfg.symbol_suffix.strip()
        if suffix and not requested.upper().endswith(suffix.upper()):
            candidates.append(requested + suffix)

        for name in candidates:
            if self.mt5.symbol_info(name) is not None:
                return name

        wanted = re.sub(r"[^A-Z0-9]", "", requested.upper())
        matches = []
        for info in self.mt5.symbols_get() or []:
            name = str(getattr(info, "name", ""))
            normalized = re.sub(r"[^A-Z0-9]", "", name.upper())
            if normalized == wanted:
                matches.append(name)
            elif normalized.startswith(wanted) and len(normalized) - len(wanted) <= 3:
                matches.append(name)
            elif normalized.endswith(wanted) and len(normalized) - len(wanted) <= 3:
                matches.append(name)

        if len(matches) == 1:
            logger.info("Symbole %s resolu en %s", requested, matches[0])
            return matches[0]
        if len(matches) > 1:
            raise MT5Unavailable(
                f"Plusieurs symboles correspondent a {requested}: {sorted(matches)}. "
                "Precisez data.symbol ou mt5.symbol_suffix."
            )
        raise MT5Unavailable(
            f"Symbole introuvable dans MT5 : {requested}. "
            "Verifiez le Market Watch ou renseignez mt5.symbol_suffix."
        )

    def _build_instrument(self) -> Instrument:
        info = self.symbol_info
        digits = int(getattr(info, "digits", 5))
        base = str(getattr(info, "currency_base", "") or "").upper()
        quote = str(getattr(info, "currency_profit", "") or "").upper()

        if len(base) != 3 or len(quote) != 3:
            fallback = build_instrument(self.symbol)
            base, quote = fallback.base, fallback.quote

        return Instrument(
            symbol=self.symbol,
            base=base,
            quote=quote,
            contract_size=float(getattr(info, "trade_contract_size", 100_000.0)),
            pip_size=pip_size_for_digits(digits),
            digits=digits,
            min_lot=float(getattr(info, "volume_min", 0.01)),
            lot_step=float(getattr(info, "volume_step", 0.01)),
            max_lot=float(getattr(info, "volume_max", 100.0)),
        )

    def filling_modes(self) -> list[int]:
        """Modes de remplissage acceptes par le symbole, dans l'ordre prefere."""
        mask = int(getattr(self.symbol_info, "filling_mode", 0) or 0)
        fok = constant(self.mt5, "ORDER_FILLING_FOK")
        ioc = constant(self.mt5, "ORDER_FILLING_IOC")
        ret = constant(self.mt5, "ORDER_FILLING_RETURN")

        if mask:
            available = []
            if mask & constant(self.mt5, "SYMBOL_FILLING_FOK"):
                available.append(fok)
            if mask & constant(self.mt5, "SYMBOL_FILLING_IOC"):
                available.append(ioc)
            if not available:
                available.append(ret)
        else:
            # Certains brokers renvoient 0 : on essaie les trois modes.
            available = [fok, ioc, ret]

        preferred = self.cfg.filling
        if preferred != "auto":
            wanted = {"fok": fok, "ioc": ioc, "return": ret}[preferred]
            available = [wanted] + [m for m in available if m != wanted]
        return available

    # -------------------------------------------------------------- marche
    def tick(self):
        tick = self.mt5.symbol_info_tick(self.symbol)
        if tick is None:
            raise MT5Unavailable(
                f"Aucun tick disponible pour {self.symbol} "
                "(marche ferme ou connexion perdue)."
            )
        return tick

    def spread_pips(self) -> float:
        tick = self.tick()
        return (float(tick.ask) - float(tick.bid)) / self.instrument.pip_size

    def to_utc(self, epoch: int | float) -> datetime:
        """Convertit un horodatage serveur MT5 (faux UTC) en vrai UTC."""
        naive = datetime.fromtimestamp(int(epoch), tz=timezone.utc)
        return naive - timedelta(hours=self.server_utc_offset)

    def _detect_server_offset(self) -> float:
        if self.cfg.server_utc_offset is not None:
            return float(self.cfg.server_utc_offset)

        tick = self.mt5.symbol_info_tick(self.symbol)
        if tick is None or not getattr(tick, "time", 0):
            logger.warning(
                "Fuseau serveur indeterminable (pas de tick). "
                "Renseignez mt5.server_utc_offset si les horodatages semblent decales."
            )
            return 0.0

        server_wall = datetime.fromtimestamp(int(tick.time), tz=timezone.utc)
        now = datetime.now(timezone.utc)
        delta_hours = (server_wall - now).total_seconds() / 3600.0

        # Un tick plus vieux que 2 h (week-end, marche ferme) fausse la mesure.
        if abs(delta_hours) > 14 or (now - server_wall).total_seconds() > 7200:
            logger.warning(
                "Fuseau serveur non mesurable de facon fiable (tick ancien). "
                "Utilisez mt5.server_utc_offset pour le fixer."
            )
            return 0.0
        return round(delta_hours * 2.0) / 2.0

    # -------------------------------------------------------------- resume
    def account_snapshot(self) -> dict:
        ai = self.account
        return {
            "login": getattr(ai, "login", None),
            "server": getattr(ai, "server", None),
            "name": getattr(ai, "name", None),
            "company": getattr(ai, "company", None),
            "currency": getattr(ai, "currency", None),
            "leverage": getattr(ai, "leverage", None),
            "balance": getattr(ai, "balance", None),
            "equity": getattr(ai, "equity", None),
            "margin": getattr(ai, "margin", None),
            "margin_free": getattr(ai, "margin_free", None),
            "margin_level": getattr(ai, "margin_level", None),
            "demo": self.is_demo,
        }

    def symbol_snapshot(self) -> dict:
        info = self.symbol_info
        tick = self.mt5.symbol_info_tick(self.symbol)
        spread = None
        if tick is not None:
            spread = (float(tick.ask) - float(tick.bid)) / self.instrument.pip_size
        return {
            "requested": self.requested_symbol,
            "resolved": self.symbol,
            "digits": self.instrument.digits,
            "pip_size": self.instrument.pip_size,
            "contract_size": self.instrument.contract_size,
            "min_lot": self.instrument.min_lot,
            "lot_step": self.instrument.lot_step,
            "max_lot": self.instrument.max_lot,
            "stops_level": getattr(info, "trade_stops_level", None),
            "filling_modes": self.filling_modes(),
            "spread_pips": spread,
            "bid": getattr(tick, "bid", None) if tick is not None else None,
            "ask": getattr(tick, "ask", None) if tick is not None else None,
        }
