"""Superviseur du bot demo : relance la session en cas d'erreur (H24).

Le superviseur tourne dans un seul processus : si la session live leve une
exception (deconnexion du terminal, tick indisponible, requote repetee...),
il attend quelques secondes puis redemarre. La position eventuellement
ouverte est retrouvee au demarrage suivant grace a l'adoption par magic.

Usage :
    python -u scripts/supervise.py configs/live_10usd.toml
    python -u scripts/supervise.py configs/live_10usd.toml --dry-run
"""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from btrade.cli import setup_logging  # noqa: E402
from btrade.config import load_config  # noqa: E402
from btrade.live import run_live  # noqa: E402
from btrade.timeframes import normalize_timeframe  # noqa: E402

logger = logging.getLogger("btrade.supervise")

MIN_DELAY = 30.0


def _running_terminals() -> set[str]:
    """Chemins des terminaux MetaTrader 5 en cours d'execution."""
    try:
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-Process terminal64 -ErrorAction SilentlyContinue).Path",
            ],
            capture_output=True,
            text=True,
            timeout=25,
        )
    except Exception:  # pragma: no cover - best effort
        return set()
    return {line.strip().lower() for line in result.stdout.splitlines() if line.strip()}


def ensure_terminal(path: str) -> None:
    """Demarre le terminal portable du compte s'il n'est pas deja lance.

    MT5 doit etre demarre avec /portable : sinon il ouvrirait le dossier de
    donnees global et se connecterait au mauvais compte.
    """
    if not path:
        return
    target = str(Path(path).resolve()).lower()
    if target in _running_terminals():
        return
    logger.info("Terminal MetaTrader absent, demarrage : %s", path)
    subprocess.Popen([path, "/portable"], close_fds=True)
    time.sleep(20)


def main() -> int:
    parser = argparse.ArgumentParser(description="Superviseur du bot demo B_Trade")
    parser.add_argument("config", help="fichier TOML")
    parser.add_argument("--dry-run", action="store_true", help="aucun ordre envoye")
    parser.add_argument(
        "--no-terminal",
        action="store_true",
        help="ne pas demarrer automatiquement le terminal MetaTrader",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=30.0,
        help="delai (secondes) entre deux tentatives apres erreur",
    )
    args = parser.parse_args()

    setup_logging()
    cfg = load_config(args.config)
    cfg.data.timeframe = normalize_timeframe(cfg.data.timeframe)
    cfg.validate()

    dry_run = True if args.dry_run else None
    attempt = 0

    while True:
        attempt += 1
        started = time.monotonic()
        logger.info("=== Demarrage de la session (tentative %d) ===", attempt)
        try:
            if not args.no_terminal:
                ensure_terminal(cfg.mt5.path)
            run_live(cfg, dry_run=dry_run)
            logger.warning("La session s'est terminee sans erreur.")
        except KeyboardInterrupt:
            logger.warning("Arret demande par l'utilisateur.")
            return 0
        except Exception:
            logger.exception("Session interrompue par une erreur")

        # Une session qui tombe en moins d'une minute signale un probleme
        # persistant : on attend au moins MIN_DELAY pour ne pas boucler.
        delay = max(args.delay, MIN_DELAY) if time.monotonic() - started < 60 else args.delay
        logger.info("Nouvelle tentative dans %.0f secondes", delay)
        try:
            time.sleep(delay)
        except KeyboardInterrupt:
            logger.warning("Arret demande par l'utilisateur.")
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
