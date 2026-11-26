"""Etat des deux instances MetaTrader 5 et des bots associes.

Affiche, pour chaque compte : connexion, solde, equity, marge libre,
positions ouvertes, derniere bougie M15 et etat du processus bot.
"""

from __future__ import annotations

import ctypes
import os
from datetime import datetime, timezone
from pathlib import Path

import MetaTrader5 as mt5

_STILL_ACTIVE = 259
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs"

ACCOUNTS = [
    ("10 USD", "486164348", Path(os.environ["LOCALAPPDATA"]) / "B_Trade/MT5-10usd/terminal64.exe"),
    ("1 000 USD", "486163218", Path(os.environ["LOCALAPPDATA"]) / "B_Trade/MT5-1000usd/terminal64.exe"),
]

TF = mt5.TIMEFRAME_M15


def process_alive(pid: int) -> bool:
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def bot_pid(name: str) -> int | None:
    pid_file = LOGS / f"bot_{name}.pid"
    if not pid_file.exists():
        return None
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
    except ValueError:
        return None
    return pid if process_alive(pid) else None


def tail(name: str, lines: int = 6) -> list[str]:
    log = LOGS / f"bot_{name}.log"
    if not log.exists():
        return []
    content = log.read_text(encoding="utf-8", errors="replace").splitlines()
    return content[-lines:]


def show(label: str, login: str, terminal: Path, bot: str) -> None:
    print("=" * 78)
    print(f" {label}  |  compte {login}")
    print("=" * 78)

    if not terminal.exists():
        print(f" terminal absent : {terminal}")
        print()
        return
    if not mt5.initialize(path=str(terminal)):
        print(f" connexion impossible : {mt5.last_error()}")
        print()
        return

    try:
        ai = mt5.account_info()
        ti = mt5.terminal_info()
        if ai is None:
            print(" aucun compte connecte")
            print()
            return

        print(f" terminal connecte : {'oui' if ti.connected else 'NON'}"
              f" | algo trading : {'oui' if ti.trade_allowed else 'NON'}")
        print(f" solde : {ai.balance:.2f} {ai.currency}"
              f" | equity : {ai.equity:.2f}"
              f" | marge libre : {ai.margin_free:.2f}"
              f" | levier 1:{ai.leverage}")

        positions = mt5.positions_get(symbol="EURUSDm") or []
        if not positions:
            print(" position : aucune")
        for p in positions:
            direction = "LONG" if p.type == 0 else "SHORT"
            print(f" position : {direction} {p.volume:.2f} lots @ {p.price_open:.5f}"
                  f" | SL {p.sl:.5f} | TP {p.tp:.5f}"
                  f" | PnL {p.profit:+.2f} | ticket {p.ticket}")

        tick = mt5.symbol_info_tick("EURUSDm")
        if tick is not None and tick.bid:
            print(f" prix : bid {tick.bid:.5f} / ask {tick.ask:.5f}"
                  f" | spread {(tick.ask - tick.bid) / 0.0001:.1f} pips")

        rates = mt5.copy_rates_from_pos("EURUSDm", TF, 0, 2)
        if rates is not None and len(rates):
            last = rates[-2] if len(rates) > 1 else rates[-1]
            bar = datetime.fromtimestamp(int(last["time"]), tz=timezone.utc)
            print(f" derniere bougie M15 close : {bar:%Y-%m-%d %H:%M} UTC"
                  f" | close {float(last['close']):.5f}")

        pid = bot_pid(bot)
        print(f" bot : {'en cours (pid ' + str(pid) + ')' if pid else 'ARRETE'}")

        for line in tail(bot):
            print(f"   | {line}")
    finally:
        mt5.shutdown()
    print()


def main() -> int:
    print()
    for label, login, terminal in ACCOUNTS:
        show(label, login, terminal, "10usd" if login == "486164348" else "1000usd")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
