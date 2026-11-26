"""Interface en ligne de commande de B_Trade."""

from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
from pathlib import Path

from .backtest import run_backtest
from .config import Config, load_config
from .data import fetch_mt5, generate_synthetic, load_csv, load_candles, save_csv
from .live import run_live
from .mt5_client import MT5Client
from .oanda import OandaClient
from .optimize import grid_search
from .paper import run_paper
from .report import print_summary, write_reports
from .strategies import available_strategies
from .timeframes import normalize_timeframe

logger = logging.getLogger("btrade")


def _configure_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def setup_logging(verbose: bool = False, quiet: bool = False) -> None:
    level = logging.DEBUG if verbose else (logging.WARNING if quiet else logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(name)-16s | %(message)s",
        datefmt="%H:%M:%S",
        force=True,
    )
    logging.getLogger("btrade").setLevel(level)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="btrade",
        description="B_Trade - bot de trading Forex (backtest, paper trading, donnees MT5).",
    )
    parser.add_argument("-c", "--config", default="config.toml", help="fichier TOML (defaut: config.toml)")
    parser.add_argument("-v", "--verbose", action="store_true", help="logs detailles")
    parser.add_argument("-q", "--quiet", action="store_true", help="logs minimaux")

    # Les memes options sont acceptees apres la sous-commande.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-c", "--config", default=argparse.SUPPRESS, help="fichier TOML")
    common.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS)
    common.add_argument("-q", "--quiet", action="store_true", default=argparse.SUPPRESS)

    sub = parser.add_subparsers(dest="command", required=True)

    def add_overrides(p: argparse.ArgumentParser) -> None:
        p.add_argument("--symbol", help="paire (ex. EURUSD)")
        p.add_argument("--timeframe", help="M1, M5, M15, M30, H1, H4, D1")
        p.add_argument("--bars", type=int, help="nombre de bougies")
        p.add_argument("--seed", type=int, help="graine du generateur synthetique")
        p.add_argument("--strategy", help="nom de la strategie")

    p_backtest = sub.add_parser("backtest", parents=[common], help="executer un backtest")
    add_overrides(p_backtest)
    p_backtest.add_argument("--no-report", action="store_true", help="ne pas ecrire les rapports")

    p_paper = sub.add_parser("paper", parents=[common], help="lancer le paper trading (execution simulee)")
    add_overrides(p_paper)
    p_paper.add_argument("--max-bars", type=int, help="nombre de bougies en flux avant arret")
    p_paper.add_argument("--tick-seconds", type=float, help="delai entre deux bougies (replay)")
    p_paper.add_argument("--no-report", action="store_true", help="ne pas ecrire les rapports")

    p_data = sub.add_parser("data", parents=[common], help="recuperer / generer des donnees et les sauver en CSV")
    add_overrides(p_data)
    p_data.add_argument("--out", help="chemin CSV de sortie (defaut: data.csv_path)")

    sub.add_parser("strategies", parents=[common], help="lister les strategies disponibles")

    p_opt = sub.add_parser("optimize", parents=[common], help="recherche sur grille des parametres")
    add_overrides(p_opt)
    p_opt.add_argument("--top", type=int, default=10, help="nombre de resultats affiches")

    sub.add_parser("config", parents=[common], help="afficher la configuration resolue")

    p_mt5 = sub.add_parser("mt5", parents=[common], help="connexion et trading MetaTrader 5")
    mt5_sub = p_mt5.add_subparsers(dest="mt5_command", required=True)

    p_doctor = mt5_sub.add_parser("doctor", parents=[common], help="diagnostic complet de la connexion MT5")
    add_overrides(p_doctor)

    p_run = mt5_sub.add_parser("run", parents=[common], help="trader en direct (demo)")
    add_overrides(p_run)
    p_run.add_argument("--dry-run", action="store_true", help="signaux seulement, aucun ordre envoye")
    p_run.add_argument(
        "--live",
        action="store_true",
        help="forcer l'envoi d'ordres demo (ignore mt5.dry_run)",
    )
    p_run.add_argument(
        "--allow-real",
        action="store_true",
        help="autoriser un compte non-demo (DANGEREUX, desactive le garde-fou)",
    )
    p_run.add_argument("--max-bars", type=int, help="nombre de bougies en flux avant arret")
    p_run.add_argument("--no-report", action="store_true", help="ne pas ecrire les rapports")

    p_symbols = mt5_sub.add_parser("symbols", parents=[common], help="lister les symboles du terminal")
    p_symbols.add_argument("filter", nargs="?", default="", help="filtre texte (ex. EURUSD)")

    p_oanda = sub.add_parser("oanda", parents=[common], help="connexion et trading OANDA v20")
    oanda_sub = p_oanda.add_subparsers(dest="oanda_command", required=True)

    p_o_doctor = oanda_sub.add_parser("doctor", parents=[common], help="diagnostic du compte OANDA")
    add_overrides(p_o_doctor)

    p_o_run = oanda_sub.add_parser("run", parents=[common], help="trader sur un compte practice")
    add_overrides(p_o_run)
    p_o_run.add_argument("--dry-run", action="store_true", help="signaux seulement, aucun ordre envoye")
    p_o_run.add_argument(
        "--live",
        action="store_true",
        help="forcer l'envoi d'ordres practice (ignore oanda.dry_run)",
    )
    p_o_run.add_argument("--max-bars", type=int, help="nombre de bougies en flux avant arret")
    p_o_run.add_argument("--no-report", action="store_true", help="ne pas ecrire les rapports")

    return parser


def _apply_overrides(cfg: Config, args: argparse.Namespace) -> None:
    if getattr(args, "symbol", None):
        cfg.data.symbol = args.symbol
    if getattr(args, "timeframe", None):
        cfg.data.timeframe = args.timeframe
    if getattr(args, "bars", None):
        cfg.data.bars = args.bars
    if getattr(args, "seed", None) is not None:
        cfg.data.seed = args.seed
    if getattr(args, "strategy", None):
        cfg.strategy.name = args.strategy
    if getattr(args, "max_bars", None) is not None:
        cfg.paper.max_bars = args.max_bars
    if getattr(args, "tick_seconds", None) is not None:
        cfg.data.tick_seconds = args.tick_seconds
    if getattr(args, "dry_run", False):
        cfg.mt5.dry_run = True
    if getattr(args, "live", False):
        cfg.mt5.dry_run = False
    if getattr(args, "allow_real", False):
        cfg.mt5.demo_only = False
    cfg.data.timeframe = normalize_timeframe(cfg.data.timeframe)
    cfg.validate()


def _cmd_backtest(cfg: Config, args: argparse.Namespace) -> int:
    result = run_backtest(cfg)
    print_summary(result)
    if not args.no_report:
        paths = write_reports(result, cfg.report.out_dir)
        print(f" Rapport HTML : {paths['latest']}")
        if "trades" in paths:
            print(f" Trades CSV   : {paths['trades']}")
        if "metrics" in paths:
            print(f" Metriques    : {paths['metrics']}")
        print()
    return 0


def _cmd_paper(cfg: Config, args: argparse.Namespace) -> int:
    result = run_paper(cfg)
    print_summary(result)
    if not args.no_report:
        paths = write_reports(result, cfg.report.out_dir)
        print(f" Rapport HTML : {paths['latest']}")
        print()
    return 0


def _cmd_data(cfg: Config, args: argparse.Namespace) -> int:
    provider = cfg.data.provider
    if provider == "mt5":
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
        client = OandaClient(cfg.oanda, cfg.data.symbol, require_demo=False)
        try:
            candles = client.candles(cfg.data.timeframe, cfg.data.bars)
        finally:
            client.shutdown()
    elif provider == "csv":
        candles = load_csv(cfg.data.csv_path)
    else:
        candles = generate_synthetic(
            cfg.data.symbol,
            cfg.data.timeframe,
            cfg.data.bars,
            cfg.data.seed,
            cfg.data.start_price,
        )

    out = Path(args.out or cfg.data.csv_path)
    path = save_csv(candles, out)
    spread = sum(c.high - c.low for c in candles) / len(candles)
    print()
    print(f" Provider     : {provider}")
    print(f" Symbole      : {cfg.data.symbol} {cfg.data.timeframe}")
    print(f" Bougies      : {len(candles)}")
    print(f" Periode      : {candles[0].time:%Y-%m-%d %H:%M} -> {candles[-1].time:%Y-%m-%d %H:%M} UTC")
    print(f" Range moyen  : {spread:.6f}")
    print(f" Fichier      : {path.resolve()}")
    print()
    return 0


def _cmd_strategies(_cfg: Config, _args: argparse.Namespace) -> int:
    print()
    print(f" {len(available_strategies())} strategies disponibles")
    print("-" * 78)
    for strategy in available_strategies():
        print(f" {strategy.name:<16} {strategy.description}")
        print(f" {'':<16} defauts: {json.dumps(strategy.default_params, ensure_ascii=False)}")
        print()
    return 0


def _cmd_optimize(cfg: Config, args: argparse.Namespace) -> int:
    entries = grid_search(cfg, top=args.top)
    if not entries:
        print("Aucun resultat valide (verifiez la grille et min_trades).")
        return 1

    objective = cfg.optimize.objective
    print()
    print("=" * 100)
    print(f" Optimisation {cfg.strategy.name} | objectif: {objective} | {cfg.data.symbol} {cfg.data.timeframe}")
    print("-" * 100)
    header = f" {'#':>3}  {objective:>10}  {'trades':>6}  {'ret%':>8}  {'maxDD%':>7}  {'PF':>6}  parametres"
    print(header)
    print("-" * 100)
    for rank, entry in enumerate(entries, start=1):
        m = entry.metrics
        pf = m.get("profit_factor")
        pf_txt = "inf" if pf == float("inf") else f"{pf:.2f}" if isinstance(pf, (int, float)) else "-"
        print(
            f" {rank:>3}  {m.get(objective):>10.2f}  {m.get('trades', 0):>6}  "
            f"{m.get('return_pct', 0):>8.2f}  {m.get('max_drawdown_pct', 0):>7.2f}  "
            f"{pf_txt:>6}  {json.dumps(entry.params, ensure_ascii=False)}"
        )
    print("=" * 100)

    out_dir = Path(cfg.report.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"optimize_{cfg.strategy.name}.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["rank", *entries[0].metrics.keys(), "params"])
        for rank, entry in enumerate(entries, start=1):
            writer.writerow([rank, *entry.metrics.values(), json.dumps(entry.params)])
    print(f" Resultats complets : {csv_path}")
    print()
    return 0


def _cmd_config(cfg: Config, _args: argparse.Namespace) -> int:
    print(json.dumps(cfg.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _cmd_mt5_doctor(cfg: Config, _args: argparse.Namespace) -> int:
    client = MT5Client(cfg.mt5, cfg.data.symbol, require_demo=False)
    try:
        ai = client.account
        ti = client.terminal
        sn = client.symbol_snapshot()
        modes = {0: "FOK", 1: "IOC", 2: "RETURN"}
        filling = ", ".join(modes.get(m, str(m)) for m in sn["filling_modes"])

        print()
        print("=" * 78)
        print(" Diagnostic MetaTrader 5")
        print("=" * 78)
        print(f" Terminal      : {getattr(ti, 'name', '?')} (build {getattr(ti, 'build', '?')})")
        print(f" Chemin        : {getattr(ti, 'path', '?')}")
        print(f" Connecte      : {'oui' if getattr(ti, 'connected', False) else 'NON'}")
        print()
        print(f" Compte        : {getattr(ai, 'login', '?')}")
        print(f" Serveur       : {getattr(ai, 'server', '?')}")
        print(f" Courtier      : {getattr(ai, 'company', '?')}")
        print(f" Type          : {'DEMO' if client.is_demo else 'NON DEMO'}")
        print(f" Devise        : {getattr(ai, 'currency', '?')}")
        print(f" Levier        : 1:{getattr(ai, 'leverage', '?')}")
        print(f" Balance       : {float(getattr(ai, 'balance', 0.0)):.2f}")
        print(f" Equity        : {float(getattr(ai, 'equity', 0.0)):.2f}")
        print(f" Marge libre   : {float(getattr(ai, 'margin_free', 0.0)):.2f}")
        print()
        print(f" Symbole       : {sn['requested']} -> {sn['resolved']}")
        print(f" Digits / pip  : {sn['digits']} / {sn['pip_size']}")
        print(f" Contrat       : {sn['contract_size']}")
        print(f" Lots          : min {sn['min_lot']} | pas {sn['lot_step']} | max {sn['max_lot']}")
        print(f" Spread actuel : {sn['spread_pips']:.1f} pips" if sn["spread_pips"] is not None else " Spread actuel : n/a")
        print(f" Filling       : {filling}")
        print(f" Stops level   : {sn['stops_level']}")
        print()
        print(f" Fuseau serveur: UTC{client.server_utc_offset:+g}")
        print(f" Algo trading  : {'oui' if getattr(ai, 'trade_expert', True) else 'NON'}")
        print(f" Trading permis: {'oui' if getattr(ti, 'trade_allowed', True) else 'NON'}")
        print("=" * 78)

        if not client.is_demo:
            print(" ATTENTION : compte non-demo. B_Trade refusera de trader par defaut.")
        if not getattr(ai, "trade_expert", True):
            print(" ATTENTION : API / EA non autorises dans le terminal.")
        if not getattr(ti, "trade_allowed", True):
            print(" ATTENTION : le trading algorithmique est desactive dans le terminal.")
        print(" Pret pour le trading demo." if client.is_demo and getattr(ai, "trade_expert", True) else "")
        print()
        return 0
    finally:
        client.shutdown()


def _cmd_mt5_symbols(cfg: Config, args: argparse.Namespace) -> int:
    client = MT5Client(cfg.mt5, cfg.data.symbol, require_demo=False)
    try:
        needle = (args.filter or "").strip().upper()
        names = sorted(
            str(getattr(info, "name", ""))
            for info in (client.mt5.symbols_get() or [])
            if not needle or needle in str(getattr(info, "name", "")).upper()
        )
        print()
        for name in names[:200]:
            print(f" {name}")
        if len(names) > 200:
            print(f" ... ({len(names) - 200} de plus, affinez le filtre)")
        print(f"\n {len(names)} symbole(s) trouve(s).\n")
        return 0
    finally:
        client.shutdown()


def _cmd_mt5_run(cfg: Config, args: argparse.Namespace) -> int:
    dry_run = True if getattr(args, "dry_run", False) else cfg.mt5.dry_run
    result = run_live(cfg, dry_run=dry_run)
    print_summary(result)
    if not args.no_report:
        paths = write_reports(result, cfg.report.out_dir)
        print(f" Rapport HTML : {paths['latest']}")
        print()
    return 0


def _cmd_mt5(cfg: Config, args: argparse.Namespace) -> int:
    if args.mt5_command == "doctor":
        return _cmd_mt5_doctor(cfg, args)
    if args.mt5_command == "symbols":
        return _cmd_mt5_symbols(cfg, args)
    return _cmd_mt5_run(cfg, args)


def _cmd_oanda_doctor(cfg: Config, _args: argparse.Namespace) -> int:
    client = OandaClient(cfg.oanda, cfg.data.symbol, require_demo=False)
    try:
        account = client.account
        instrument = client.instrument
        try:
            bid, ask, tradeable = client.pricing()
            spread_pips = (ask - bid) / instrument.pip_size
        except RuntimeError as exc:
            bid = ask = spread_pips = None
            tradeable = False
            print(f" Prix indisponible : {exc}")
        trades = client.open_trades()

        print()
        print("=" * 78)
        print(" Diagnostic OANDA v20")
        print("=" * 78)
        print(f" Environnement : {'practice (demo)' if client.is_demo else 'LIVE'}")
        print(f" Compte        : {client.account_id}")
        print(f" Token         : {'oui' if client.token else 'NON'}")
        print(f" Devise        : {client.currency}")
        print(f" Levier        : 1:{client.leverage}")
        print(f" Balance       : {client.balance:.2f}")
        print(f" Equity (NAV)  : {client.equity:.2f}")
        print(f" Marge utilisee: {client.margin_used:.2f}")
        print(f" Marge libre   : {client.margin_free:.2f}")
        print(f" Trades ouverts: {account.get('openTradeCount', len(trades))}")
        print()
        print(f" Instrument    : {client.requested_symbol} -> {instrument.symbol}")
        print(f" Digits / pip  : {instrument.digits} / {instrument.pip_size}")
        print(f" Contrat       : {instrument.contract_size}")
        print(
            f" Lots          : min {instrument.min_lot} | pas {instrument.lot_step} "
            f"| max {instrument.max_lot}"
        )
        if bid is not None:
            print(f" Prix          : bid {bid:.5f} / ask {ask:.5f} ({spread_pips:.1f} pips)")
            print(f" Negociable    : {'oui' if tradeable else 'NON'}")
        for trade in trades:
            print(
                f" Trade {trade.get('id')} : {trade.get('currentUnits')} unites "
                f"@ {trade.get('price')} (depuis {trade.get('openTime')})"
            )
        print("=" * 78)
        if not client.is_demo:
            print(" ATTENTION : compte LIVE. B_Trade refusera de trader par defaut.")
        else:
            print(" Pret pour le trading practice." if client.token else " Token manquant.")
        print()
        return 0
    finally:
        client.shutdown()


def _cmd_oanda_run(cfg: Config, args: argparse.Namespace) -> int:
    if getattr(args, "live", False):
        cfg.oanda.dry_run = False
    cfg.data.provider = "oanda"
    dry_run = True if getattr(args, "dry_run", False) else cfg.oanda.dry_run
    result = run_live(cfg, dry_run=dry_run)
    print_summary(result)
    if not args.no_report:
        paths = write_reports(result, cfg.report.out_dir)
        print(f" Rapport HTML : {paths['latest']}")
        print()
    return 0


def _cmd_oanda(cfg: Config, args: argparse.Namespace) -> int:
    if args.oanda_command == "doctor":
        return _cmd_oanda_doctor(cfg, args)
    return _cmd_oanda_run(cfg, args)


COMMANDS = {
    "backtest": _cmd_backtest,
    "paper": _cmd_paper,
    "data": _cmd_data,
    "strategies": _cmd_strategies,
    "optimize": _cmd_optimize,
    "config": _cmd_config,
    "mt5": _cmd_mt5,
    "oanda": _cmd_oanda,
}


def main(argv: list[str] | None = None) -> int:
    _configure_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging(args.verbose, args.quiet)

    try:
        cfg = load_config(args.config)
    except (FileNotFoundError, ValueError) as exc:
        logger.error("Configuration invalide: %s", exc)
        return 2

    try:
        _apply_overrides(cfg, args)
        return COMMANDS[args.command](cfg, args)
    except KeyboardInterrupt:
        logger.warning("Interruption utilisateur.")
        return 130
    except (ValueError, RuntimeError, FileNotFoundError) as exc:
        logger.error("%s", exc)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
