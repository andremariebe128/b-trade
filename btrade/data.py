"""Sources de donnees : CSV, generateur synthetique et MetaTrader 5."""

from __future__ import annotations

import csv
import logging
import math
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .instruments import build_instrument
from .models import Candle
from .timeframes import timeframe_delta, timeframe_minutes

logger = logging.getLogger(__name__)

_CSV_ALIASES = {
    "time": ("time", "timestamp", "date", "datetime", "date_time"),
    "open": ("open", "o", "bid_open"),
    "high": ("high", "h", "bid_high"),
    "low": ("low", "l", "bid_low"),
    "close": ("close", "c", "bid_close", "price"),
    "volume": ("volume", "tick_volume", "v", "vol"),
}

_MT5_TIMEFRAMES = {
    "M1": "TIMEFRAME_M1",
    "M5": "TIMEFRAME_M5",
    "M15": "TIMEFRAME_M15",
    "M30": "TIMEFRAME_M30",
    "H1": "TIMEFRAME_H1",
    "H4": "TIMEFRAME_H4",
    "D1": "TIMEFRAME_D1",
    "W1": "TIMEFRAME_W1",
}

_DEFAULT_START_PRICES = {
    "EURUSD": 1.0850,
    "GBPUSD": 1.2700,
    "AUDUSD": 0.6600,
    "NZDUSD": 0.6100,
    "USDCAD": 1.3600,
    "USDCHF": 0.9000,
    "USDJPY": 150.00,
    "EURJPY": 163.00,
    "GBPJPY": 190.00,
    "EURGBP": 0.8550,
    "XAUUSD": 2350.0,
}


def parse_timestamp(value) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e11:  # millisecondes
            ts /= 1000.0
        return datetime.fromtimestamp(ts, tz=timezone.utc)

    text = str(value).strip()
    if not text:
        raise ValueError("Timestamp vide")
    try:
        numeric = float(text)
    except ValueError:
        numeric = None
    if numeric is not None and numeric > 1e8:
        return parse_timestamp(numeric)

    iso = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass

    for fmt in (
        "%Y.%m.%d %H:%M:%S",
        "%Y.%m.%d %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y.%m.%d",
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y",
    ):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise ValueError(f"Format de date non reconnu: {value!r}")


def _find_columns(fieldnames: list[str]) -> dict[str, str]:
    lowered = {name.strip().lower(): name for name in fieldnames}
    mapping: dict[str, str] = {}
    for target, aliases in _CSV_ALIASES.items():
        for alias in aliases:
            if alias in lowered:
                mapping[target] = lowered[alias]
                break
    missing = {"time", "open", "high", "low", "close"} - set(mapping)
    if missing:
        raise ValueError(
            f"Colonnes CSV manquantes: {sorted(missing)}. "
            f"Colonnes trouvees: {sorted(lowered)}"
        )
    return mapping


def load_csv(path: str | Path) -> list[Candle]:
    csv_path = Path(path)
    if not csv_path.exists():
        raise FileNotFoundError(f"Fichier CSV introuvable: {csv_path}")

    candles: list[Candle] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames is None:
            raise ValueError(f"CSV vide: {csv_path}")
        columns = _find_columns(reader.fieldnames)
        for line_no, row in enumerate(reader, start=2):
            try:
                candles.append(
                    Candle(
                        time=parse_timestamp(row[columns["time"]]),
                        open=float(row[columns["open"]]),
                        high=float(row[columns["high"]]),
                        low=float(row[columns["low"]]),
                        close=float(row[columns["close"]]),
                        volume=float(row.get(columns["volume"], 0.0) or 0.0)
                        if "volume" in columns
                        else 0.0,
                    )
                )
            except (ValueError, TypeError, KeyError) as exc:
                raise ValueError(f"Ligne {line_no} invalide dans {csv_path}: {exc}") from exc

    if not candles:
        raise ValueError(f"Aucune bougie lue dans {csv_path}")
    return _normalize_candles(candles)


def _normalize_candles(candles: list[Candle]) -> list[Candle]:
    candles.sort(key=lambda c: c.time)
    unique: list[Candle] = []
    for candle in candles:
        if unique and candle.time == unique[-1].time:
            unique[-1] = candle
            continue
        unique.append(candle)
    return unique


def save_csv(candles: list[Candle], path: str | Path) -> Path:
    csv_path = Path(path)
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["timestamp", "open", "high", "low", "close", "volume"])
        for candle in candles:
            writer.writerow(
                [
                    candle.time.isoformat(),
                    f"{candle.open:.{6}f}".rstrip("0").rstrip("."),
                    f"{candle.high:.{6}f}".rstrip("0").rstrip("."),
                    f"{candle.low:.{6}f}".rstrip("0").rstrip("."),
                    f"{candle.close:.{6}f}".rstrip("0").rstrip("."),
                    f"{candle.volume:.0f}",
                ]
            )
    return csv_path


def _floor_time(dt: datetime, minutes: int) -> datetime:
    seconds = minutes * 60
    ts = dt.timestamp()
    return datetime.fromtimestamp(ts - (ts % seconds), tz=timezone.utc)


def _session_multiplier(hour: int) -> float:
    # Volatilite intraday approximative (heures UTC).
    if 12 <= hour <= 16:
        return 1.45
    if 7 <= hour <= 11:
        return 1.25
    if 0 <= hour <= 3:
        return 0.70
    if hour >= 21:
        return 0.55
    return 0.90


def generate_synthetic(
    symbol: str,
    timeframe: str = "H1",
    bars: int = 20_000,
    seed: int = 42,
    start_price: float | None = None,
    digits: int | None = None,
) -> list[Candle]:
    """Marche synthetique a regimes (tendances + volatilite variable).

    Ne represente pas un actif reel : sert a demarrer, tester et demontrer.
    """
    instrument = build_instrument(symbol)
    digits = instrument.digits if digits is None else digits
    price = start_price or _DEFAULT_START_PRICES.get(
        instrument.base + instrument.quote, 1.1000
    )
    if start_price is None and instrument.quote == "JPY":
        price = 150.0

    minutes = timeframe_minutes(timeframe)
    step = timeframe_delta(timeframe)
    end = _floor_time(datetime.now(timezone.utc), minutes) - step
    times = [end - step * (bars - 1 - i) for i in range(bars)]

    rng = random.Random(seed)
    sigma = 0.00055 * math.sqrt(minutes / 60.0)
    regime_left = 0
    drift = 0.0
    vol_mult = 1.0
    prev_z = 0.0
    momentum = 0.04
    candles: list[Candle] = []

    for bar_time in times:
        if regime_left <= 0:
            regime_left = rng.randint(60, 450)
            drift = rng.choice((-1, 0, 1)) * sigma * rng.uniform(0.06, 0.30)
            vol_mult = rng.uniform(0.55, 1.9)

        regime_left -= 1
        local_sigma = sigma * vol_mult * _session_multiplier(bar_time.hour)
        shock = rng.gauss(0.0, 1.0)
        z = momentum * prev_z + math.sqrt(1.0 - momentum * momentum) * shock
        prev_z = z
        ret = drift + local_sigma * z

        open_price = price
        close_price = open_price * math.exp(ret)
        body = abs(close_price - open_price)
        wick = (rng.random() * 0.9 + 0.1) * (body + open_price * local_sigma * 0.7)

        open_r = round(open_price, digits)
        close_r = round(close_price, digits)
        high_r = max(round(open_price + wick * rng.uniform(0.3, 1.0), digits), open_r, close_r)
        low_r = min(round(open_price - wick * rng.uniform(0.3, 1.0), digits), open_r, close_r)
        low_r = max(low_r, 1e-9)

        candles.append(
            Candle(
                time=bar_time,
                open=open_r,
                high=high_r,
                low=low_r,
                close=close_r,
                volume=float(rng.randint(500, 5000)),
            )
        )
        price = close_price

    return candles


def fetch_mt5(
    symbol: str,
    timeframe: str,
    bars: int,
    login: int = 0,
    password: str = "",
    server: str = "",
    path: str = "",
    *,
    drop_forming: bool = True,
    mt5_cfg=None,
) -> list[Candle]:
    """Recupere des bougies depuis MT5.

    Par defaut la derniere bougie (encore en formation) est ecartee pour ne
    jamais exposer une cloture non definitive au backtest.
    """
    from .config import MT5Config
    from .mt5_client import MT5Client

    tf_name = _MT5_TIMEFRAMES.get(timeframe)
    if tf_name is None:
        raise ValueError(f"Timeframe non supporte par MT5: {timeframe}")

    cfg = mt5_cfg or MT5Config(login=login, password=password, server=server, path=path)
    client = MT5Client(cfg, symbol, require_demo=False)
    try:
        mt5 = client.mt5
        mt5_tf = getattr(mt5, tf_name)
        rates = mt5.copy_rates_from_pos(client.symbol, mt5_tf, 0, int(bars) + 1)
        if rates is None or len(rates) == 0:
            raise RuntimeError(f"Aucune donnee MT5 pour {client.symbol} {timeframe}")

        rows = rates[:-1] if drop_forming else rates
        rows = rows[-int(bars) :]
        candles = [
            Candle(
                time=client.to_utc(int(row["time"])),
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=float(row["tick_volume"]),
            )
            for row in rows
        ]
        logger.info(
            "%d bougies recuperees depuis MT5 (%s %s)",
            len(candles),
            client.symbol,
            timeframe,
        )
        return _normalize_candles(candles)
    finally:
        client.shutdown()


def fetch_oanda(
    symbol: str,
    timeframe: str,
    bars: int,
    *,
    oanda_cfg=None,
) -> list[Candle]:
    """Recupere des bougies closes via l'API REST OANDA v20."""
    from .config import OandaConfig
    from .oanda import OandaClient

    cfg = oanda_cfg or OandaConfig()
    client = OandaClient(cfg, symbol, require_demo=False)
    try:
        candles = client.candles(timeframe, int(bars))
        if not candles:
            raise RuntimeError(f"Aucune donnee OANDA pour {client.symbol} {timeframe}")
        logger.info(
            "%d bougies recuperees depuis OANDA (%s %s)",
            len(candles),
            client.symbol,
            timeframe,
        )
        return _normalize_candles(candles)
    finally:
        client.shutdown()


def load_candles(cfg) -> list[Candle]:
    provider = cfg.data.provider
    if provider == "csv":
        candles = load_csv(cfg.data.csv_path)
    elif provider == "synthetic":
        candles = generate_synthetic(
            cfg.data.symbol,
            cfg.data.timeframe,
            cfg.data.bars,
            cfg.data.seed,
            cfg.data.start_price,
        )
    elif provider == "mt5":
        candles = fetch_mt5(
            cfg.data.symbol,
            cfg.data.timeframe,
            cfg.data.bars,
            cfg.mt5.login,
            cfg.mt5.password,
            cfg.mt5.server,
            cfg.mt5.path,
            mt5_cfg=cfg.mt5,
        )
    elif provider == "oanda":
        candles = fetch_oanda(
            cfg.data.symbol,
            cfg.data.timeframe,
            cfg.data.bars,
            oanda_cfg=cfg.oanda,
        )
    else:  # pragma: no cover - validation en amont
        raise ValueError(f"Provider inconnu: {provider}")

    if len(candles) < cfg.backtest.warmup_bars + 2:
        logger.warning(
            "Seulement %d bougies pour un warmup de %d : aucun trade possible.",
            len(candles),
            cfg.backtest.warmup_bars,
        )
    return candles
