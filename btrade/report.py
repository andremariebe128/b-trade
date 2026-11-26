"""Rapports : resume console, HTML autonome, CSV et JSON."""

from __future__ import annotations

import csv
import html
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from .results import RunResult

logger = logging.getLogger(__name__)

METRIC_LABELS = [
    ("initial_balance", "Solde initial"),
    ("final_equity", "Equity finale"),
    ("net_profit", "Profit net"),
    ("return_pct", "Rendement"),
    ("cagr_pct", "CAGR"),
    ("max_drawdown_pct", "Drawdown max"),
    ("max_drawdown_abs", "Drawdown max (valeur)"),
    ("sharpe", "Sharpe"),
    ("sortino", "Sortino"),
    ("calmar", "Calmar"),
    ("recovery_factor", "Recovery factor"),
    ("trades", "Nombre de trades"),
    ("win_rate_pct", "Taux de reussite"),
    ("profit_factor", "Profit factor"),
    ("expectancy", "Esperance / trade"),
    ("avg_win", "Gain moyen"),
    ("avg_loss", "Perte moyenne"),
    ("payoff_ratio", "Ratio gain/perte"),
    ("gross_profit", "Gains bruts"),
    ("gross_loss", "Pertes brutes"),
    ("best_trade", "Meilleur trade"),
    ("worst_trade", "Pire trade"),
    ("max_win_streak", "Serie gagnante max"),
    ("max_loss_streak", "Serie perdante max"),
    ("avg_duration_hours", "Duree moyenne (h)"),
]

_PCT_KEYS = {"return_pct", "cagr_pct", "max_drawdown_pct", "win_rate_pct"}
_SIGNED_PCT = {"return_pct", "cagr_pct"}
_TXT_KEYS = {"trades", "max_win_streak", "max_loss_streak"}
_MONEY_KEYS = {
    "initial_balance", "final_equity", "net_profit", "max_drawdown_abs",
    "expectancy", "avg_win", "avg_loss", "gross_profit", "gross_loss",
    "best_trade", "worst_trade",
}
_SIGNED_MONEY = {
    "net_profit", "expectancy", "avg_win", "avg_loss",
    "gross_profit", "gross_loss", "best_trade", "worst_trade",
}


def _fmt(value, key: str = "", currency: str = "") -> str:
    if value is None:
        return "-"
    if isinstance(value, float) and value == float("inf"):
        return "inf"
    if key in _TXT_KEYS:
        return f"{int(value)}"
    if key in _PCT_KEYS:
        if key in _SIGNED_PCT and value:
            return f"{value:+.2f} %"
        return f"{value:.2f} %"
    if key in _MONEY_KEYS:
        if key in _SIGNED_MONEY:
            return f"{value:+,.2f} {currency}".replace(",", " ")
        return f"{value:,.2f} {currency}".replace(",", " ")
    if isinstance(value, int):
        return f"{value}"
    return f"{value:,.2f}".replace(",", " ")


def print_summary(result: RunResult) -> None:
    m = result.metrics
    currency = result.config.get("account", {}).get("currency", "")
    line = "=" * 78
    print()
    print(line)
    print(f" B_Trade | {result.mode.upper()} | {result.symbol} {result.timeframe} | strategie: {result.strategy}")
    print(f" Parametres : {result.params}")
    print(f" Periode    : {result.start:%Y-%m-%d %H:%M} -> {result.end:%Y-%m-%d %H:%M} UTC")
    print(f" Bougies    : {len(result.equity_curve)}")
    print("-" * 78)
    rows = [
        ("Solde initial", _fmt(m.get("initial_balance"), "initial_balance", currency)),
        ("Equity finale", _fmt(m.get("final_equity"), "final_equity", currency)),
        ("Profit net", _fmt(m.get("net_profit"), "net_profit", currency)),
        ("Rendement", _fmt(m.get("return_pct"), "return_pct")),
        ("CAGR", _fmt(m.get("cagr_pct"), "cagr_pct")),
        ("Drawdown max", _fmt(m.get("max_drawdown_pct"), "max_drawdown_pct")),
        ("Sharpe", _fmt(m.get("sharpe"))),
        ("Sortino", _fmt(m.get("sortino"))),
        ("Calmar", _fmt(m.get("calmar"))),
        ("Trades", _fmt(m.get("trades"), "trades")),
        ("Taux de reussite", _fmt(m.get("win_rate_pct"), "win_rate_pct")),
        ("Profit factor", _fmt(m.get("profit_factor"))),
        ("Esperance / trade", _fmt(m.get("expectancy"), "expectancy", currency)),
    ]
    width = max(len(label) for label, _ in rows) + 2
    for i in range(0, len(rows), 2):
        left = rows[i]
        right = rows[i + 1] if i + 1 < len(rows) else ("", "")
        print(f" {left[0]:<{width}}{left[1]:>18}    {right[0]:<{width}}{right[1]:>18}")
    print("-" * 78)
    print(
        f" Detail trades : gagnants {m.get('max_win_streak', 0)} serie max | "
        f"perdants {m.get('max_loss_streak', 0)} serie max | "
        f"duree moyenne {_fmt(m.get('avg_duration_hours'))} h"
    )
    print(line)
    print()


# --------------------------------------------------------------------- charts
def _svg_chart(
    values: list[float],
    *,
    extra: list[float] | None = None,
    width: int = 1100,
    height: int = 300,
    color: str = "#38bdf8",
    fill: str = "rgba(56,189,248,0.18)",
    zero_line: bool = False,
) -> str:
    if not values:
        return '<p class="muted">Pas de donnees.</p>'

    step = max(1, len(values) // 900)
    series = values[::step]
    if series[-1] != values[-1]:
        series.append(values[-1])

    lo = min(series)
    hi = max(series)
    if zero_line:
        lo = min(lo, 0.0)
        hi = max(hi, 0.0)
    if hi - lo < 1e-9:
        hi, lo = hi + 1.0, lo - 1.0
    pad = (hi - lo) * 0.08
    lo -= pad
    hi += pad
    span = hi - lo

    left, top, right, bottom = 78, 18, 18, 34
    plot_w = width - left - right
    plot_h = height - top - bottom
    n = len(series)

    def x_at(i: int) -> float:
        return left + (plot_w * i / (n - 1) if n > 1 else 0.0)

    def y_at(v: float) -> float:
        return top + (hi - v) / span * plot_h

    points = " ".join(f"{x_at(i):.1f},{y_at(v):.1f}" for i, v in enumerate(series))
    base_y = y_at(0.0) if zero_line else top + plot_h
    area = (
        f"M {left:.1f},{base_y:.1f} L "
        + " L ".join(f"{x_at(i):.1f},{y_at(v):.1f}" for i, v in enumerate(series))
        + f" L {left + plot_w:.1f},{base_y:.1f} Z"
    )

    grid_parts = []
    for k in range(5):
        value = hi - span * k / 4
        y = y_at(value)
        grid_parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{left + plot_w}" y2="{y:.1f}" '
            f'stroke="rgba(148,163,184,0.16)" stroke-width="1"/>'
            f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end" '
            f'font-size="11" fill="#94a3b8">{value:,.2f}</text>'.replace(",", " ")
        )

    if extra:
        extra_step = max(1, len(extra) // 20)
        for i in range(0, len(extra), extra_step):
            x = x_at(i)
            grid_parts.append(
                f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top + plot_h}" '
                f'stroke="rgba(148,163,184,0.10)" stroke-width="1"/>'
            )

    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" preserveAspectRatio="none" role="img">'
        + "".join(grid_parts)
        + f'<path d="{area}" fill="{fill}" stroke="none"/>'
        + f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="2"/>'
        + "</svg>"
    )


def _metric_cards(result: RunResult) -> str:
    m = result.metrics
    currency = result.config.get("account", {}).get("currency", "")
    cards = [
        ("Rendement", _fmt(m.get("return_pct"), "return_pct"), "pos" if (m.get("return_pct") or 0) >= 0 else "neg"),
        ("CAGR", _fmt(m.get("cagr_pct"), "cagr_pct"), "pos" if (m.get("cagr_pct") or 0) >= 0 else "neg"),
        ("Drawdown max", _fmt(m.get("max_drawdown_pct"), "max_drawdown_pct"), "neg"),
        ("Sharpe", _fmt(m.get("sharpe")), "neutral"),
        ("Profit factor", _fmt(m.get("profit_factor")), "neutral"),
        ("Taux de reussite", _fmt(m.get("win_rate_pct"), "win_rate_pct"), "neutral"),
        ("Trades", _fmt(m.get("trades"), "trades"), "neutral"),
        ("Equity finale", _fmt(m.get("final_equity"), "final_equity", currency), "neutral"),
    ]
    return "".join(
        f'<div class="card"><div class="card-label">{html.escape(label)}</div>'
        f'<div class="card-value {cls}">{html.escape(str(value))}</div></div>'
        for label, value, cls in cards
    )


def _trades_table(result: RunResult, limit: int = 300) -> str:
    if not result.trades:
        return '<p class="muted">Aucun trade.</p>'
    trades = result.trades[-limit:]
    rows = []
    for t in reversed(trades):
        cls = "pos" if t.net_pnl >= 0 else "neg"
        rows.append(
            "<tr>"
            f"<td>{t.entry_time:%Y-%m-%d %H:%M}</td>"
            f"<td>{t.direction.label}</td>"
            f"<td>{t.lots:.2f}</td>"
            f"<td>{t.entry_price}</td>"
            f"<td>{t.exit_price}</td>"
            f'<td class="{cls}">{t.pips:+.1f}</td>'
            f'<td class="{cls}">{t.net_pnl:+,.2f}</td>'.replace(",", " ")
            + f"<td>{html.escape(t.reason_out)}</td>"
            "</tr>"
        )
    return (
        "<table><thead><tr>"
        "<th>Entree</th><th>Sens</th><th>Lots</th><th>Prix entree</th><th>Prix sortie</th>"
        "<th>Pips</th><th>PnL net</th><th>Motif sortie</th>"
        "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
        + (f'<p class="muted">Les {limit} trades les plus recents sont affiches.</p>' if len(result.trades) > limit else "")
    )


def _metrics_table(result: RunResult) -> str:
    currency = result.config.get("account", {}).get("currency", "")
    rows = []
    for key, label in METRIC_LABELS:
        if key not in result.metrics:
            continue
        rows.append(
            f"<tr><th>{html.escape(label)}</th><td>{html.escape(_fmt(result.metrics[key], key, currency))}</td></tr>"
        )
    return "<table class='kv'><tbody>" + "".join(rows) + "</tbody></table>"


def _details(result: RunResult) -> str:
    config = json.dumps(result.config, indent=2, ensure_ascii=False, default=str)
    params = json.dumps(result.params, indent=2, ensure_ascii=False)
    return (
        "<details><summary>Parametres de la strategie</summary>"
        f"<pre>{html.escape(params)}</pre></details>"
        "<details><summary>Configuration complete</summary>"
        f"<pre>{html.escape(config)}</pre></details>"
    )


# ----------------------------------------------------------------------- html
def render_html(result: RunResult) -> str:
    equity_values = result.metrics.get("_equity_values", [])
    drawdowns = result.metrics.get("_drawdown_series", [])
    equity_chart = _svg_chart(equity_values, color="#38bdf8", fill="rgba(56,189,248,0.16)")
    dd_chart = _svg_chart(
        drawdowns,
        color="#f87171",
        fill="rgba(248,113,113,0.18)",
        zero_line=True,
    )
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>B_Trade - {html.escape(result.mode)} {html.escape(result.symbol)} {html.escape(result.timeframe)}</title>
<style>
:root {{ color-scheme: dark; }}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; padding: 32px 20px 60px;
  font-family: -apple-system, "Segoe UI", Roboto, Arial, sans-serif;
  background: #0b1220; color: #e2e8f0;
}}
.wrap {{ max-width: 1180px; margin: 0 auto; }}
h1 {{ font-size: 24px; margin: 0 0 6px; letter-spacing: .3px; }}
h2 {{ font-size: 15px; text-transform: uppercase; letter-spacing: 1.2px;
      color: #7dd3fc; margin: 34px 0 12px; }}
.sub {{ color: #94a3b8; font-size: 13px; margin-bottom: 22px; }}
.pill {{ display:inline-block; padding: 3px 10px; border-radius: 999px;
         background: rgba(56,189,248,.12); color:#7dd3fc; font-size:12px;
         margin-right:6px; text-transform: uppercase; letter-spacing: .6px; }}
.cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; }}
.card {{ background: #111c2e; border: 1px solid #1e2f47; border-radius: 12px; padding: 14px 16px; }}
.card-label {{ font-size: 11px; color: #94a3b8; text-transform: uppercase; letter-spacing: .8px; }}
.card-value {{ font-size: 22px; font-weight: 650; margin-top: 6px; font-variant-numeric: tabular-nums; }}
.panel {{ background: #111c2e; border: 1px solid #1e2f47; border-radius: 12px; padding: 18px; }}
.pos {{ color: #4ade80; }}
.neg {{ color: #f87171; }}
.neutral {{ color: #e2e8f0; }}
.muted {{ color: #64748b; font-size: 12px; }}
table {{ width: 100%; border-collapse: collapse; font-size: 13px; font-variant-numeric: tabular-nums; }}
th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #1e2f47; }}
thead th {{ color: #94a3b8; font-weight: 600; font-size: 11px; text-transform: uppercase; letter-spacing: .7px; }}
tbody tr:hover {{ background: rgba(56,189,248,.05); }}
table.kv th {{ width: 55%; color: #94a3b8; font-weight: 500; }}
.grid2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }}
@media (max-width: 760px) {{ .grid2 {{ grid-template-columns: 1fr; }} }}
details {{ margin: 10px 0; }}
summary {{ cursor: pointer; color: #7dd3fc; font-size: 13px; }}
pre {{ background: #0a101c; border: 1px solid #1e2f47; border-radius: 10px;
       padding: 14px; overflow-x: auto; font-size: 12px; color: #cbd5e1; }}
.foot {{ margin-top: 40px; color: #64748b; font-size: 12px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>B_Trade</h1>
  <div class="sub">
    <span class="pill">{html.escape(result.mode)}</span>
    <span class="pill">{html.escape(result.symbol)} {html.escape(result.timeframe)}</span>
    <span class="pill">{html.escape(result.strategy)}</span><br><br>
    {result.start:%Y-%m-%d %H:%M} &rarr; {result.end:%Y-%m-%d %H:%M} UTC
    &nbsp;|&nbsp; {len(result.equity_curve)} bougies
    &nbsp;|&nbsp; {len(result.trades)} trades
    &nbsp;|&nbsp; genere le {generated}
  </div>

  <div class="cards">{_metric_cards(result)}</div>

  <h2>Courbe d'equity</h2>
  <div class="panel">{equity_chart}</div>

  <h2>Drawdown</h2>
  <div class="panel">{dd_chart}</div>

  <h2>Statistiques</h2>
  <div class="grid2">
    <div class="panel">{_metrics_table(result)}</div>
    <div class="panel">
      <h2 style="margin-top:0">Parametres</h2>
      {_details(result)}
    </div>
  </div>

  <h2>Derniers trades</h2>
  <div class="panel">{_trades_table(result)}</div>

  <div class="foot">
    Rapport genere par B_Trade. Les performances passees ne prejugent pas des
    performances futures. Aucun conseil en investissement.
  </div>
</div>
</body>
</html>
"""


# ---------------------------------------------------------------------- files
def _write_trades_csv(result: RunResult, path: Path) -> None:
    fields = [
        "id", "symbol", "direction", "lots", "entry_time", "entry_price",
        "exit_time", "exit_price", "pips", "gross_pnl", "commission", "swap",
        "net_pnl", "reason_in", "reason_out",
    ]
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for trade in result.trades:
            writer.writerow(trade.to_dict())


def _write_equity_csv(result: RunResult, path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["time", "equity"])
        for time, value in result.equity_curve:
            writer.writerow([time.isoformat(), f"{value:.2f}"])


def write_reports(result: RunResult, out_dir: str | Path = "reports") -> dict[str, Path]:
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    prefix = f"{result.mode}_{result.symbol}_{result.timeframe}".lower().replace(".", "")

    paths: dict[str, Path] = {}
    html_path = directory / f"{prefix}_report.html"
    html_path.write_text(render_html(result), encoding="utf-8")
    paths["html"] = html_path

    latest = directory / f"{result.mode}_report.html"
    latest.write_text(html_path.read_text(encoding="utf-8"), encoding="utf-8")
    paths["latest"] = latest

    if result.config.get("report", {}).get("save_trades", True):
        trades_path = directory / f"{prefix}_trades.csv"
        _write_trades_csv(result, trades_path)
        paths["trades"] = trades_path

    if result.config.get("report", {}).get("save_equity", True):
        equity_path = directory / f"{prefix}_equity.csv"
        _write_equity_csv(result, equity_path)
        paths["equity"] = equity_path

    metrics_path = directory / f"{prefix}_metrics.json"
    metrics_path.write_text(
        json.dumps(result.as_dict(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    paths["metrics"] = metrics_path
    return paths
