"""Build the public report: GitHub Pages site, markdown summary, JSON export.

Everything here is derived and disposable - delete docs/ and reports/ and this
script rebuilds them identically from the committed snapshots and prices.

The page is deliberately dependency-free: inline SVG, inline CSS, no CDN, no
build step. It has to still render correctly in 2028, and every external script
tag is a thing that can rot while nobody is watching.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from ..record import metrics as metrics_mod
from ..record.cadence import expected_periods, period_key

# Two series only: the portfolio carries the categorical hue, the benchmark is a
# recessive reference line. Making the benchmark a second bright hue would imply
# the two are peers competing for attention; they are not.
LIGHT = {
    "surface": "#fcfcfb", "plane": "#f9f9f7", "ink": "#0b0b0b", "ink2": "#52514e",
    "muted": "#898781", "grid": "#e1e0d9", "axis": "#c3c2b7", "series": "#2a78d6",
    "bench": "#898781", "good": "#006300", "bad": "#d03b3b",
    "border": "rgba(11,11,11,0.10)",
}
DARK = {
    "surface": "#1a1a19", "plane": "#0d0d0d", "ink": "#ffffff", "ink2": "#c3c2b7",
    "muted": "#898781", "grid": "#2c2c2a", "axis": "#383835", "series": "#3987e5",
    "bench": "#898781", "good": "#0ca30c", "bad": "#e66767",
    "border": "rgba(255,255,255,0.10)",
}


def build_all(repo_root: Path, config, snapshots, result, stats, benchmark, fetch_info):
    docs = repo_root / "docs"
    reports = repo_root / "reports"
    (docs / "data").mkdir(parents=True, exist_ok=True)
    reports.mkdir(parents=True, exist_ok=True)

    idx = _indexed(result.equity)
    bidx = _indexed_from_returns(benchmark, result.equity.index) if benchmark is not None else None

    payload = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "strategy": {"name": config.strategy_name, "version": config.strategy_version},
        "stats": _jsonable(stats.to_dict()),
        "interpretation": metrics_mod.interpretation(stats),
        "equity": [
            {"date": d.strftime("%Y-%m-%d"), "portfolio": round(float(v), 4),
             "benchmark": (round(float(bidx.loc[d]), 4) if bidx is not None and d in bidx.index else None)}
            for d, v in idx.items()
        ],
        "current_holdings": _current_holdings(snapshots, result),
        "data_health": {
            "fetch": fetch_info,
            "n_price_gaps": result.n_gaps,
            "gaps": [vars(g) for g in result.gaps[:50]],
            "n_snapshots": len(snapshots),
            "n_no_trade": sum(1 for s in snapshots if s.get("status") != "OK"),
            **_coverage(snapshots, config),
        },
        "trades": [vars(t) for t in result.trades],
    }
    (docs / "data" / "record.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    (docs / "index.html").write_text(
        _html(config, stats, idx, bidx, payload), encoding="utf-8"
    )
    (reports / "latest.md").write_text(
        _markdown(config, stats, payload), encoding="utf-8"
    )
    return payload


# --------------------------------------------------------------------- helpers
def _coverage(snapshots, config) -> dict:
    """Decision periods that should exist, against those that do.

    A missed rebalance leaves no error behind - the pipeline simply does not run
    and nothing is written. Publishing the count next to the returns is what
    makes such a gap visible to a reader instead of only to a log file.
    """
    if not snapshots:
        return {"periods_expected": 0, "periods_recorded": 0, "periods_missing": []}
    dates = [datetime.strptime(s["snapshot_id"], "%Y-%m-%d").date() for s in snapshots]
    expected = expected_periods(min(dates), max(dates), config.cadence)
    recorded = {period_key(d, config.cadence) for d in dates}
    missing = [p for p in expected if p not in recorded]
    return {
        "periods_expected": len(expected),
        "periods_recorded": len(recorded),
        "periods_missing": missing,
    }


def _indexed(equity: pd.Series) -> pd.Series:
    return equity / equity.iloc[0] * 100.0


def _indexed_from_returns(returns: pd.Series, index) -> pd.Series:
    r = returns.reindex(index).fillna(0.0)
    return (1.0 + r).cumprod() * 100.0


def _jsonable(d: dict) -> dict:
    out = {}
    for k, v in d.items():
        if isinstance(v, (tuple, list)):
            out[k] = [None if _isnan(x) else x for x in v]
        elif _isnan(v):
            out[k] = None
        else:
            out[k] = v
    return out


def _isnan(v) -> bool:
    try:
        return v != v
    except Exception:
        return False


def _current_holdings(snapshots, result) -> list[dict]:
    if result.holdings.empty:
        return []
    last = result.holdings.iloc[-1]
    held = last[last > 0]
    names = {}
    for s in snapshots:
        for p in s.get("picks", []):
            names[str(p["ticker"])] = p.get("name", "")
    return [
        {"ticker": t, "name": names.get(t, ""), "shares": int(n)}
        for t, n in held.items()
    ]


def _fmt_pct(v, digits=2):
    """Signed, for quantities where direction is the point (returns, alpha)."""
    return "—" if v is None or _isnan(v) else f"{v:+.{digits}%}"


def _fmt_pct_abs(v, digits=2):
    """Unsigned, for magnitudes that have no direction (vol, hit rate, turnover).

    A "+" on a volatility number is meaningless and makes a reader wonder what
    it is being compared to.
    """
    return "—" if v is None or _isnan(v) else f"{v:.{digits}%}"


def _fmt_num(v, digits=2):
    return "—" if v is None or _isnan(v) else f"{v:.{digits}f}"


# ------------------------------------------------------------------------ SVG
def _line_chart(idx: pd.Series, bidx: pd.Series | None, w=880, h=340) -> str:
    pad_l, pad_r, pad_t, pad_b = 52, 116, 18, 34
    pw, ph = w - pad_l - pad_r, h - pad_t - pad_b

    series = [("portfolio", idx)]
    if bidx is not None:
        series.append(("benchmark", bidx))

    lo = min(float(s.min()) for _, s in series)
    hi = max(float(s.max()) for _, s in series)
    span = max(hi - lo, 1e-6)
    lo, hi = lo - span * 0.08, hi + span * 0.08

    n = len(idx)
    xs = [pad_l + (i / max(n - 1, 1)) * pw for i in range(n)]

    def y(v: float) -> float:
        return pad_t + ph - (v - lo) / (hi - lo) * ph

    ticks = _nice_ticks(lo, hi, 5)
    grid = "".join(
        f'<line x1="{pad_l}" y1="{y(t):.1f}" x2="{pad_l + pw}" y2="{y(t):.1f}" '
        f'class="grid"/><text x="{pad_l - 10}" y="{y(t) + 4:.1f}" '
        f'class="tick" text-anchor="end">{t:g}</text>'
        for t in ticks
    )

    paths = []
    labels = []
    for key, s in series:
        pts = " ".join(f"{xs[i]:.1f},{y(float(v)):.1f}" for i, v in enumerate(s.values))
        cls = "line-pf" if key == "portfolio" else "line-bm"
        paths.append(f'<polyline points="{pts}" class="{cls}"/>')
        last_v = float(s.iloc[-1])
        labels.append(
            f'<circle cx="{xs[-1]:.1f}" cy="{y(last_v):.1f}" r="4" class="dot-{"pf" if key == "portfolio" else "bm"}"/>'
            f'<text x="{xs[-1] + 10:.1f}" y="{y(last_v) + 4:.1f}" class="endlab lab-{"pf" if key == "portfolio" else "bm"}">'
            f'{"Portfolio" if key == "portfolio" else "Benchmark"} {last_v:.1f}</text>'
        )

    dates = [d.strftime("%Y-%m-%d") for d in idx.index]
    step = max(n // 5, 1)
    xlabels = "".join(
        f'<text x="{xs[i]:.1f}" y="{h - 10}" class="tick" text-anchor="middle">{dates[i][2:]}</text>'
        for i in range(0, n, step)
    )

    base = y(100.0)
    baseline = (
        f'<line x1="{pad_l}" y1="{base:.1f}" x2="{pad_l + pw}" y2="{base:.1f}" class="base"/>'
        if lo < 100 < hi else ""
    )

    return (
        f'<svg viewBox="0 0 {w} {h}" class="chart" role="img" '
        f'aria-label="Cumulative return of the portfolio versus the benchmark, both indexed to 100 at inception">'
        f"{grid}{baseline}{''.join(paths)}{''.join(labels)}{xlabels}</svg>"
    )


def _nice_ticks(lo: float, hi: float, count: int) -> list[float]:
    span = hi - lo
    if span <= 0:
        return [lo]
    raw = span / count
    mag = 10 ** (len(str(int(abs(raw)))) - 1) if abs(raw) >= 1 else 0.1
    for m in (1, 2, 2.5, 5, 10):
        step = mag * m
        if span / step <= count + 1:
            break
    start = (int(lo / step) + 1) * step
    out, v = [], start
    while v < hi:
        out.append(round(v, 6))
        v += step
    return out


# ----------------------------------------------------------------------- HTML
def _vars_block(scope: str, c: dict) -> str:
    body = "".join(f"    --{k}: {v};\n" for k, v in c.items())
    return f"{scope} {{\n{body}  }}"


def _html(config, stats, idx, bidx, payload) -> str:
    chart = _line_chart(idx, bidx)
    s = stats
    excess = s.excess_total

    rows = [
        ("Total return", _fmt_pct(s.total_return), "since inception, after costs"),
        ("Benchmark", _fmt_pct(s.bench_total_return), config.benchmark_primary),
        ("Excess", _fmt_pct(excess), "portfolio minus benchmark"),
        ("Annualized vol", _fmt_pct_abs(s.ann_vol), "daily, annualized"),
        ("Sharpe", _fmt_num(s.sharpe), f"95% CI [{_fmt_num(s.sharpe_ci95[0])}, {_fmt_num(s.sharpe_ci95[1])}]"),
        ("Max drawdown", _fmt_pct(s.max_drawdown), f"{s.max_dd_start} → {s.max_dd_trough}"),
        ("Alpha (ann.)", _fmt_pct(s.ann_alpha), f"t = {_fmt_num(s.alpha_tstat)}"),
        ("Beta", _fmt_num(s.beta), f"corr {_fmt_num(s.correlation)}"),
        ("Information ratio", _fmt_num(s.information_ratio), f"TE {_fmt_pct_abs(s.tracking_error)}"),
        ("Hit rate", _fmt_pct_abs(s.hit_rate, 1) if s.hit_rate is not None else "—",
         f"{s.n_closed_positions or 0} closed positions"),
        ("Avg turnover", _fmt_pct_abs(s.avg_turnover_per_rebalance, 1) if s.avg_turnover_per_rebalance is not None else "—",
         "one-way, per rebalance"),
        ("Cost drag", f"{_fmt_num(s.total_cost_drag_bps, 0)} bp" if s.total_cost_drag_bps is not None else "—",
         "cumulative, on starting capital"),
    ]
    table = "".join(
        f'<tr><th scope="row">{k}</th><td class="num">{v}</td><td class="note">{note}</td></tr>'
        for k, v, note in rows
    )

    holdings = payload["current_holdings"]
    hold_rows = "".join(
        f'<tr><td class="mono">{h["ticker"]}</td><td>{h["name"]}</td>'
        f'<td class="num">{h["shares"]:,}</td></tr>'
        for h in holdings
    ) or '<tr><td colspan="3" class="note">No open positions.</td></tr>'

    health = payload["data_health"]
    fetch_status = health["fetch"].get("status", "unknown")
    health_class = {"ok": "ok", "skipped": "neutral"}.get(fetch_status, "warn")

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{config.strategy_name} — live track record</title>
<style>
  {_vars_block(":root", LIGHT)}
  @media (prefers-color-scheme: dark) {{
    {_vars_block(':root:not([data-theme="light"])', DARK)}
  }}
  {_vars_block(':root[data-theme="dark"]', DARK)}

  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding-block: 40px; padding-inline: 20px;
    background: var(--plane); color: var(--ink);
    font: 15px/1.6 system-ui, -apple-system, "Segoe UI", sans-serif;
  }}
  .wrap {{ max-width: 940px; margin: 0 auto; }}
  header {{ margin-bottom: 28px; }}
  h1 {{ font-size: 1.5rem; margin: 0 0 6px; letter-spacing: -0.01em; }}
  .sub {{ color: var(--ink2); margin: 0; }}
  .caveat {{
    background: var(--surface); border: 1px solid var(--border);
    border-left: 3px solid var(--muted);
    border-radius: 8px; padding: 14px 16px; margin: 22px 0;
    color: var(--ink2); font-size: 0.92rem;
  }}
  .card {{
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 10px; padding: 20px; margin-bottom: 22px;
  }}
  h2 {{ font-size: 1rem; margin: 0 0 14px; color: var(--ink2); font-weight: 600; }}
  .chart {{ width: 100%; height: auto; display: block; overflow: visible; }}
  .grid {{ stroke: var(--grid); stroke-width: 1; }}
  .base {{ stroke: var(--axis); stroke-width: 1; stroke-dasharray: 3 3; }}
  .line-pf {{ fill: none; stroke: var(--series); stroke-width: 2;
              stroke-linejoin: round; stroke-linecap: round; }}
  .line-bm {{ fill: none; stroke: var(--bench); stroke-width: 2;
              stroke-dasharray: 5 4; stroke-linejoin: round; }}
  .dot-pf {{ fill: var(--series); stroke: var(--surface); stroke-width: 2; }}
  .dot-bm {{ fill: var(--bench); stroke: var(--surface); stroke-width: 2; }}
  .endlab {{ font-size: 11px; font-weight: 600; }}
  .lab-pf {{ fill: var(--series); }}
  .lab-bm {{ fill: var(--bench); }}
  .tick {{ font-size: 11px; fill: var(--muted); font-variant-numeric: tabular-nums; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.93rem; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--grid); }}
  th[scope="row"] {{ font-weight: 500; color: var(--ink2); }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; font-weight: 600; }}
  .note {{ color: var(--muted); font-size: 0.85rem; }}
  .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }}
  .pill {{ display: inline-block; padding: 2px 9px; border-radius: 999px;
           font-size: 0.78rem; font-weight: 600; }}
  .pill.ok {{ background: color-mix(in srgb, var(--good) 15%, transparent); color: var(--good); }}
  .pill.warn {{ background: color-mix(in srgb, var(--bad) 15%, transparent); color: var(--bad); }}
  .pill.neutral {{ background: color-mix(in srgb, var(--muted) 18%, transparent); color: var(--ink2); }}
  footer {{ color: var(--muted); font-size: 0.84rem; margin-top: 30px; }}
  a {{ color: var(--series); }}
  @media (max-width: 560px) {{ .note {{ display: none; }} }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>{config.strategy_name} — live track record</h1>
    <p class="sub">Out-of-sample since {s.start}. Every pick was committed to a public
       repository before the market it refers to opened.</p>
  </header>

  <div class="caveat">{payload["interpretation"]}</div>

  <div class="card">
    <h2>Cumulative return, indexed to 100 at inception</h2>
    {chart}
  </div>

  <div class="card">
    <h2>Performance</h2>
    <table><tbody>{table}</tbody></table>
  </div>

  <div class="card">
    <h2>Current positions</h2>
    <table>
      <thead><tr><th>Code</th><th>Name</th><th class="num">Shares</th></tr></thead>
      <tbody>{hold_rows}</tbody>
    </table>
  </div>

  <div class="card">
    <h2>Data health <span class="pill {health_class}">{fetch_status}</span></h2>
    <table><tbody>
      <tr><th scope="row">Snapshots</th><td class="num">{health["n_snapshots"]}</td>
          <td class="note">{health["n_no_trade"]} recorded as no-trade</td></tr>
      <tr><th scope="row">Rebalance coverage</th>
          <td class="num">{health.get("periods_recorded", 0)} / {health.get("periods_expected", 0)}</td>
          <td class="note">{("missing: " + ", ".join(health.get("periods_missing", []))) if health.get("periods_missing") else "no missed cycles"}</td></tr>
      <tr><th scope="row">Price gaps</th><td class="num">{health["n_price_gaps"]}</td>
          <td class="note">missing bars encountered during accounting</td></tr>
      <tr><th scope="row">Last refresh</th><td class="num">{payload["generated_at_utc"][:10]}</td>
          <td class="note">{health["fetch"].get("provider", health["fetch"].get("reason", ""))}</td></tr>
    </tbody></table>
  </div>

  <footer>
    Rules are fixed in advance and published in
    <a href="../METHODOLOGY.md">METHODOLOGY.md</a>; any change to them is dated in
    CHANGELOG.md and applies only going forward. Raw snapshots, prices and the
    full trade log are in the repository. Machine-readable summary:
    <a href="data/record.json">record.json</a>. Simulated portfolio, not
    client money; past performance does not predict future returns.
    Generated {payload["generated_at_utc"]}.
  </footer>
</div>
</body>
</html>
"""


def _markdown(config, stats, payload) -> str:
    s = stats
    return f"""# {config.strategy_name} — track record

*Generated {payload["generated_at_utc"]} · strategy v{config.strategy_version}*

{payload["interpretation"]}

| Metric | Value |
|---|---:|
| Period | {s.start} → {s.end} ({s.n_days} sessions, {s.n_rebalances} rebalances) |
| Total return | {_fmt_pct(s.total_return)} |
| Benchmark ({config.benchmark_primary}) | {_fmt_pct(s.bench_total_return)} |
| Excess | {_fmt_pct(s.excess_total)} |
| Annualized vol | {_fmt_pct_abs(s.ann_vol)} |
| Sharpe | {_fmt_num(s.sharpe)} (95% CI {_fmt_num(s.sharpe_ci95[0])} – {_fmt_num(s.sharpe_ci95[1])}) |
| Max drawdown | {_fmt_pct(s.max_drawdown)} |
| Annualized alpha | {_fmt_pct(s.ann_alpha)} (t = {_fmt_num(s.alpha_tstat)}) |
| Beta | {_fmt_num(s.beta)} |
| Information ratio | {_fmt_num(s.information_ratio)} |
| Hit rate | {_fmt_pct_abs(s.hit_rate, 1) if s.hit_rate is not None else "—"} |
| Cost drag | {_fmt_num(s.total_cost_drag_bps, 0) if s.total_cost_drag_bps is not None else "—"} bp |

Data health: {payload["data_health"]["n_snapshots"]} snapshots,
{payload["data_health"]["n_no_trade"]} no-trade, {payload["data_health"]["n_price_gaps"]} price gaps.
"""
