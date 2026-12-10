# -*- coding: utf-8 -*-
"""
backtest/dual_track_backtest.py
P1.6 雙軌評分與美股動能領頭羊對比回測：
對比以下組別並輸出本機互動 Plotly HTML 報告：
1. equal_weight  : 全市場等權基準
2. raw_ge_8      : 舊版純四關日線 1D >= 8.0
3. dual_updated  : 更新版雙軌評分 >= 8.0（HK 取消 6.5 封頂、達標加 +0.5）
4. weekly_top    : 週線主攻（US 1W >= 9.0；HK 1W >= 8.0）
5. pure_trend_rs : 純趨勢+RS（US_Trend_RS63 / HK_MidTrend_RS20，無 KDJ/RSI）
6. rs_top10      : 實驗P1.6-A 純趨勢+RS 按 RS 排名取最強 Top 10
7. rs_top15_vcp  : 實驗P1.6-B 純趨勢+RS 按 (RS + VCP加權) 取 Top 15
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analyzer import compute_reward_risk_ratio  # noqa: E402
from backtest import score_backtest as sb  # noqa: E402
from radar_signals.trend_rs_vcp import evaluate_trend_rs_vcp  # noqa: E402

GROUP_ORDER = (
    "equal_weight",
    "raw_ge_8",
    "dual_updated",
    "weekly_top",
    "pure_trend_rs",
    "rs_top10",
    "rs_top15_vcp",
)

GROUP_LABELS = {
    "equal_weight": "全市場等權基準 (Equal Weight)",
    "raw_ge_8": "舊版純四關 1D >= 8.0",
    "dual_updated": "更新版雙軌 >= 8.0 (HK不封頂+0.5)",
    "weekly_top": "週線主攻 (US>=9 / HK>=8)",
    "pure_trend_rs": "純趨勢+RS (全名單, 無KDJ/RSI)",
    "rs_top10": "P1.6-A: 純趨勢+RS 龍頭 Top 10",
    "rs_top15_vcp": "P1.6-B: 純趨勢+RS+VCP加權 Top 15",
    "benchmark_etf": "大市 ETF (SPY / 2800.HK)",
}


def attach_p1_indicators(frame: pd.DataFrame) -> pd.DataFrame:
    """複用 score_backtest 指標並預先計算 ATR14 與 60 日波段頂供無前瞻查詢"""
    out = sb.attach_indicators(frame)
    close = out["Close"].astype(float)
    high = out["High"].astype(float)
    low = out["Low"].astype(float)
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    out["ATR14"] = tr.ewm(alpha=1.0 / 14.0, adjust=False, min_periods=14).mean()
    out["SWING_HIGH_60"] = high.rolling(60, min_periods=20).max()
    return out


def compute_snapshot_rr_and_stop(frame_slice: pd.DataFrame, market: str) -> tuple[float, float, float]:
    """計算無前瞻 (BOLL R:R, 60日頂 res2 R:R, 距防守位ATR倍數)"""
    if frame_slice is None or frame_slice.empty:
        return 0.0, 0.0, 99.0
    last = frame_slice.iloc[-1]
    close_v = float(last["Close"])
    boll_mid = float(last.get("BOLL_MID", np.nan))
    boll_up = float(last.get("BOLL_UPPER", np.nan))
    boll_low = float(last.get("BOLL_LOWER", np.nan))
    atr14 = float(last.get("ATR14", np.nan))
    swing_60 = float(last.get("SWING_HIGH_60", np.nan))
    if not (np.isfinite(close_v) and close_v > 0 and np.isfinite(boll_mid) and np.isfinite(boll_up) and np.isfinite(boll_low)):
        return 0.0, 0.0, 99.0

    res1_p = boll_mid if close_v < boll_mid * 0.995 else boll_up
    res2_p = max(swing_60, res1_p) if np.isfinite(swing_60) else res1_p
    sup1_p = boll_mid if close_v >= boll_mid else boll_low
    if market == "HK":
        stop_8pct = round(close_v * 0.92, 2)
        eff_stop = max(sup1_p, stop_8pct) if sup1_p > 0 else stop_8pct
    else:
        eff_stop = sup1_p

    rr_boll = compute_reward_risk_ratio(close_v, res1_p, eff_stop)
    rr_res2 = compute_reward_risk_ratio(close_v, res2_p, eff_stop)
    stop_atr_mult = (
        (close_v - eff_stop) / atr14
        if (np.isfinite(atr14) and atr14 > 0 and eff_stop > 0 and close_v > eff_stop)
        else 99.0
    )
    return rr_boll, rr_res2, stop_atr_mult


def compute_dual_track_score(raw_score: float, sig: dict, market: str, hk_cap_65: bool = False) -> float:
    """套用港美股雙軌評分尺（預設對齊更新後 analyzer.py：HK 不封頂，達標加 +0.5）"""
    if market == "HK":
        if hk_cap_65:
            return min(raw_score, 6.5) if not sig.get("trend_ok") else raw_score
        bonus = 0.5 if sig.get("trend_ok") else 0.0
        return min(10.0, round(raw_score + bonus, 1))

    bonus = 0.0
    if sig.get("trend_ok"):
        bonus += 0.5
        if sig.get("vcp_tight"):
            bonus += 0.5
    return min(10.0, round(raw_score + bonus, 1))


def evaluate_signal_date(
    ind_frames: dict[str, pd.DataFrame],
    bench_close: pd.Series,
    ts: pd.Timestamp,
    market: str,
    min_dollar: float,
    added: dict[str, pd.Timestamp | None],
) -> dict[str, list[str]]:
    """對單一訊號日執行無前瞻評分與 7 組策略候選篩選"""
    groups: dict[str, list[str]] = {k: [] for k in GROUP_ORDER}
    bench_tail = bench_close.loc[:ts].dropna().tail(260)
    weekly_threshold = sb.SCORE_TOP if market == "US" else sb.SCORE_STRICT
    rs_candidates: list[tuple[float, float, str]] = []

    for ticker, frame in ind_frames.items():
        if not sb.eligible_at(frame, ts, min_dollar, added.get(ticker)):
            continue
        raw_score = sb.score_at(frame, ts, timeframe="1d")
        if raw_score is None:
            continue

        groups["equal_weight"].append(ticker)
        if raw_score >= sb.SCORE_STRICT:
            groups["raw_ge_8"].append(ticker)

        hist_slice = frame.loc[:ts].tail(260)
        sig = evaluate_trend_rs_vcp(df=hist_slice, benchmark_close=bench_tail, market=market)
        dual_score = compute_dual_track_score(raw_score, sig, market, hk_cap_65=False)
        if dual_score >= sb.SCORE_STRICT:
            groups["dual_updated"].append(ticker)

        wk_score = sb.score_at(frame, ts, timeframe="1wk")
        if wk_score is not None and wk_score >= weekly_threshold:
            groups["weekly_top"].append(ticker)

        if sig.get("trend_ok"):
            groups["pure_trend_rs"].append(ticker)
            rs_val = sig.get("rs_value")
            if rs_val is not None:
                vcp_boost = 5.0 if sig.get("vcp_tight") else 0.0
                rs_candidates.append((float(rs_val), float(rs_val) + vcp_boost, ticker))

    groups["rs_top10"] = sorted([t for _, _, t in sorted(rs_candidates, key=lambda x: x[0], reverse=True)[:10]])
    groups["rs_top15_vcp"] = sorted([t for _, _, t in sorted(rs_candidates, key=lambda x: x[1], reverse=True)[:15]])

    for k in GROUP_ORDER:
        groups[k].sort()
    return groups


def run_market_dual_track(market: str, years: int, cache_dir: Path) -> dict:
    """執行單一市場的 P1.6 回測（複用 score_backtest.py 快取與模擬引擎）"""
    universe, meta = sb.load_universe(market)
    block = meta["market_block"]
    fee = sb.FEE_SCHEDULES[market]
    end = pd.Timestamp(pd.Timestamp.now(tz="UTC").date()) + pd.Timedelta(days=1)
    start = end - pd.DateOffset(years=years, months=sb.WARMUP_MONTHS_DAILY)
    bench_ticker = block["benchmark_etf"]
    ref_ticker = block["benchmark_index_reference"]
    symbols = [item.ticker for item in universe]
    download_list = list(dict.fromkeys(symbols + [bench_ticker, ref_ticker]))
    raw_frames, missing = sb.download_closes(download_list, start, end, cache_dir / market)

    if bench_ticker not in raw_frames or len(raw_frames[bench_ticker]) < 300:
        if ref_ticker in raw_frames and len(raw_frames[ref_ticker]) >= 300:
            bench_ticker = ref_ticker
        else:
            raise RuntimeError(f"{market}: benchmark {block['benchmark_etf']} unavailable")

    ind_frames: dict[str, pd.DataFrame] = {}
    for ticker in symbols:
        frame = raw_frames.get(ticker)
        if frame is None or len(frame) < sb.MIN_VALID_BARS:
            continue
        try:
            ind_frames[ticker] = attach_p1_indicators(frame)
        except Exception:
            missing.append(ticker)

    bench_clean = sb.clean_ohlcv(raw_frames[bench_ticker])
    master = pd.DatetimeIndex(bench_clean.index).sort_values().unique()
    close_panel = pd.DataFrame({t: ind_frames[t]["Close"] for t in ind_frames}).reindex(master)
    bench_close = bench_clean["Close"].reindex(master)
    if int(bench_close.notna().sum()) < len(master) - 2:
        bench_close = bench_close.ffill(limit=2)

    window_start = master[-1] - pd.DateOffset(years=years)
    first_entry = int(master.searchsorted(pd.Timestamp(window_start)))
    first_entry = min(max(first_entry, 1), len(master) - 1)
    anchor_seed = max(0, first_entry - 1)
    anchor = anchor_seed - (anchor_seed % 21)

    min_dollar = sb.MIN_DOLLAR_ADV20[market]
    added = {item.ticker: item.date_added for item in universe}

    all_signal_indices: set[int] = set()
    sleeve_plan: dict[str, list[list[int]]] = {}
    for horizon, hold in sb.HOLD_SESSIONS.items():
        sleeves = []
        for phase_i in range(sb.N_SLEEVES[horizon]):
            phase = phase_i * sb.HOLD_SESSIONS["1M"]
            sigs = sb.sleeve_signal_indices(len(master), anchor, phase, hold, first_entry)
            sleeves.append(sigs)
            all_signal_indices.update(sigs)
        sleeve_plan[horizon] = sleeves

    sorted_sigs = sorted(all_signal_indices)
    print(f"[P1.6] {market}: evaluating {len(sorted_sigs)} signal dates x {len(ind_frames)} names", flush=True)
    grouped_targets: dict[str, dict[int, list[str]]] = {k: {} for k in GROUP_ORDER}
    for i, sig_idx in enumerate(sorted_sigs):
        if i % 5 == 0:
            print(f"[P1.6] {market} signal {i + 1}/{len(sorted_sigs)}", flush=True)
        ts = pd.Timestamp(master[sig_idx])
        res = evaluate_signal_date(ind_frames, bench_close, ts, market, min_dollar, added)
        for k in GROUP_ORDER:
            grouped_targets[k][sig_idx] = res[k]

    horizons = {}
    for horizon, hold in sb.HOLD_SESSIONS.items():
        groups = {}
        navs = {}
        bounds = None
        ew_pairs_by_sleeve = []
        for group_name in GROUP_ORDER:
            sleeve_frames = []
            sleeve_logs = []
            initial_each = 1.0 / sb.N_SLEEVES[horizon]
            for sleeve_i, sigs in enumerate(sleeve_plan[horizon]):
                events = sb.build_events(sigs, grouped_targets[group_name], hold, len(master))
                frame, logs = sb.simulate(master, close_panel, events, fee, initial_each)
                sleeve_frames.append(frame)
                for log in logs:
                    log["sleeve"] = sleeve_i
                sleeve_logs.append(logs)
            combined = sb._combine(sleeve_frames)
            if group_name == "equal_weight":
                nonempty = [logs for logs in sleeve_logs if logs]
                for logs in sleeve_logs:
                    pairs = {left["idx"]: (left, right) for left, right in zip(logs, logs[1:])}
                    ew_pairs_by_sleeve.append(pairs)
                bounds = (min(logs[0]["idx"] for logs in nonempty), max(logs[-1]["idx"] for logs in nonempty))
            m, e = bounds
            cohorts = []
            for logs, ew_pairs in zip(sleeve_logs, ew_pairs_by_sleeve):
                for row in sb._cohort_rows(logs, bench_close, ew_pairs, master):
                    row["sleeve"] = logs[0]["sleeve"] if logs else None
                    cohorts.append(row)
            window = sb._window_stats(combined, m, e, fee, 1.0)
            years_span = (pd.Timestamp(master[e]) - pd.Timestamp(master[m])).days / 365.25
            bench_path = sb.benchmark_nav(master, bench_close, m, e, fee)
            bench_cum = float(bench_path.iloc[-1] - 1.0)
            cohort_part = sb._cohort_stats(cohorts)
            stats = {
                **cohort_part,
                **{k: v for k, v in window.items() if not k.startswith("_")},
                "benchmark_cumulative_net": bench_cum,
                "benchmark_max_drawdown": sb._max_drawdown(bench_path),
                "excess_cumulative": window["cumulative_net"] - bench_cum,
                "annualized_one_way_turnover": window["sum_one_way_turnover"] / years_span if years_span > 0 else float("nan"),
                "start": str(pd.Timestamp(master[m]).date()),
                "end": str(pd.Timestamp(master[e]).date()),
            }
            groups[group_name] = {"stats": stats}
            navs[group_name] = combined["nav"].iloc[m : e + 1]
        navs["benchmark_etf"] = sb.benchmark_nav(master, bench_close, bounds[0], bounds[1], fee).iloc[bounds[0] : bounds[1] + 1]
        horizons[horizon] = {"groups": groups, "navs": navs, "hold_sessions": hold}

    return {"market": market, "benchmark": bench_ticker, "horizons": horizons}


def _fmt_pct(val: float) -> str:
    if val is None or not np.isfinite(val):
        return "-"
    return f"{val * 100:+.2f}%"


def render_markdown_summary(results: dict[str, dict]) -> str:
    """輸出對比表格 Markdown"""
    lines = ["# P1.6 雙軌評分與 RS 動能領頭羊回測對比", ""]
    for market, payload in results.items():
        lines.append(f"## {market} (Benchmark: {payload['benchmark']})")
        lines.append("")
        lines.append("| Horizon | Strategy | Cum Net | Bench Net | Excess vs Bench | Win Rate | Max DD | Avg Names | Avg Invested | Ann Turnover |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for horizon, h_data in payload["horizons"].items():
            for g in GROUP_ORDER:
                st = h_data["groups"][g]["stats"]
                avg_n = f"{st['mean_n_names']:.2f}" if np.isfinite(st["mean_n_names"]) else "-"
                lines.append(
                    f"| {horizon} | {GROUP_LABELS[g]} | {_fmt_pct(st['cumulative_net'])} | "
                    f"{_fmt_pct(st['benchmark_cumulative_net'])} | {_fmt_pct(st['excess_cumulative'])} | "
                    f"{_fmt_pct(st['win_rate_vs_benchmark']).lstrip('+')} | {_fmt_pct(st['max_drawdown'])} | "
                    f"{avg_n} | {_fmt_pct(st['avg_invested_fraction']).lstrip('+')} | {_fmt_pct(st['annualized_one_way_turnover']).lstrip('+')} |"
                )
        lines.append("")
    return "\n".join(lines)


def build_html_report(results: dict[str, dict], out_html: Path) -> None:
    """生成本機互動 Plotly HTML 報告（對齊 security_audit.py CDN 白名單）"""
    panels = [(m, h) for m in results for h in results[m]["horizons"]]
    fig = make_subplots(
        rows=len(panels),
        cols=1,
        subplot_titles=[f"{m} - {h} 淨值曲線 (扣費後, 初始=1.0)" for m, h in panels],
        vertical_spacing=0.07,
    )
    colors = {
        "equal_weight": "#a855f7",
        "raw_ge_8": "#94a3b8",
        "dual_updated": "#38bdf8",
        "weekly_top": "#22c55e",
        "pure_trend_rs": "#eab308",
        "rs_top10": "#f97316",
        "rs_top15_vcp": "#ec4899",
        "benchmark_etf": "#ef4444",
    }
    plot_keys = list(GROUP_ORDER) + ["benchmark_etf"]
    for row_idx, (mkt, hrz) in enumerate(panels, start=1):
        navs = results[mkt]["horizons"][hrz]["navs"]
        for key in plot_keys:
            if key not in navs:
                continue
            s = navs[key]
            fig.add_trace(
                go.Scatter(
                    x=s.index,
                    y=s.values,
                    mode="lines",
                    name=GROUP_LABELS[key],
                    line={"color": colors.get(key, "#ffffff"), "width": 2.4 if key in ("rs_top10", "rs_top15_vcp", "dual_updated", "benchmark_etf") else 1.5},
                    legendgroup=key,
                    showlegend=(row_idx == 1),
                ),
                row=row_idx,
                col=1,
            )
    fig.update_layout(
        template="plotly_dark",
        height=440 * max(1, len(panels)),
        title="Stock-Radar P1.6 雙軌更新版 ＋ 美股 RS 領頭羊回測對比",
        hovermode="x unified",
    )
    chart_html = fig.to_html(full_html=False, include_plotlyjs="cdn")

    table_rows = []
    for mkt, payload in results.items():
        for hrz, h_data in payload["horizons"].items():
            for g in GROUP_ORDER:
                st = h_data["groups"][g]["stats"]
                avg_n = f"{st['mean_n_names']:.2f}" if np.isfinite(st["mean_n_names"]) else "-"
                excess_cls = "pos" if (st["excess_cumulative"] or 0) > 0 else "neg"
                table_rows.append(
                    f"<tr><td>{mkt}</td><td>{hrz}</td><td>{GROUP_LABELS[g]}</td>"
                    f"<td>{_fmt_pct(st['cumulative_net'])}</td><td>{_fmt_pct(st['benchmark_cumulative_net'])}</td>"
                    f"<td class='{excess_cls}'>{_fmt_pct(st['excess_cumulative'])}</td><td>{_fmt_pct(st['win_rate_vs_benchmark']).lstrip('+')}</td>"
                    f"<td>{_fmt_pct(st['max_drawdown'])}</td><td>{avg_n}</td>"
                    f"<td>{_fmt_pct(st['avg_invested_fraction']).lstrip('+')}</td></tr>"
                )

    html = f"""<!DOCTYPE html>
<html lang="zh-HK">
<head>
<meta charset="utf-8" />
<title>Stock-Radar P1.6 回測報告</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background:#0f172a; color:#e2e8f0; margin:24px; }}
  h1 {{ color:#f8fafc; }}
  table {{ width:100%; border-collapse:collapse; margin:16px 0 28px; font-size:13px; }}
  th, td {{ border:1px solid #334155; padding:7px 9px; text-align:right; }}
  th {{ background:#1e293b; color:#93c5fd; }}
  td:nth-child(1), td:nth-child(2), td:nth-child(3) {{ text-align:left; }}
  .pos {{ color:#4ade80; font-weight:600; }}
  .neg {{ color:#f87171; }}
  .note {{ background:#1e293b; border-left:4px solid #38bdf8; padding:12px 16px; margin-bottom:20px; line-height:1.6; }}
</style>
</head>
<body>
  <h1>Stock-Radar P1.6 雙軌更新版 ＋ RS 動能領頭羊回測對比</h1>
  <div class="note">
    <strong>本次重點驗證：</strong><br/>
    • <b>更新版雙軌 (HK 不封頂 +0.5)</b>：確認正式落地到 analyzer.py 後的港股與美股表現。<br/>
    • <b>P1.6-A (純趨勢+RS 龍頭 Top 10)</b> &amp; <b>P1.6-B (純趨勢+RS+VCP 加權 Top 15)</b>：驗證美股集中最強 RS63 動能領頭羊後，能否超越全市場等權與 SPY。
  </div>
  <table>
    <thead><tr><th>市場</th><th>持有期</th><th>策略組別</th><th>累積淨報酬</th><th>基準報酬</th><th>超額報酬</th><th>勝率 vs 基準</th><th>最大回撤</th><th>平均持股數</th><th>平均投入比例</th></tr></thead>
    <tbody>{"".join(table_rows)}</tbody>
  </table>
  {chart_html}
</body>
</html>"""
    out_html.write_text(html, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dual-track P1.6 RS momentum leaders backtest")
    parser.add_argument("--years", type=int, default=2)
    parser.add_argument("--markets", default="US,HK")
    parser.add_argument("--out", default=str(ROOT / "backtest" / "results"))
    args = parser.parse_args(argv)

    markets = [m.strip().upper() for m in args.markets.split(",") if m.strip()]
    cache_dir = ROOT / "backtest" / "data_cache"
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    results = {m: run_market_dual_track(m, args.years, cache_dir) for m in markets}
    md_text = render_markdown_summary(results)
    print(md_text)

    (out_dir / "dual_track_summary.md").write_text(md_text, encoding="utf-8")
    json_payload = {
        m: {
            "benchmark": p["benchmark"],
            "horizons": {
                h: {
                    "hold_sessions": hd["hold_sessions"],
                    "groups": {g: sb._jsonable(gd["stats"]) for g, gd in hd["groups"].items()},
                }
                for h, hd in p["horizons"].items()
            },
        }
        for m, p in results.items()
    }
    (out_dir / "dual_track_summary.json").write_text(
        json.dumps(json_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report_path = out_dir / "dual_track_report.html"
    build_html_report(results, report_path)
    print(f"[OK] 已生成互動報告：{report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
