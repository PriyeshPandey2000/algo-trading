"""Write a backtest report: CSVs, JSON manifest and one self-contained HTML page.

Rules baked in:
  * the banner for the data status is ALWAYS the first thing in the HTML, summary.csv and the console
  * every metric label says whether it is NET (after charges + stop slippage) or GROSS
  * execution assumptions, cost-schedule provenance, survivorship and statistical-weakness warnings are
    printed in every report; a failed gate can never be hidden by omitting them
  * simulated fills are not historical executable prices
"""

from __future__ import annotations

import html
import json
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go

from india_algo.backtesting.result import BacktestResult

BLUE, ORANGE, NEG = "#2a78d6", "#eb6834", "#e34948"   # categorical slots 1,2 (validated); red = negative pole
GRID = "rgba(128,128,128,0.25)"


def _fmt(v, nd=2):
    if v is None:
        return "n/a"
    if isinstance(v, float):
        return "n/a" if v != v else f"{v:,.{nd}f}"
    return html.escape(str(v))


def summary_rows(r: BacktestResult) -> list[tuple[str, str, object]]:
    m, t, b = r.metrics, r.trade_metrics, r.benchmark
    rows = [
        ("data_status", "Data status", r.data_status.value),
        ("reliable", "Results reliable?", "YES" if r.reliable else "NO"),
        ("window", "Window", f"{m['start']} -> {m['end']} ({m['sessions']} sessions, {m['years']} y)"),
        ("initial_equity", "Initial equity (INR)", m["initial_equity"]),
        ("final_equity", "Final equity, NET (INR)", m["final_equity"]),
        ("net_total_return_pct", "Total return, NET %", m["total_return_pct"]),
        ("cagr_pct", "CAGR, NET %", m["cagr_pct"]),
        ("gross_total_return_pct_simple", "GROSS P&L / initial %  (before charges and stop slippage; simple, not compounded)",
         t.get("gross_total_return_pct_simple")),
        ("max_drawdown_pct", "Max drawdown %", m["max_drawdown_pct"]),
        ("sharpe", "Sharpe (daily, NET)", m["sharpe"]),
        ("sortino", "Sortino (daily, NET)", m["sortino"]),
        ("calmar", "Calmar", m["calmar"]),
        ("annual_vol_pct", "Annualised volatility %", m["annual_vol_pct"]),
        ("n_trades", "Closed trades", t["n_trades"]),
        ("win_rate_pct", "Win rate % (NET P&L > 0)", t.get("win_rate_pct")),
        ("avg_win", "Average winning trade, NET", t.get("avg_win")),
        ("avg_loss", "Average losing trade, NET", t.get("avg_loss")),
        ("profit_factor", "Profit factor (NET)", t.get("profit_factor")),
        ("expectancy_per_trade", "Expectancy per trade, NET (INR)", t.get("expectancy_per_trade")),
        ("expectancy_R", "Expectancy, R multiples", t.get("expectancy_R")),
        ("avg_holding_sessions", "Average holding (sessions)", t.get("avg_holding_sessions")),
        ("exposure_pct", "Average exposure % of equity", t["exposure_pct"]),
        ("time_in_market_pct", "Time with >=1 position %", t["time_in_market_pct"]),
        ("turnover_annual_x", "Turnover (annual, one-way, x equity)", t["turnover_annual_x"]),
        ("gross_pnl", "GROSS trade P&L (INR, simulated fills)", t.get("gross_pnl")),
        ("spread_cost_vs_open", "  memo: open spread cost already inside fill prices", t.get("spread_cost_vs_open")),
        ("stop_slippage", "Stop-exit slippage (INR)", t.get("stop_slippage")),
        ("dividend_income", "Dividend income, NET of withholding (INR; included once in NET P&L)", r.dividend_income),
        ("blocked_symbols", "Symbols blocked (incomplete corporate-action coverage)", len({ln.split()[0] for ln in r.ca_blocks})),
        ("total_charges", "Total transaction charges (INR)", t.get("total_charges")),
        ("net_pnl", "NET trade P&L (INR)", t.get("net_pnl")),
        ("open_positions_at_end", "Open positions at end", t["open_positions_at_end"]),
        ("net_equity_after_hypothetical_liquidation_charges", "Net equity after hypothetical exit charges on open positions",
         t["net_equity_after_hypothetical_liquidation_charges"]),
    ]
    if b.get("available"):
        bm = b["benchmark"]
        rows += [
            ("bench_cagr_pct", "Nifty 50 (price index) CAGR %", bm["cagr_pct"]),
            ("bench_total_return_pct", "Nifty 50 (price index) total return %", bm["total_return_pct"]),
            ("bench_max_drawdown_pct", "Nifty 50 max drawdown %", bm["max_drawdown_pct"]),
            ("excess_cagr_pct", "Strategy minus Nifty 50 CAGR (pp)", b["excess_cagr_pct"]),
            ("beta", "Beta vs Nifty 50", b["beta"]), ("correlation", "Correlation vs Nifty 50", b["correlation"]),
            ("alpha_annual_pct", "Alpha (annualised %, simple regression)", b["alpha_annual_pct"]),
        ]
    return rows


def _equity_fig(r: BacktestResult) -> go.Figure:
    eq = r.equity.set_index("date")["equity"]
    init = r.metrics["initial_equity"]
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=eq.index, y=eq / init * 100, name="Strategy (net)", mode="lines",
                             line=dict(color=BLUE, width=2), hovertemplate="%{y:.1f}<extra>Strategy</extra>"))
    if r.benchmark.get("available"):
        b = r.manifest.get("_bench_close")
        if b is not None:
            b = b.reindex(eq.index).ffill()
            fig.add_trace(go.Scatter(x=b.index, y=b / b.iloc[0] * 100, name="Nifty 50 (price index)", mode="lines",
                                     line=dict(color=ORANGE, width=2), hovertemplate="%{y:.1f}<extra>Nifty 50</extra>"))
    fig.update_yaxes(title_text="Equity, indexed to 100")
    return fig


def _drawdown_fig(r: BacktestResult) -> go.Figure:
    eq = r.equity.set_index("date")["equity"]
    dd = (eq / eq.cummax() - 1) * 100
    fig = go.Figure(go.Scatter(x=dd.index, y=dd, mode="lines", name="Strategy drawdown", fill="tozeroy",
                               line=dict(color=BLUE, width=2), fillcolor="rgba(42,120,214,0.18)",
                               hovertemplate="%{y:.2f}%<extra>Drawdown</extra>"))
    fig.update_yaxes(title_text="Drawdown %")
    return fig


def _monthly_fig(r: BacktestResult) -> go.Figure:
    m = r.monthly.pivot(index="year", columns="month", values="return_pct").reindex(columns=range(1, 13))
    lim = max(1.0, float(m.abs().max().max())) if m.size else 1.0
    fig = go.Figure(go.Heatmap(
        z=m.values, x=["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
        y=[str(y) for y in m.index], zmin=-lim, zmax=lim, xgap=2, ygap=2,
        colorscale=[[0, NEG], [0.5, "#f0efec"], [1, BLUE]], colorbar=dict(title="%", thickness=10),
        text=[[("" if v != v else f"{v:.1f}") for v in row] for row in m.values], texttemplate="%{text}",
        hovertemplate="%{y} %{x}: %{z:.2f}%<extra></extra>"))
    fig.update_yaxes(autorange="reversed", type="category")
    return fig


def _annual_fig(r: BacktestResult) -> go.Figure:
    a = r.annual
    fig = go.Figure(go.Bar(x=a["year"].astype(str), y=a["return_pct"], name="Annual return (net)",
                           marker=dict(color=[BLUE if v >= 0 else NEG for v in a["return_pct"]]),
                           text=[f"{v:.1f}%" for v in a["return_pct"]], textposition="outside",
                           hovertemplate="%{x}: %{y:.2f}%<extra></extra>"))
    fig.update_yaxes(title_text="Return %")
    return fig


def _style(fig: go.Figure, height=360) -> go.Figure:
    fig.update_layout(height=height, margin=dict(l=55, r=20, t=20, b=40), paper_bgcolor="rgba(0,0,0,0)",
                      plot_bgcolor="rgba(0,0,0,0)", font=dict(color="#8a8a85", size=12),
                      hovermode="x unified", legend=dict(orientation="h", y=1.12, x=0))
    fig.update_xaxes(gridcolor=GRID, zeroline=False, linecolor=GRID)
    fig.update_yaxes(gridcolor=GRID, zerolinecolor=GRID, linecolor=GRID)
    return fig


def _table(df: pd.DataFrame, max_rows=500) -> str:
    return df.head(max_rows).to_html(index=False, border=0, float_format=lambda x: f"{x:,.2f}", na_rep="")


CSS = """
:root{--bg:#fcfcfb;--ink:#0b0b0b;--ink2:#52514e;--line:#d9d8d3;--warn-bg:#fff3d6;--bad-bg:#fde4e4;--ok-bg:#e6f4ea;--syn-bg:#e8eefc}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;--line:#383835;--warn-bg:#3a3014;--bad-bg:#431a1a;--ok-bg:#16301d;--syn-bg:#1c2540}}
:root[data-theme=dark]{--bg:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;--line:#383835;--warn-bg:#3a3014;--bad-bg:#431a1a;--ok-bg:#16301d;--syn-bg:#1c2540}
body{background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,sans-serif;margin:0;padding:16px}
main{max-width:1100px;margin:0 auto}h1{font-size:22px}h2{font-size:17px;margin-top:28px;border-bottom:1px solid var(--line);padding-bottom:4px}
.banner{padding:12px 16px;border-radius:6px;font-weight:600;border:1px solid var(--line);margin:12px 0}
.b-SYNTHETIC{background:var(--syn-bg)}.b-UNVERIFIED{background:var(--warn-bg)}.b-UNRELIABLE{background:var(--bad-bg)}.b-VERIFIED{background:var(--ok-bg)}
table{border-collapse:collapse;width:100%;font-size:13px}th,td{padding:4px 8px;border-bottom:1px solid var(--line);text-align:right}
th:first-child,td:first-child{text-align:left}.kv td:last-child{font-variant-numeric:tabular-nums}
ul{margin:6px 0 6px 18px}.js-plotly-plot .plotly text{fill:var(--ink2)!important}small,.muted{color:var(--ink2)}details{margin:8px 0}.wrap{overflow-x:auto}
"""


def build_html(r: BacktestResult, title: str) -> str:
    cfg = {"displaylogo": False, "responsive": True}
    figs = {
        "Equity (indexed) - strategy NET vs Nifty 50 price index": _style(_equity_fig(r)),
        "Drawdown": _style(_drawdown_fig(r), 260),
        "Monthly returns (NET)": _style(_monthly_fig(r), 60 + 38 * max(len(r.monthly["year"].unique()), 1)),
        "Annual returns (NET)": _style(_annual_fig(r), 300),
    }
    parts = []
    for i, (name, f) in enumerate(figs.items()):
        parts.append(f"<h2>{html.escape(name)}</h2>" + f.to_html(full_html=False, include_plotlyjs=(i == 0),
                                                                 config=cfg))
    kv = "".join(f"<tr><td>{html.escape(lbl)}</td><td>{_fmt(v)}</td></tr>" for _, lbl, v in summary_rows(r))
    cost_rows = "".join(
        f"<tr><td>{html.escape(str(c['component']))}</td><td>{c['effective_from'] or 'not stated'} &rarr; {c['effective_to'] or 'open'}</td><td>{c['status']}{' / OPEN ISSUE' if c['open_issue'] else ''}</td>"
        f"<td>{'EXTRAPOLATED' if c['extrapolated'] else 'in force'}</td><td style='text-align:left'>{html.escape(str(c['source']))[:220]}</td></tr>"
        for c in r.cost_disclosure)
    lis = lambda xs: "<ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in xs) + "</ul>"  # noqa: E731
    body = f"""
<h1>{html.escape(title)}</h1>
<div class="banner b-{r.data_status.value}">{html.escape(r.banner)}</div>
{('<p class="muted">Gate reasons:</p>' + lis(r.data_reasons)) if r.data_reasons else ''}
<h2>Summary (all returns NET of charges and stop slippage unless labelled GROSS)</h2>
<div class="wrap"><table class="kv">{kv}</table></div>
<h2>Limitations you must read</h2>
{lis([r.universe_warning] if r.universe_warning else [])}{lis(r.statistical_warnings)}
{lis(['Benchmark is the Nifty 50 PRICE index (no dividends); the strategy is not fully invested, so raw CAGR comparison is incomplete.'])}
<h2>Execution assumptions (daily OHLCV cannot reveal these)</h2>{lis(r.execution_disclosure)}
<h2>Corporate actions: policy and blocked symbols</h2>{lis(r.ca_policy)}
{('<p><b>Blocked symbols and periods (never traded in this run):</b></p>' + lis(r.ca_blocks[:60])) if r.ca_blocks else '<p class="muted">No symbols blocked.</p>'}
{parts[0]}{parts[1]}{parts[2]}{parts[3]}
<h2>Transaction-cost schedule actually used (status: {html.escape(r.cost_status)})</h2>
<p><b>Mode: {html.escape(r.cost_mode)}</b></p>{('<p class="muted">Not fully verified because:</p>' + lis(r.cost_unresolved)) if r.cost_unresolved else ''}
<div class="wrap"><table><tr><th>Component</th><th>Effective</th><th>Status</th><th>For this run</th><th>Source</th></tr>{cost_rows}</table></div>
{lis(r.cost_warnings[:12]) if r.cost_warnings else ''}
<h2>Charges paid</h2><div class="wrap">{_table(r.cost_breakdown)}</div>
<details><summary>Trades ({len(r.trades)}) - full table in trades.csv</summary><div class="wrap">{_table(r.trades[['symbol','entry_day','exit_day','qty','entry_price','exit_price_effective','exit_reason','gross_pnl','total_charges','net_pnl','bars_held']]) if len(r.trades) else '<p>No trades.</p>'}</div></details>
<details><summary>Monthly returns table</summary><div class="wrap">{_table(r.monthly)}</div></details>
<p class="muted"><small>run_hash {html.escape(r.manifest.get('run_hash','')[:16])} - {html.escape(r.manifest.get('engine',''))} - Simulated fills are NOT historical executable prices. Past performance, simulated or real, does not predict future results.</small></p>
"""
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}</title><style>{CSS}</style></head><body><main>{body}</main></body></html>")


def write_report(r: BacktestResult, outdir: str | Path, title: str = "Backtest report",
                 bench_close: pd.Series | None = None) -> Path:
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    if bench_close is not None:
        r.manifest["_bench_close"] = bench_close
    rows = summary_rows(r)
    pd.DataFrame([{"metric": k, "label": lbl, "value": v} for k, lbl, v in rows]
                 ).assign(banner=r.banner).to_csv(out / "summary.csv", index=False)
    r.trades.to_csv(out / "trades.csv", index=False)
    r.equity.to_csv(out / "equity_curve.csv", index=False)
    r.monthly.to_csv(out / "monthly_returns.csv", index=False)
    r.annual.to_csv(out / "annual_returns.csv", index=False)
    r.cost_breakdown.to_csv(out / "cost_breakdown.csv", index=False)
    pd.DataFrame(r.cost_disclosure).to_csv(out / "cost_schedule_used.csv", index=False)
    r.fills.to_csv(out / "fills.csv", index=False)
    r.decisions.to_csv(out / "decisions_and_signals.csv", index=False)
    r.open_positions.to_csv(out / "open_positions.csv", index=False)
    r.dividends.to_csv(out / "dividends.csv", index=False)
    pd.DataFrame({"blocked": r.ca_blocks}).to_csv(out / "blocked_symbols.csv", index=False)
    for name, frame in (r.event_report or {}).items():
        frame.to_csv(out / f"event_{name}.csv", index=False)
    manifest = {k: v for k, v in r.manifest.items() if not k.startswith("_")}
    manifest.update({"banner": r.banner, "data_status": r.data_status.value, "reliable": r.reliable,
                     "cost_status": r.cost_status, "cost_mode": r.cost_mode, "cost_unresolved": r.cost_unresolved,
                     "corporate_action_policy": r.ca_policy, "blocked": r.ca_blocks[:200], "execution_assumptions": r.execution_disclosure,
                     "statistical_warnings": r.statistical_warnings})
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str))
    (out / "report.html").write_text(build_html(r, title))
    return out / "report.html"
