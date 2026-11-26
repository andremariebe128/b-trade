"""Connexion initiale d'un terminal MetaTrader 5 neuf (CI / VPS).

Sur un terminal qui n'a jamais vu le compte, `mt5.initialize` sans
identifiants ne peut pas se connecter. Ce script effectue une fois le
`mt5.login`, ce qui enregistre le compte dans le terminal portable. Le
workflow redemarre ensuite le terminal et reactive l'algo trading.

Variables d'environnement attendues :
    BTRADE_MT5_PATH      chemin du terminal64.exe
    BTRADE_MT5_LOGIN     numero de compte
    BTRADE_MT5_PASSWORD  mot de passe du compte demo
    BTRADE_MT5_SERVER    nom du serveur (ex. Exness-MT5Trial10)
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

import MetaTrader5 as mt5

ATTEMPTS = 3
INIT_TIMEOUT_MS = 120_000  # defaut MT5 : 60 s, trop court au premier demarrage

REQUIRED = ("BTRADE_MT5_PATH", "BTRADE_MT5_LOGIN", "BTRADE_MT5_PASSWORD", "BTRADE_MT5_SERVER")


def main() -> int:
    missing = [name for name in REQUIRED if not os.environ.get(name)]
    if missing:
        print("Variables manquantes : " + ", ".join(missing), file=sys.stderr)
        return 2

    path = os.environ["BTRADE_MT5_PATH"]
    login = int(os.environ["BTRADE_MT5_LOGIN"])
    password = os.environ["BTRADE_MT5_PASSWORD"]
    server = os.environ["BTRADE_MT5_SERVER"]

    # Python lance LUI-MEME le terminal, en mode portable (donnees dans le dossier
    # du terminal) et avec les identifiants : c'est la methode la plus fiable sur un
    # serveur sans bureau. Un terminal deja lance (reste d'un essai precedent) est
    # arrete d'abord, car il provoque des « IPC timeout » (-10005).
    last_error = None
    for attempt in range(1, ATTEMPTS + 1):
        subprocess.run(["taskkill", "/F", "/IM", "terminal64.exe"], capture_output=True)
        time.sleep(3)
        if mt5.initialize(
            path=path,
            login=login,
            password=password,
            server=server,
            timeout=INIT_TIMEOUT_MS,
            portable=True,
        ):
            last_error = None
            break
        last_error = mt5.last_error()
        print(f"initialize a echoue (essai {attempt}/{ATTEMPTS}) : {last_error}", file=sys.stderr)
        mt5.shutdown()
        time.sleep(10)
    if last_error is not None:
        return 1

    try:
        ok = mt5.login(login, password=password, server=server)
        if not ok:
            print(f"login {login} a echoue : {mt5.last_error()}", file=sys.stderr)
            return 1
        account = mt5.account_info()
        if account is None:
            print("Aucun compte connecte apres login.", file=sys.stderr)
            return 1
        print(
            f"Connecte : compte {account.login} | {account.server} | "
            f"balance {account.balance:.2f} {account.currency} | levier 1:{account.leverage}"
        )
    finally:
        mt5.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
