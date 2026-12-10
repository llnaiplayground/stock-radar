# -*- coding: utf-8 -*-
"""
backtest/us_weak_regime_backtest.py
專項零未來函數回測：驗證美股大市偏弱（SPY < 20MA）時，貼近 20 日線 (-1.5% ~ +5.0%) 之 Stage 2 + RS63 + VCP 領頭羊表現：
1. 拆解 SPY 3 大市況政權下之單筆真實勝率、Profit Factor 與平均淨回報（T+1 開倉，已扣 0.05% 雙邊成本）：
   - Regime_1_Bull        : SPY >= SMA20
   - Regime_2_Mild_Weak   : SPY < SMA20 但 SPY >= SMA50 且單日未急挫 (chg > -2.0%) —— 對應大市中期仍升、短線震盪回踩（如 SPY -0.8%）
   - Regime_3_Deep_Weak   : SPY < SMA20 且 (SPY < SMA50 或單日急挫 <= -2.0%) —— 大市中期破位或恐慌急跌日
2. 拆解美股貼近 20 日線時「四關分數 (< 5.0 低分如 FIGS 2.5分 vs >= 5.0 中高分)」與「VCP=True vs False」的真實表現差異。
3. 對比 4 種組合倉位開關策略（每週期取最強 Top 3 貼近 20 日線領頭羊，貼近實盤集中持倉）：
   - S1_Stop_All_Below20  : 舊版 Grok 過度保守（凡 SPY < 20MA 一律 0% 罷買留現金）
   - S2_Half_Mild_Only    : 智能分級 A（SPY>=20MA 標準倉 1.0x；輕微偏弱 SPY>=50MA 且無急挫減半注 0.5x；跌穿 50MA 或急挫 0% 留現金）
   - S3_Half_All_Below20  : 智能分級 B（SPY>=20MA 標準倉 1.0x；凡 SPY<20MA 且當日跌幅 <2% 一律半注 0.5x）
   - S4_Always_Full       : 全天候滿倉 1.0x（不看 SPY 濾網）
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backtest import score_backtest as sb  # noqa: E402
from radar_signals.trend_rs_vcp import evaluate_trend_rs_vcp  # noqa: E402

CACHE_US_DIR = ROOT / "backtest" / "data_cache" / "US"
OUT_REGIME_CSV = ROOT / "backtest" / "results" / "us_weak_regime_buckets_20261210.csv"
OUT_PORT_CSV = ROOT / "backtest" / "results" / "us_weak_regime_sizing_20261210.csv"


def _stats(rets: list[float]) -> tuple[int, float, float, float]:
    if not rets:
        return 0, 0.0, 0.0, 0.0
    arr = np.array(rets, dtype=float)
    wins = arr[arr > 0]
    losses = arr[arr < 0]
    wr = float((arr > 0).mean() * 100.0)
    avg = float(arr.mean() * 100.0)
    gw = float(wins.sum()) if len(wins) else 0.0
    gl = abs(float(losses.sum())) if len(losses) else 0.0
    pf = (gw / gl) if gl > 1e-9 else (99.0 if gw > 0 else 0.0)
    return len(rets), round(wr, 2), round(pf, 2), round(avg, 2)


def run_weak_regime_experiment(years: int = 2, step_days: int = 10, hold_days: int = 21) -> tuple[pd.DataFrame, pd.DataFrame]:
    """每 10 個交易日（雙週滾動）抽樣評估近 2 年美股貼近 20 日線領頭羊在不同 SPY 政權下之 21 日（1M）與 10 日波段表現"""
    universe, _ = sb.load_universe("US")
    fee = 0.0005

    ind_frames: dict[str, pd.DataFrame] = {}
    for it in universe:
        p = CACHE_US_DIR / f"{it.ticker}.csv"
        if not p.exists():
            continue
        raw = pd.read_csv(p, index_col=0, parse_dates=True)
        if len(raw) < sb.MIN_VALID_BARS:
            continue
        try:
            ind_frames[it.ticker] = sb.attach_indicators(raw)
        except Exception:
            continue

    spy_raw = pd.read_csv(CACHE_US_DIR / "SPY.csv", index_col=0, parse_dates=True)
    spy = sb.clean_ohlcv(spy_raw)
    master = pd.DatetimeIndex(spy.index).sort_values().unique()
    spy_c = spy["Close"].reindex(master).ffill(limit=2)
    spy_sma20 = spy_c.rolling(20, min_periods=20).mean()
    spy_sma50 = spy_c.rolling(50, min_periods=50).mean()
    spy_chg1d = spy_c.pct_change() * 100.0

    close_panel = pd.DataFrame({t: ind_frames[t]["Close"] for t in ind_frames}).reindex(master)
    high_panel = pd.DataFrame({t: ind_frames[t]["High"] for t in ind_frames}).reindex(master)
    low_panel = pd.DataFrame({t: ind_frames[t]["Low"] for t in ind_frames}).reindex(master)

    window_start = master[-1] - pd.DateOffset(years=years)
    first_idx = min(max(int(master.searchsorted(pd.Timestamp(window_start))), 60), len(master) - hold_days - 2)
    added = {it.ticker: it.date_added for it in universe}

    sig_indices = list(range(first_idx, len(master) - hold_days - 1, step_days))
    print(f"[REGIME-BT] Testing {len(sig_indices)} bi-weekly signal dates across {len(ind_frames)} US stocks...", flush=True)

    events: list[dict] = []
    top3_by_idx: dict[int, tuple[str, list[dict]]] = {}

    for idx in sig_indices:
        ts = pd.Timestamp(master[idx])
        sc = float(spy_c.iloc[idx])
        s20 = float(spy_sma20.iloc[idx])
        s50 = float(spy_sma50.iloc[idx])
        schg = float(spy_chg1d.iloc[idx])

        if sc >= s20:
            regime = "1_SPY_Bull (>=20MA)"
        elif sc >= s50 and schg > -2.0:
            regime = "2_SPY_MildWeak (<20MA & >=50MA, chg>-2%)"
        else:
            regime = "3_SPY_DeepWeak (<50MA or crash<=-2%)"

        bt = spy_c.iloc[: idx + 1].dropna().tail(260)
        near_cands: list[dict] = []

        for tk, f in ind_frames.items():
            if not sb.eligible_at(f, ts, sb.MIN_DOLLAR_ADV20["US"], added.get(tk)):
                continue
            hist = f.loc[:ts].tail(260)
            if len(hist) < 65:
                continue
            last_row = hist.iloc[-1]
            c_val = float(last_row["Close"])
            b_mid = float(last_row.get("BOLL_MID", np.nan))
            b_up = float(last_row.get("BOLL_UPPER", np.nan))
            b_low = float(last_row.get("BOLL_LOWER", np.nan))
            if not (np.isfinite(b_mid) and b_mid > 0):
                continue
            dist_pct = (c_val - b_mid) / b_mid * 100.0
            bw_pct = ((b_up - b_low) / b_mid * 100.0) if (np.isfinite(b_up) and np.isfinite(b_low)) else 99.0
            # 僅取網頁第一梯隊：貼近 20 日線 (-1.5% ~ +5.0%) 且非橫線鎖死 (bw >= 3.0%)
            if not (-1.5 <= dist_pct <= 5.0) or bw_pct < 3.0:
                continue

            sig = evaluate_trend_rs_vcp(hist, bt, "US")
            if not (sig.get("trend_ok") and sig.get("rs_value") is not None and float(sig["rs_value"]) > 0):
                continue

            gate_score = sb.score_at(f, ts, timeframe="1d") or 0.0
            rs_v = float(sig["rs_value"])
            vcp_ok = bool(sig.get("vcp_tight"))
            rank_score = rs_v + (5.0 if vcp_ok else 0.0)
            near_cands.append({
                "ticker": tk,
                "rs_value": rs_v,
                "vcp_tight": vcp_ok,
                "gate_score": float(gate_score),
                "rank_score": rank_score,
            })

        near_cands.sort(key=lambda x: (x["rank_score"], x["gate_score"]), reverse=True)
        top_picks = near_cands[:5]

        # 模擬 T+1 進場，附 -7% 硬止蝕 / +15% 止賺 或 21 日到期平倉（貼近富途 OCO 實戰）
        entry_i = idx + 1
        end_i = min(entry_i + hold_days, len(master) - 1)
        picked_with_ret = []
        for rank_pos, item in enumerate(top_picks, start=1):
            tk = item["ticker"]
            p_entry = close_panel.at[master[entry_i], tk]
            if pd.isna(p_entry) or p_entry <= 0:
                continue
            p_entry = float(p_entry)
            stop_px = p_entry * 0.93
            tp_px = p_entry * 1.15
            oco_ret = None
            for d_i in range(entry_i + 1, end_i + 1):
                lo = low_panel.at[master[d_i], tk]
                hi = high_panel.at[master[d_i], tk]
                if pd.notna(lo) and float(lo) <= stop_px:
                    oco_ret = -0.07 - fee
                    break
                if pd.notna(hi) and float(hi) >= tp_px:
                    oco_ret = 0.15 - fee
                    break
            if oco_ret is None:
                p_exit = close_panel.at[master[end_i], tk]
                if pd.isna(p_exit):
                    continue
                oco_ret = float(p_exit) / p_entry - 1.0 - fee

            raw_21_ret = float(close_panel.at[master[end_i], tk]) / p_entry - 1.0 - fee
            rec = {
                **item,
                "sig_date": ts.strftime("%Y-%m-%d"),
                "regime": regime,
                "rank_pos": rank_pos,
                "oco_ret": oco_ret,
                "hold21_ret": raw_21_ret,
            }
            events.append(rec)
            if rank_pos <= 3:
                picked_with_ret.append(rec)

        top3_by_idx[idx] = (regime, picked_with_ret)

    ev_df = pd.DataFrame(events)

    # 1. 按 SPY 政權 & 四關分數高低 & VCP 分桶統計
    rows_b = []
    for grp_title, sub in (
        ("ALL_Near20MA_Top5", ev_df),
        ("Regime1: SPY >= 20MA (偏強)", ev_df[ev_df["regime"].str.startswith("1_")]),
        ("Regime2: SPY < 20MA 但 >= 50MA (輕微偏弱)", ev_df[ev_df["regime"].str.startswith("2_")]),
        ("Regime3: SPY < 50MA 或急挫 >=2% (深度轉弱)", ev_df[ev_df["regime"].str.startswith("3_")]),
        ("Sub: 輕微偏弱 + VCP=True", ev_df[ev_df["regime"].str.startswith("2_") & (ev_df["vcp_tight"] == True)]),
        ("Sub: 輕微偏弱 + VCP=False", ev_df[ev_df["regime"].str.startswith("2_") & (ev_df["vcp_tight"] == False)]),
        ("GateCheck: 四關低分 (< 5.0, 如回踩中軌股)", ev_df[ev_df["gate_score"] < 5.0]),
        ("GateCheck: 四關中高分 (>= 5.0)", ev_df[ev_df["gate_score"] >= 5.0]),
        ("Weak+GateLow: SPY<20MA 且 四關<5.0", ev_df[(~ev_df["regime"].str.startswith("1_")) & (ev_df["gate_score"] < 5.0)]),
        ("Weak+GateHigh: SPY<20MA 且 四關>=5.0", ev_df[(~ev_df["regime"].str.startswith("1_")) & (ev_df["gate_score"] >= 5.0)]),
    ):
        n, wr_oco, pf_oco, avg_oco = _stats(sub["oco_ret"].dropna().tolist() if not sub.empty else [])
        _, wr_h21, pf_h21, avg_h21 = _stats(sub["hold21_ret"].dropna().tolist() if not sub.empty else [])
        rows_b.append({
            "Segment": grp_title,
            "Trades": n,
            "OCO_WinRate_Pct": wr_oco,
            "OCO_PF": pf_oco,
            "OCO_AvgRet_Pct": avg_oco,
            "Hold21_WinRate_Pct": wr_h21,
            "Hold21_PF": pf_h21,
            "Hold21_AvgRet_Pct": avg_h21,
        })
    bucket_df = pd.DataFrame(rows_b)

    # 2. 對比 4 種倉位開關策略（以無重疊 21 日步進子集計算真實資金曲線與最大回撤）
    non_overlap_indices = sig_indices[::2]  # 10 * 2 = 20 trading days non-overlapping
    strategies = (
        ("S1_Stop_Below20MA", "舊版保守：凡 SPY<20MA 一律 0% 罷買"),
        ("S2_Half_MildWeak_Stop_Below50MA", "分級 A：SPY>=20MA 滿倉｜20~50MA間半注(0.5x)｜<50MA停買"),
        ("S3_Half_All_Below20MA", "分級 B：SPY>=20MA 滿倉｜凡 SPY<20MA(無2%股災)一律半注(0.5x)"),
        ("S4_Always_Full", "全天候進攻：無視 SPY 強弱一律標準滿倉(1.0x)"),
    )

    port_rows = []
    for s_key, s_label in strategies:
        eq = 1.0
        peak = 1.0
        max_dd = 0.0
        p_rets = []
        active_periods = 0

        for idx in non_overlap_indices:
            reg, picks = top3_by_idx[idx]
            if not picks:
                p_rets.append(0.0)
                continue

            if s_key == "S1_Stop_Below20MA":
                mult = 1.0 if reg.startswith("1_") else 0.0
            elif s_key == "S2_Half_MildWeak_Stop_Below50MA":
                mult = 1.0 if reg.startswith("1_") else (0.5 if reg.startswith("2_") else 0.0)
            elif s_key == "S3_Half_All_Below20MA":
                sc = float(spy_c.iloc[idx])
                schg = float(spy_chg1d.iloc[idx])
                mult = 1.0 if reg.startswith("1_") else (0.5 if schg > -2.0 else 0.0)
            else:
                mult = 1.0

            if mult <= 0.0:
                p_rets.append(0.0)
                continue

            active_periods += 1
            raw_r = float(np.mean([p["oco_ret"] for p in picks]))
            eff_r = raw_r * mult
            p_rets.append(eff_r)
            eq *= (1.0 + eff_r)
            peak = max(peak, eq)
            max_dd = min(max_dd, (eq / peak) - 1.0)

        active_only = [r for r in p_rets if abs(r) > 1e-9]
        _, wr_p, pf_p, avg_p = _stats(active_only)
        cum_ret = (eq - 1.0) * 100.0
        calmar_like = round(cum_ret / abs(max_dd * 100.0), 2) if max_dd < -1e-6 else 99.0
        port_rows.append({
            "Strategy": s_key,
            "Label": s_label,
            "Active_Periods": f"{active_periods}/{len(non_overlap_indices)}",
            "Period_WinRate_Pct": wr_p,
            "Period_PF": pf_p,
            "Cum_Return_Pct": round(cum_ret, 2),
            "Max_Drawdown_Pct": round(max_dd * 100.0, 2),
            "Return_to_DD_Ratio": calmar_like,
        })

    port_df = pd.DataFrame(port_rows)
    OUT_REGIME_CSV.parent.mkdir(parents=True, exist_ok=True)
    bucket_df.to_csv(OUT_REGIME_CSV, index=False, encoding="utf-8-sig")
    port_df.to_csv(OUT_PORT_CSV, index=False, encoding="utf-8-sig")
    return bucket_df, port_df


def main() -> int:
    b_df, p_df = run_weak_regime_experiment()
    print("\n=== [1] 美股貼近20日線領頭羊：不同 SPY 大市政權 & 四關分數分桶實證 (OCO -7%/+15% vs 純持有21日) ===")
    print(b_df.to_string(index=False))
    print("\n=== [2] 4 種大市偏弱倉位開關組合對比 (Top 3 集中倉, 2年無前瞻模擬) ===")
    print(p_df.to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
