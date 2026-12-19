# -*- coding: utf-8 -*-
"""
backtest/monte_carlo_and_factor_health.py
借鏡 QuantDinger 量化研究引擎（純 Python 零 Docker 版）：
1. 1,000 次蒙特卡羅（Monte Carlo）序列洗牌 ＋ 自助重抽樣（Bootstrap）極端回撤壓力測試
2. 4 季半年滾動（H1~H4）核心因子 Spearman Rank IC 與正負價差衰減體檢（RS63 / RS線近頂 / VCP / ATR14 / 距20MA）

完全零未來函數、離線讀取 backtest/data_cache/US/（502 隻美股 2 年數據），不改動任何實盤參數。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backtest import ftd_and_leader_patterns_backtest as fb  # noqa: E402
from backtest.vix_regime_backtest import _load_tz_normalized_csv  # noqa: E402
from radar_signals.trend_rs_vcp import evaluate_trend_rs_vcp  # noqa: E402

RESULTS_DIR = ROOT / "backtest" / "results"
MC_CSV_PATH = RESULTS_DIR / "us_monte_carlo_20261219.csv"
IC_CSV_PATH = RESULTS_DIR / "us_factor_ic_health_20261219.csv"


def spearman_rank_ic(x: np.ndarray, y: np.ndarray) -> float:
    """無須 scipy 依賴之精確 Spearman 秩相關係數"""
    if len(x) < 10:
        return float("nan")
    sx = pd.Series(x).rank(method="average")
    sy = pd.Series(y).rank(method="average")
    corr = sx.corr(sy)
    return float(corr) if pd.notna(corr) else float("nan")


def build_fast_live_dataset(years: int = 2) -> dict:
    """快速向量化預計算現行實盤 US 系統（ATR 2.5x + S2 + VIX22 + RS98）2 年零未來函數訊號"""
    spy_df = _load_tz_normalized_csv(fb.CACHE_US_DIR / "SPY.csv")
    vix_df = _load_tz_normalized_csv(fb.CACHE_US_DIR / "VIX.csv")
    master = spy_df.index
    first_dt = master[-1] - pd.DateOffset(years=years)
    first_idx = int(master.searchsorted(first_dt, side="left"))
    oos_idx = int(master.searchsorted(master[-1] - pd.DateOffset(months=6), side="left"))

    spy_c = spy_df["Close"].reindex(master).ffill()
    spy_ma20 = spy_c.rolling(20, min_periods=20).mean()
    spy_ma50 = spy_c.rolling(50, min_periods=50).mean()
    spy_chg = spy_c.pct_change() * 100.0
    vix_c = vix_df["Close"].reindex(master).ffill(limit=3)

    frames, closes, highs, lows = {}, {}, {}, {}
    for p in sorted(fb.CACHE_US_DIR.glob("*.csv")):
        tk = p.stem.upper()
        if tk in ("SPY", "VIX", "VIX3M"):
            continue
        try:
            df = _load_tz_normalized_csv(p)
            if len(df) < 120:
                continue
            frames[tk] = df
            closes[tk] = df["Close"].reindex(master)
            highs[tk] = df["High"].reindex(master)
            lows[tk] = df["Low"].reindex(master)
        except Exception:
            continue

    close_p = pd.DataFrame(closes, index=master)
    high_p = pd.DataFrame(highs, index=master)
    low_p = pd.DataFrame(lows, index=master)

    ind_map = {}
    for tk, df in frames.items():
        c = df["Close"].astype(float)
        h = df["High"].astype(float)
        l = df["Low"].astype(float)
        ma20 = c.rolling(20, min_periods=20).mean()
        sd20 = c.rolling(20, min_periods=20).std()
        bw = (4.0 * sd20 / ma20.replace(0, np.nan)) * 100.0
        dist20 = (c / ma20.replace(0, np.nan) - 1.0) * 100.0
        tr = pd.concat([(h - l), (h - c.shift(1)).abs(), (l - c.shift(1)).abs()], axis=1).max(axis=1)
        atr14_pct = (tr.rolling(14, min_periods=14).mean() / c.replace(0, np.nan)) * 100.0
        ma50 = c.rolling(50, min_periods=50).mean()
        ma150 = c.rolling(150, min_periods=150).mean()
        ma200 = c.rolling(200, min_periods=200).mean()
        ind_map[tk] = pd.DataFrame({
            "c": c, "bw": bw, "dist20": dist20, "atr_pct": atr14_pct,
            "ma50": ma50, "ma150": ma150, "ma200": ma200,
        }).reindex(master)

    sig_indices = list(range(first_idx, len(master) - 2, 5))
    signals_by_idx = {}
    for idx in sig_indices:
        ts = master[idx]
        sc = float(spy_c.iloc[idx])
        m20 = float(spy_ma20.iloc[idx])
        m50 = float(spy_ma50.iloc[idx])
        chg = float(spy_chg.iloc[idx]) if pd.notna(spy_chg.iloc[idx]) else 0.0
        vx = float(vix_c.iloc[idx]) if pd.notna(vix_c.iloc[idx]) else 18.0
        if sc < m50 or chg <= -2.0:
            s2_mult, s2_reg = 0.0, "DEEP_WEAK"
        elif sc < m20 or vx >= 22.0:
            s2_mult, s2_reg = 0.5, "MILD_OR_VIX22"
        else:
            s2_mult, s2_reg = 1.0, "STRONG"

        bt = spy_c.iloc[:idx + 1]
        cands = []
        for tk, idf in ind_map.items():
            row = idf.iloc[idx]
            if pd.isna(row["c"]) or pd.isna(row["dist20"]) or pd.isna(row["bw"]) or pd.isna(row["ma200"]):
                continue
            if not (-1.5 <= row["dist20"] <= 5.0) or row["bw"] < 3.0:
                continue
            if not (row["c"] > row["ma50"] > row["ma150"] and row["c"] > row["ma200"]):
                continue
            hist = frames[tk].loc[:ts]
            if len(hist) < 200:
                continue
            sig = evaluate_trend_rs_vcp(hist, bt, "US")
            if not (sig.get("trend_ok") and sig.get("rs_value") is not None and float(sig["rs_value"]) > 0):
                continue
            rs_v = float(sig["rs_value"])
            vcp_ok = bool(sig.get("vcp_tight"))
            spy_al = bt.reindex(hist.index).ffill()
            rsl = (hist["Close"] / spy_al.replace(0.0, np.nan)).tail(63)
            rs98 = bool(not rsl.empty and rsl.max() > 0 and rsl.iloc[-1] >= rsl.max() * 0.98)
            cands.append({
                "ticker": tk,
                "rs_value": rs_v,
                "vcp_tight": vcp_ok,
                "gate_score": 0.0,
                "rank_score": rs_v + (5.0 if vcp_ok else 0.0),
                "atr14_pct": float(row["atr_pct"]) if pd.notna(row["atr_pct"]) else 2.8,
                "dist20_pct": float(row["dist20"]),
                "rs_line_98": rs98,
                "rs_lead_unbroken": False,
                "qulla_base_20": False,
                "qulla_base_30": False,
            })
        cands.sort(key=lambda x: x["rank_score"], reverse=True)
        signals_by_idx[idx] = {
            "sig_date": ts.strftime("%Y-%m-%d"),
            "s2_regime": s2_reg,
            "vix": vx,
            "s2_vix22_mult": s2_mult,
            "ftd_125_active": False,
            "ftd_100_active": False,
            "candidates": cands[:40],
        }

    return {
        "master": master,
        "first_idx": first_idx,
        "oos_start_idx": oos_idx,
        "hold_days": 21,
        "close_panel": close_p,
        "high_panel": high_p,
        "low_panel": low_p,
        "signals_by_idx": signals_by_idx,
    }


def _calc_path_stats(trade_impacts: np.ndarray) -> tuple[float, float, int]:
    """依每筆交易對總資金之淨回報貢獻（例如 +0.025 = +2.5%）計算累積回報、最大回撤與最長連輸"""
    eq = np.cumprod(1.0 + trade_impacts)
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    dd = (eq / peak - 1.0).min() * 100.0
    cum_ret = (eq[-1] - 1.0) * 100.0
    max_streak = 0
    cur_streak = 0
    for r in trade_impacts:
        if r < 0:
            cur_streak += 1
            if cur_streak > max_streak:
                max_streak = cur_streak
        else:
            cur_streak = 0
    return float(cum_ret), float(dd), int(max_streak)


def run_monte_carlo(trades: list[dict], n_runs: int = 1000, seed: int = 42) -> list[dict]:
    """執行 1,000 次序列洗牌（Permutation）與 1,000 次自助重抽樣（Bootstrap）壓力測試"""
    rng = np.random.default_rng(seed)
    # 讀取每筆已平倉真實淨回報 net_ret（小數制，已扣雙邊費率），按 6 格組合標準每格 1/6 權重計入權益曲線
    impacts = []
    for t in trades:
        raw_r = float(t.get("net_ret", 0.0))
        slot_w = 1.0 / 6.0
        impacts.append(raw_r * slot_w)
    arr = np.array(impacts, dtype=float)
    actual_ret, actual_dd, actual_streak = _calc_path_stats(arr)

    rows = [{
        "Mode": "Actual_Historical_Path",
        "Runs": 1,
        "Trades": len(arr),
        "Ret_P05_Pct": round(actual_ret, 2),
        "Ret_Median_Pct": round(actual_ret, 2),
        "Ret_P95_Pct": round(actual_ret, 2),
        "Prob_Profit_Pct": 100.0 if actual_ret > 0 else 0.0,
        "DD_Median_Pct": round(actual_dd, 2),
        "DD_P90_Worst_Pct": round(actual_dd, 2),
        "DD_P95_Worst_Pct": round(actual_dd, 2),
        "DD_P99_Worst_Pct": round(actual_dd, 2),
        "MaxLossStreak_P95": actual_streak,
    }]

    for mode in ("Shuffle_Order_1000x", "Bootstrap_Resample_1000x"):
        rets, dds, streaks = [], [], []
        for _ in range(n_runs):
            if mode.startswith("Shuffle"):
                sample = rng.permutation(arr)
            else:
                sample = rng.choice(arr, size=len(arr), replace=True)
            cr, dd, st = _calc_path_stats(sample)
            rets.append(cr)
            dds.append(dd)
            streaks.append(st)
        rets_a = np.array(rets)
        dds_a = np.array(dds)
        st_a = np.array(streaks)
        rows.append({
            "Mode": mode,
            "Runs": n_runs,
            "Trades": len(arr),
            "Ret_P05_Pct": round(float(np.percentile(rets_a, 5)), 2),
            "Ret_Median_Pct": round(float(np.percentile(rets_a, 50)), 2),
            "Ret_P95_Pct": round(float(np.percentile(rets_a, 95)), 2),
            "Prob_Profit_Pct": round(float((rets_a > 0).mean() * 100.0), 1),
            "DD_Median_Pct": round(float(np.percentile(dds_a, 50)), 2),
            "DD_P90_Worst_Pct": round(float(np.percentile(dds_a, 10)), 2),
            "DD_P95_Worst_Pct": round(float(np.percentile(dds_a, 5)), 2),
            "DD_P99_Worst_Pct": round(float(np.percentile(dds_a, 1)), 2),
            "MaxLossStreak_P95": int(np.percentile(st_a, 95)),
        })
    return rows


def run_factor_ic_decay_audit(data: dict) -> list[dict]:
    """將 2 年切成 4 個半年窗（H1~H4，當中 H4 為近 6 月 OOS 盲測），檢驗 5 大因子是否有效或退化"""
    master = data["master"]
    close_p = data["close_panel"]
    high_p = data["high_panel"]
    low_p = data["low_panel"]
    signals = data["signals_by_idx"]
    first_idx = data["first_idx"]
    total_len = len(master) - first_idx
    q_step = total_len // 4
    windows = [
        ("H1_2024Q4_2025Q2", first_idx, first_idx + q_step),
        ("H2_2025Q2_2025Q4", first_idx + q_step, first_idx + 2 * q_step),
        ("H3_2025Q4_2026Q2", first_idx + 2 * q_step, first_idx + 3 * q_step),
        ("H4_OOS_2026Q2_Q4", first_idx + 3 * q_step, len(master)),
        ("ALL_2Y_TOTAL", first_idx, len(master)),
    ]

    # Collect per-candidate OCO & 21d forward return
    recs = []
    for d, sig in sorted(signals.items()):
        if sig["s2_vix22_mult"] <= 0.0:
            continue
        e_idx = d + 1
        if e_idx >= len(master) - 22:
            continue
        for c in sig["candidates"]:
            tk = c["ticker"]
            epx = close_p.at[master[e_idx], tk]
            c21 = close_p.at[master[min(len(master) - 1, e_idx + 21)], tk]
            if pd.isna(epx) or pd.isna(c21) or float(epx) <= 0:
                continue
            epx_f = float(epx)
            atr = float(c["atr14_pct"])
            sl_p = min(12.0, max(5.0, 2.5 * atr))
            tp_p = sl_p * (15.0 / 7.0)
            sl_px = epx_f * (1.0 - sl_p / 100.0)
            tp_px = epx_f * (1.0 + tp_p / 100.0)
            oco_r = None
            for hd in range(e_idx + 1, min(len(master), e_idx + 22)):
                lo = low_p.at[master[hd], tk]
                hi = high_p.at[master[hd], tk]
                if pd.notna(lo) and float(lo) <= sl_px:
                    oco_r = -sl_p - 0.10
                    break
                if pd.notna(hi) and float(hi) >= tp_px:
                    oco_r = tp_p - 0.10
                    break
            hold21 = (float(c21) / epx_f - 1.0) * 100.0 - 0.10
            if oco_r is None:
                oco_r = hold21
            recs.append({
                "d": d,
                "rs63": float(c["rs_value"]),
                "rs98": 1.0 if c["rs_line_98"] else 0.0,
                "vcp": 1.0 if c["vcp_tight"] else 0.0,
                "atr14": atr,
                "dist20": float(c["dist20_pct"]),
                "oco_ret": float(oco_r),
                "hold21": float(hold21),
            })

    rdf = pd.DataFrame(recs)
    out_rows = []
    for wname, lo_i, hi_i in windows:
        sub = rdf[(rdf["d"] >= lo_i) & (rdf["d"] < hi_i)]
        if len(sub) < 15:
            continue
        rs_ic = spearman_rank_ic(sub["rs63"].values, sub["oco_ret"].values)
        atr_ic = spearman_rank_ic(-sub["atr14"].values, sub["oco_ret"].values)  # Low ATR preference
        d20_ic = spearman_rank_ic(-sub["dist20"].values, sub["oco_ret"].values)  # Closer to 20MA
        rs98_y = sub[sub["rs98"] == 1.0]["oco_ret"].mean()
        rs98_n = sub[sub["rs98"] == 0.0]["oco_ret"].mean()
        vcp_y = sub[sub["vcp"] == 1.0]["oco_ret"].mean()
        vcp_n = sub[sub["vcp"] == 0.0]["oco_ret"].mean()
        out_rows.append({
            "Window": wname,
            "N_Events": int(len(sub)),
            "Avg_OCO_Pct": round(float(sub["oco_ret"].mean()), 2),
            "RS63_RankIC": round(rs_ic, 3),
            "RS98_Spread_Pct": round(float(rs98_y - rs98_n), 2) if pd.notna(rs98_y) and pd.notna(rs98_n) else 0.0,
            "VCP_Spread_Pct": round(float(vcp_y - vcp_n), 2) if pd.notna(vcp_y) and pd.notna(vcp_n) else 0.0,
            "LowATR_RankIC": round(atr_ic, 3),
            "Near20MA_RankIC": round(d20_ic, 3),
        })
    return out_rows


def main() -> int:
    print("[MC-IC] Building 2Y zero-lookahead US dataset across 502 stocks...")
    data = build_fast_live_dataset(years=2)
    cfg = fb.StrategyConfig("Current_Live_RS98", "現行Live(ATR2.5x+S2+VIX22+RS98)", ftd_thr=None, ftd_mult=0.0, rank_boost_key="rs_line_98")
    summary_row, trades = fb.simulate_strategy(data, cfg)
    print(
        f"[LIVE] N={summary_row['Trades']} WR={summary_row['WinRate_Pct']:.1f}% PF={summary_row['PF']:.2f} "
        f"2Y={summary_row['Cum_Return_Pct']:+.2f}% DD={summary_row['Max_DD_Pct']:.2f}% "
        f"IS={summary_row['IS_Ret_Pct']:+.2f}% OOS={summary_row['OOS_Ret_Pct']:+.2f}%"
    )

    mc_rows = run_monte_carlo(trades, n_runs=1000, seed=42)
    ic_rows = run_factor_ic_decay_audit(data)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(mc_rows).to_csv(MC_CSV_PATH, index=False, encoding="utf-8-sig")
    pd.DataFrame(ic_rows).to_csv(IC_CSV_PATH, index=False, encoding="utf-8-sig")

    print("\n=== [1] MONTE CARLO 1,000-RUN STRESS TEST (CURRENT LIVE US SYSTEM) ===")
    for r in mc_rows:
        print(
            f"  {r['Mode']:24s} | Ret P05={r['Ret_P05_Pct']:+6.2f}% Med={r['Ret_Median_Pct']:+6.2f}% P95={r['Ret_P95_Pct']:+6.2f}% "
            f"| P(Win)={r['Prob_Profit_Pct']:5.1f}% | DD Med={r['DD_Median_Pct']:6.2f}% P95={r['DD_P95_Worst_Pct']:6.2f}% P99={r['DD_P99_Worst_Pct']:6.2f}% | P95Streak={r['MaxLossStreak_P95']}"
        )

    print("\n=== [2] ROLLING 6M FACTOR IC & DECAY AUDIT (4 HALVES + FULL 2Y) ===")
    for r in ic_rows:
        print(
            f"  {r['Window']:18s} | N={r['N_Events']:4d} AvgOCO={r['Avg_OCO_Pct']:+5.2f}% "
            f"| RS63_IC={r['RS63_RankIC']:+.3f} | RS98_Spr={r['RS98_Spread_Pct']:+5.2f}% | VCP_Spr={r['VCP_Spread_Pct']:+5.2f}% "
            f"| LowATR_IC={r['LowATR_RankIC']:+.3f} | Near20MA_IC={r['Near20MA_RankIC']:+.3f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
