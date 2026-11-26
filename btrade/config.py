"""Chargement et validation de la configuration TOML."""

from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .timeframes import normalize_timeframe

logger = logging.getLogger(__name__)

VALID_PROVIDERS = {"synthetic", "csv", "mt5", "oanda"}
VALID_OANDA_ENVS = {"practice", "live"}


@dataclass
class AccountConfig:
    currency: str = "USD"
    initial_balance: float = 10_000.0
    leverage: int = 30
    spread_pips: float = 1.0
    slippage_pips: float = 0.2
    commission_per_lot: float = 3.5
    swap_long_per_lot: float = 0.0
    swap_short_per_lot: float = 0.0
    margin_call_level: float = 50.0
    stop_out_level: float = 20.0
    conversion: dict[str, float] = field(default_factory=dict)


@dataclass
class InstrumentConfig:
    contract_size: float | None = None
    pip_size: float | None = None
    digits: int | None = None
    min_lot: float | None = None
    lot_step: float | None = None
    max_lot: float | None = None


@dataclass
class DataConfig:
    provider: str = "synthetic"
    symbol: str = "EURUSD"
    timeframe: str = "H1"
    csv_path: str = "data/EURUSD_H1.csv"
    bars: int = 20_000
    seed: int = 42
    start_price: float | None = None
    tick_seconds: float = 0.5


@dataclass
class StrategyConfig:
    name: str = "sma_cross"
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class RiskConfig:
    mode: str = "risk"
    risk_per_trade_pct: float = 1.0
    fixed_lot: float = 0.10
    max_drawdown_pct: float = 20.0
    default_stop_pips: float = 30.0
    risk_reward: float = 2.0
    trailing_stop_pips: float = 0.0
    trailing_start_pips: float = 0.0
    max_spread_pips: float = 5.0


@dataclass
class BacktestConfig:
    warmup_bars: int = 250
    close_at_end: bool = True


@dataclass
class ReportConfig:
    out_dir: str = "reports"
    save_trades: bool = True
    save_equity: bool = True


@dataclass
class MT5Config:
    login: int = 0
    password: str = ""
    server: str = ""
    path: str = ""
    magic: int = 20261110
    deviation: int = 20
    symbol_suffix: str = ""
    filling: str = "auto"
    server_utc_offset: float | None = None
    poll_seconds: float = 5.0
    max_retries: int = 3
    dry_run: bool = False
    demo_only: bool = True


@dataclass
class PaperConfig:
    max_bars: int = 0
    status_every: int = 20
    poll_seconds: float = 5.0


@dataclass
class OandaConfig:
    account_id: str = ""
    token: str = ""
    env: str = "practice"
    timeout: float = 15.0
    max_retries: int = 3
    tag: str = "btrade"
    dry_run: bool = False
    demo_only: bool = True


@dataclass
class AgentsConfig:
    """Garde-fous du mode « un passage » (cron GitHub Actions).

    Chaque passage demarre a froid : aucune memoire locale. Tout l'etat utile
    (position, pertes du jour, serie de pertes, pic d'equity) est donc relu
    chez le broker. Une valeur a 0 (ou vide) desactive la regle concernee.
    """

    # --- Agent Marche : le marche est-il exploitable maintenant ?
    stale_candle_bars: float = 2.5        # derniere bougie close plus vieille => pas d'entree
    trade_hours_utc: list[float] = field(default_factory=list)  # [debut, fin[ ex. [6, 20]
    friday_no_entry_hour_utc: float = 0.0  # plus d'entree le vendredi apres cette heure
    friday_flatten_hour_utc: float = 0.0   # tout cloturer le vendredi apres cette heure
    min_atr_pips: float = 0.0              # marche trop calme (faux croisements)
    max_atr_pips: float = 0.0              # marche trop nerveux

    # --- Agent Signal : le signal est-il frais ?
    entry_mode: str = "fresh"              # fresh = seulement apres un nouveau croisement
    fresh_window_bars: int = 2             # tolere 1 passage rate (retard du cron)
    max_entry_drift_stop_fraction: float = 0.5   # derive prix / distance du stop prevu

    # --- Agent Risque : combien a-t-on le droit de perdre / d'ouvrir ?
    max_open_positions: int = 1
    max_trades_per_day: int = 3
    max_daily_loss_pct: float = 2.0
    cooldown_minutes: float = 45.0
    cooldown_after_loss_minutes: float = 120.0
    max_consecutive_losses: int = 3
    loss_tolerance_pct: float = 0.05       # sortie a break-even (> -0,05 % du solde) = pas une perte
    max_hold_hours: float = 72.0
    track_since: str = ""                  # AAAA-MM-JJ[THH:MM] UTC : remet le pic de solde a zero
    ledger_lookback_days: int = 60

    # --- Agent Execution
    breakeven_at_r: float = 1.0            # SL a l'entree apres +1R (0 = off)
    ensure_stop_loss: bool = True
    close_foreign_extra: bool = True       # ferme les positions en double portant notre magic
    attempts: int = 3                      # tentatives du passage complet (idempotent)
    retry_delay_seconds: float = 20.0


@dataclass
class OptimizeConfig:
    objective: str = "sharpe"
    min_trades: int = 10
    grid: dict[str, list[Any]] = field(default_factory=dict)


@dataclass
class Config:
    account: AccountConfig = field(default_factory=AccountConfig)
    instrument: InstrumentConfig = field(default_factory=InstrumentConfig)
    data: DataConfig = field(default_factory=DataConfig)
    strategy: StrategyConfig = field(default_factory=StrategyConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    backtest: BacktestConfig = field(default_factory=BacktestConfig)
    report: ReportConfig = field(default_factory=ReportConfig)
    mt5: MT5Config = field(default_factory=MT5Config)
    oanda: OandaConfig = field(default_factory=OandaConfig)
    paper: PaperConfig = field(default_factory=PaperConfig)
    agents: AgentsConfig = field(default_factory=AgentsConfig)
    optimize: OptimizeConfig = field(default_factory=OptimizeConfig)
    source_path: str = ""

    def to_dict(self) -> dict:
        data = asdict(self)
        data.pop("source_path", None)
        return data

    def validate(self) -> None:
        self.data.timeframe = normalize_timeframe(self.data.timeframe)
        self.account.currency = self.account.currency.upper()
        provider = self.data.provider.lower()
        if provider not in VALID_PROVIDERS:
            raise ValueError(
                f"provider invalide: {self.data.provider!r}. Valeurs: {sorted(VALID_PROVIDERS)}"
            )
        self.data.provider = provider
        if self.risk.mode not in {"risk", "fixed"}:
            raise ValueError("risk.mode doit valoir 'risk' ou 'fixed'")
        if self.data.bars < 10:
            raise ValueError("data.bars doit etre >= 10")
        if self.backtest.warmup_bars < 0:
            raise ValueError("backtest.warmup_bars doit etre >= 0")
        if self.risk.risk_per_trade_pct <= 0 and self.risk.mode == "risk":
            raise ValueError("risk.risk_per_trade_pct doit etre > 0")
        if self.risk.max_drawdown_pct < 0:
            raise ValueError("risk.max_drawdown_pct doit etre >= 0")
        for key, values in self.optimize.grid.items():
            if not isinstance(values, list) or not values:
                raise ValueError(f"optimize.grid.{key} doit etre une liste non vide")
        if self.mt5.filling not in {"auto", "fok", "ioc", "return"}:
            raise ValueError("mt5.filling doit valoir 'auto', 'fok', 'ioc' ou 'return'")
        if self.mt5.server_utc_offset is not None and not -12 <= self.mt5.server_utc_offset <= 14:
            raise ValueError("mt5.server_utc_offset doit etre compris entre -12 et 14")
        if self.mt5.poll_seconds < 0.5:
            raise ValueError("mt5.poll_seconds doit etre >= 0.5")
        if self.mt5.max_retries < 1:
            raise ValueError("mt5.max_retries doit etre >= 1")
        self.oanda.env = (self.oanda.env or "practice").lower()
        if self.oanda.env not in VALID_OANDA_ENVS:
            raise ValueError(
                f"oanda.env doit valoir 'practice' ou 'live' (recu: {self.oanda.env!r})"
            )
        if self.oanda.env == "live" and self.oanda.demo_only:
            raise ValueError(
                "oanda.env='live' avec oanda.demo_only=true : B_Trade refuse un compte reel. "
                "Utilisez 'practice', ou desactivez demo_only en connaissance de cause."
            )
        _validate_agents(self)
        if self.oanda.timeout < 1:
            raise ValueError("oanda.timeout doit etre >= 1 seconde")
        if self.oanda.max_retries < 1:
            raise ValueError("oanda.max_retries doit etre >= 1")


def parse_track_since(value) -> datetime:
    """Date (minuit UTC) ou date + heure UTC, ex. ``"2026-11-24T08:30"``.

    Accepte aussi une date/heure TOML non guillemetee (``track_since = 2026-11-24``),
    que le lecteur TOML convertit en objet ``date`` / ``datetime``.
    """
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, datetime.min.time())
    else:
        try:
            parsed = datetime.fromisoformat(str(value).strip())
        except ValueError as exc:
            raise ValueError(
                "agents.track_since doit etre au format AAAA-MM-JJ ou AAAA-MM-JJTHH:MM (UTC)"
            ) from exc
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _validate_agents(cfg: Config) -> None:
    a = cfg.agents
    if a.entry_mode not in {"fresh", "trend"}:
        raise ValueError("agents.entry_mode doit valoir 'fresh' ou 'trend'")
    if a.fresh_window_bars < 1:
        raise ValueError("agents.fresh_window_bars doit etre >= 1")
    if a.trade_hours_utc and (
        len(a.trade_hours_utc) != 2
        or not all(0 <= float(h) <= 24 for h in a.trade_hours_utc)
        or float(a.trade_hours_utc[0]) >= float(a.trade_hours_utc[1])
    ):
        raise ValueError("agents.trade_hours_utc doit etre [debut, fin] avec 0 <= debut < fin <= 24")
    for key in (
        "stale_candle_bars", "friday_no_entry_hour_utc", "friday_flatten_hour_utc",
        "min_atr_pips", "max_atr_pips", "max_entry_drift_stop_fraction",
        "max_daily_loss_pct", "cooldown_minutes", "cooldown_after_loss_minutes", "loss_tolerance_pct",
        "max_hold_hours", "breakeven_at_r", "retry_delay_seconds",
    ):
        if float(getattr(a, key)) < 0:
            raise ValueError(f"agents.{key} doit etre >= 0")
    if a.max_open_positions < 1:
        raise ValueError("agents.max_open_positions doit etre >= 1")
    if a.attempts < 1:
        raise ValueError("agents.attempts doit etre >= 1")
    if a.ledger_lookback_days < 1:
        raise ValueError("agents.ledger_lookback_days doit etre >= 1")
    if a.track_since:
        parse_track_since(a.track_since)


def _build_section(cls, raw: dict, path: str):
    known = {f.name for f in fields(cls)}
    unknown = set(raw) - known
    for key in sorted(unknown):
        logger.warning("Cle inconnue ignoree dans [%s]: %s", path, key)
    kwargs = {k: v for k, v in raw.items() if k in known}
    cfg = cls(**kwargs)
    if cls is OptimizeConfig and isinstance(cfg.grid, dict):
        cfg.grid = {k: (v if isinstance(v, list) else [v]) for k, v in cfg.grid.items()}
    return cfg


def load_config(path: str | Path) -> Config:
    config_path = Path(path)
    if not config_path.exists():
        raise FileNotFoundError(f"Fichier de configuration introuvable: {config_path}")

    with config_path.open("rb") as fh:
        raw = tomllib.load(fh)

    cfg = Config(source_path=str(config_path))
    for name in ("account", "instrument", "data", "strategy", "risk", "backtest", "report", "mt5", "oanda", "paper", "agents", "optimize"):
        section_raw = raw.get(name, {})
        if not isinstance(section_raw, dict):
            raise ValueError(f"La section [{name}] doit etre une table TOML")
        setattr(cfg, name, _build_section(type(getattr(cfg, name)), section_raw, name))

    top_unknown = set(raw) - {
        "account", "instrument", "data", "strategy", "risk",
        "backtest", "report", "mt5", "oanda", "paper", "agents", "optimize",
    }
    for key in sorted(top_unknown):
        logger.warning("Section inconnue ignoree: [%s]", key)

    env_password = os.environ.get("BTRADE_MT5_PASSWORD")
    if env_password:
        cfg.mt5.password = env_password

    env_token = os.environ.get("OANDA_API_TOKEN")
    if env_token:
        cfg.oanda.token = env_token
    env_account = os.environ.get("OANDA_ACCOUNT_ID")
    if env_account:
        cfg.oanda.account_id = env_account
    env_oanda = os.environ.get("OANDA_ENV")
    if env_oanda:
        cfg.oanda.env = env_oanda

    cfg.validate()
    return cfg
