"""Application Render : serveur HTTP de sante + bot OANDA en arriere-plan.

Render (plan gratuit) endort un service web apres 15 minutes sans requete
*entrante*. Le bot tourne dans un thread, mais cela ne suffit pas a empecher
la mise en veille : un ping externe (UptimeRobot, cron-job.org) doit appeler
``/health`` toutes les 5 a 10 minutes.

Le serveur repond toujours 200, meme si le bot est en erreur : Render doit
pouvoir demarrer le service et laisser la boucle se reconnecter.

Usage locale :
    python -u scripts/render_app.py
    # puis http://localhost:10000/health
"""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from btrade.cli import setup_logging  # noqa: E402
from btrade.config import load_config  # noqa: E402
from btrade.live import run_live  # noqa: E402

logger = logging.getLogger("btrade.render")

CONFIG_PATH = os.environ.get(
    "BTRADE_CONFIG", str(ROOT / "configs" / "oanda_demo_1000usd.toml")
)

_STATE_LOCK = threading.Lock()
_STATE: dict = {
    "service": "btrade-oanda",
    "status": "starting",
    "phase": "init",
    "config": CONFIG_PATH,
    "started_at": None,
    "last_update": None,
    "last_candle": None,
    "equity": None,
    "position": None,
    "cycles": 0,
    "restarts": 0,
    "last_error": None,
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _update(**values) -> None:
    with _STATE_LOCK:
        _STATE.update(values)
        _STATE["last_update"] = _now()


def _snapshot() -> dict:
    with _STATE_LOCK:
        return dict(_STATE)


class BotThread(threading.Thread):
    """Boucle live avec reconnexion automatique."""

    def __init__(self) -> None:
        super().__init__(name="btrade-bot", daemon=True)
        self.stop_event = threading.Event()

    def run(self) -> None:  # pragma: no cover - depend du reseau et du marche
        backoff = 30
        while not self.stop_event.is_set():
            try:
                _update(status="starting", phase="warmup", last_error=None)
                cfg = load_config(CONFIG_PATH)
                # Le service Render ne fait que de l'OANDA (Linux, pas de MT5).
                cfg.data.provider = "oanda"
                cfg.validate()
                logger.info(
                    "Demarrage du bot | compte %s | %s %s | strategie %s",
                    cfg.oanda.account_id or os.environ.get("OANDA_ACCOUNT_ID", "?"),
                    cfg.data.symbol,
                    cfg.data.timeframe,
                    cfg.strategy.name,
                )
                result = run_live(cfg, status=_update)
                if _snapshot().get("status") == "halted":
                    # Drawdown max atteint : ne JAMAIS relancer automatiquement.
                    # Une nouvelle session repartirait d'un pic d'equity remis a
                    # zero et neutraliserait le kill switch. Pour reprendre :
                    # analyser, puis redeployer / redemarrer le service a la main.
                    _update(
                        status="halted",
                        phase="halted",
                        equity=round(result.final_equity, 2),
                        last_error="Drawdown max atteint : trading arrete. "
                        "Redemarrage manuel requis.",
                    )
                    logger.critical(
                        "Drawdown max atteint : bot ARRETE, pas de relance auto."
                    )
                    return
                _update(
                    status="stopped",
                    phase="idle",
                    equity=round(result.final_equity, 2),
                    last_candle=result.end.isoformat() if result.end else None,
                )
                logger.warning(
                    "Boucle live terminee (drawdown ou limite de bougies). "
                    "Redemarrage dans %d s.",
                    backoff,
                )
            except Exception as exc:
                logger.exception("Erreur de la boucle live")
                with _STATE_LOCK:
                    restarts = int(_STATE.get("restarts", 0)) + 1
                _update(
                    status="error",
                    phase="idle",
                    restarts=restarts,
                    last_error=f"{type(exc).__name__}: {exc}",
                )
                backoff = min(int(backoff * 1.5), 300)

            if self.stop_event.wait(backoff):
                break
            backoff = 30


class HealthHandler(BaseHTTPRequestHandler):
    server_version = "B_Trade/1.0"

    def do_GET(self) -> None:  # noqa: N802 - API http.server
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path in ("/health", "/healthz", "/ping"):
            self._json(200, {"status": "ok", "bot": _snapshot()})
        elif path == "/":
            self._json(
                200,
                {
                    "service": "B_Trade",
                    "message": "Bot OANDA v20 en arriere-plan",
                    "health": "/health",
                    "bot": _snapshot(),
                },
            )
        else:
            self._json(404, {"error": "not found", "paths": ["/", "/health"]})

    def do_HEAD(self) -> None:  # noqa: N802 - API http.server
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:
        logger.debug("%s - %s", self.address_string(), fmt % args)


def main() -> int:
    setup_logging()
    port = int(os.environ.get("PORT", "10000"))
    host = os.environ.get("HOST", "0.0.0.0")

    _update(started_at=_now(), status="starting", phase="init")
    bot = BotThread()
    bot.start()

    server = ThreadingHTTPServer((host, port), HealthHandler)
    server.daemon_threads = True
    logger.info("Serveur HTTP sur %s:%d | config %s", host, port, CONFIG_PATH)

    def _shutdown(signum, _frame) -> None:
        logger.info("Signal %s recu, arret du service.", signum)
        bot.stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    try:
        signal.signal(signal.SIGTERM, _shutdown)
        signal.signal(signal.SIGINT, _shutdown)
    except (AttributeError, ValueError):  # pragma: no cover - plateforme exotique
        pass

    try:
        server.serve_forever(poll_interval=1.0)
    except KeyboardInterrupt:  # pragma: no cover - arret manuel
        logger.info("Interruption clavier.")
    finally:
        bot.stop_event.set()
        server.server_close()
        logger.info("Service arrete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
