"""Flux de bougies pour le paper trading et le live (replay, synthetique, MT5)."""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from typing import Iterator

from .config import MT5Config
from .data import _MT5_TIMEFRAMES, generate_synthetic, load_csv
from .models import Candle
from .mt5_client import MT5Client
from .oanda import OandaClient

logger = logging.getLogger(__name__)


class Feed(ABC):
    @abstractmethod
    def history(self) -> list[Candle]:
        """Bougies deja closes servant au warmup."""

    @abstractmethod
    def stream(self) -> Iterator[Candle]:
        """Bougies closes au fil de l'eau."""

    def close(self) -> None:
        return None


class ReplayFeed(Feed):
    def __init__(self, candles: list[Candle], history_bars: int, tick_seconds: float = 0.5) -> None:
        if len(candles) < history_bars + 1:
            raise ValueError(
                f"Pas assez de bougies ({len(candles)}) pour un warmup de {history_bars} + flux"
            )
        self.candles = candles
        self.history_bars = history_bars
        self.tick_seconds = max(0.0, tick_seconds)

    def history(self) -> list[Candle]:
        return self.candles[: self.history_bars]

    def stream(self) -> Iterator[Candle]:
        for candle in self.candles[self.history_bars :]:
            if self.tick_seconds > 0:
                time.sleep(self.tick_seconds)
            yield candle


class SyntheticFeed(ReplayFeed):
    """Rejoue un marche synthetique comme s'il arrivait en temps reel."""

    def __init__(
        self,
        symbol: str,
        timeframe: str,
        history_bars: int,
        tick_seconds: float = 0.5,
        seed: int = 42,
        start_price: float | None = None,
        stream_bars: int = 5_000,
    ) -> None:
        candles = generate_synthetic(
            symbol,
            timeframe,
            bars=history_bars + stream_bars,
            seed=seed,
            start_price=start_price,
        )
        super().__init__(candles, history_bars, tick_seconds)


class MT5Feed(Feed):
    """Bougies closes lues depuis le terminal MetaTrader 5.

    La derniere bougie renvoyee par MT5 est encore en formation : elle est
    systematiquement ecartee pour eviter toute anticipation.
    """

    def __init__(
        self,
        symbol: str,
        timeframe: str,
        history_bars: int,
        poll_seconds: float = 5.0,
        login: int = 0,
        password: str = "",
        server: str = "",
        path: str = "",
        *,
        client: MT5Client | None = None,
        owns_client: bool | None = None,
    ) -> None:
        tf_name = _MT5_TIMEFRAMES.get(timeframe)
        if tf_name is None:
            raise ValueError(f"Timeframe non supporte par MT5: {timeframe}")

        self._owns_client = (client is None) if owns_client is None else owns_client
        if client is None:
            cfg = MT5Config(login=login, password=password, server=server, path=path)
            client = MT5Client(cfg, symbol, require_demo=False)
        self.client = client
        self.mt5 = client.mt5
        self.tf = getattr(self.mt5, tf_name)
        self.symbol = client.symbol
        self.timeframe = timeframe
        self.history_bars = history_bars
        self.poll_seconds = max(0.5, poll_seconds)
        self._tz_offset = client.server_utc_offset

        self._history = self._fetch_closed(history_bars)
        if not self._history:
            if self._owns_client:
                client.shutdown()
            raise RuntimeError(f"Aucune donnee MT5 pour {self.symbol} {timeframe}")
        self.last_time = self._history[-1].time
        logger.info(
            "MT5 pret : %s %s, %d bougies de warmup, fuseau serveur UTC%+g",
            self.symbol,
            timeframe,
            len(self._history),
            self._tz_offset,
        )

    def _candle(self, row) -> Candle:
        return Candle(
            time=self.client.to_utc(int(row["time"])),
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row["tick_volume"]),
        )

    def _fetch_closed(self, count: int) -> list[Candle]:
        """Recupere ``count`` bougies closes (la bougie en cours est ecartee)."""
        rates = self.mt5.copy_rates_from_pos(self.symbol, self.tf, 0, int(count) + 1)
        if rates is None or len(rates) == 0:
            return []
        rows = rates[:-1]
        return [self._candle(row) for row in rows[-int(count) :]]

    def history(self) -> list[Candle]:
        return self._history

    def latest(self, count: int = 1) -> list[Candle]:
        """Dernieres bougies closes, relues a la demande (mode un passage)."""
        return self._fetch_closed(count)

    def stream(self) -> Iterator[Candle]:
        misses = 0
        while True:
            time.sleep(self.poll_seconds)
            rates = self.mt5.copy_rates_from_pos(self.symbol, self.tf, 0, 4)
            if rates is None or len(rates) == 0:
                misses += 1
                if misses % 12 == 0:
                    logger.warning(
                        "Aucune bougie MT5 depuis %d cycles (marche ferme ou connexion perdue).",
                        misses,
                    )
                continue
            misses = 0
            for row in rates[:-1]:
                candle = self._candle(row)
                if candle.time > self.last_time:
                    self.last_time = candle.time
                    yield candle

    def close(self) -> None:
        if self._owns_client:
            self.client.shutdown()


class OandaFeed(Feed):
    """Bougies closes lues via l'API REST OANDA v20.

    Comme pour MT5, la bougie en formation (``complete: false``) est ecartee
    par le client : le bot ne peut donc pas anticiper la cloture.
    """

    def __init__(
        self,
        symbol: str,
        timeframe: str,
        history_bars: int,
        poll_seconds: float = 5.0,
        *,
        client: OandaClient,
    ) -> None:
        self.client = client
        self.symbol = client.symbol
        self.timeframe = timeframe.upper()
        self.history_bars = max(1, int(history_bars))
        self.poll_seconds = max(0.5, float(poll_seconds))
        self._history = self.client.candles(self.timeframe, self.history_bars)
        if not self._history:
            raise RuntimeError(
                f"Aucune bougie OANDA pour {self.symbol} {self.timeframe} (marche ferme ?)"
            )
        self.last_time = self._history[-1].time
        logger.info(
            "OANDA pret : %s %s, %d bougies de warmup",
            self.symbol,
            self.timeframe,
            len(self._history),
        )

    def history(self) -> list[Candle]:
        return self._history

    def latest(self, count: int = 1) -> list[Candle]:
        return self.client.candles(self.timeframe, max(1, int(count)))

    def stream(self) -> Iterator[Candle]:
        misses = 0
        while True:
            time.sleep(self.poll_seconds)
            try:
                candles = self.client.candles(self.timeframe, 10)
            except Exception as exc:  # marche ferme, reseau, maintenance
                misses += 1
                if misses % 12 == 0:
                    logger.warning("Aucune bougie OANDA depuis %d cycles: %s", misses, exc)
                continue
            if not candles:
                misses += 1
                if misses % 12 == 0:
                    logger.warning(
                        "Aucune bougie OANDA depuis %d cycles (marche ferme ?).", misses
                    )
                continue
            misses = 0
            for candle in candles:
                if self.last_time is None or candle.time > self.last_time:
                    self.last_time = candle.time
                    yield candle

    def close(self) -> None:
        return None


def build_feed(cfg, history_bars: int) -> Feed:
    provider = cfg.data.provider
    if provider == "csv":
        candles = load_csv(cfg.data.csv_path)
        return ReplayFeed(candles, history_bars, cfg.data.tick_seconds)
    if provider == "synthetic":
        return SyntheticFeed(
            cfg.data.symbol,
            cfg.data.timeframe,
            history_bars,
            cfg.data.tick_seconds,
            cfg.data.seed,
            cfg.data.start_price,
        )
    if provider == "mt5":
        client = MT5Client(cfg.mt5, cfg.data.symbol, require_demo=False)
        return MT5Feed(
            cfg.data.symbol,
            cfg.data.timeframe,
            history_bars,
            max(0.5, cfg.mt5.poll_seconds),
            client=client,
            owns_client=True,
        )
    if provider == "oanda":
        client = OandaClient(cfg.oanda, cfg.data.symbol, require_demo=False)
        return OandaFeed(
            cfg.data.symbol,
            cfg.data.timeframe,
            history_bars,
            max(0.5, cfg.paper.poll_seconds),
            client=client,
        )
    raise ValueError(f"Provider inconnu: {provider}")
