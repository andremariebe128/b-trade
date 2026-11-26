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
import sys

import MetaTrader5 as mt5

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

    if not mt5.initialize(path=path):
        print(f"initialize a echoue : {mt5.last_error()}", file=sys.stderr)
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
