# -*- coding: utf-8 -*-
"""
backtest/vix_regime_backtest.py
專項零未來函數回測：驗證期權隱含波動率結構 (^VIX / ^VIX3M) 能否強化現有 SPY S2 三級大市開關：
- 沿用 backtest/us_weak_regime_backtest.py 的 502 隻美股快取、貼近 20 日線 (-1.5% ~ +5.0%) 領頭羊篩選、T+1 收市進場、-7% / +15% OCO 或 21 日到期平倉、0.05% 雙邊成本
- 訊號日 idx 只讀取當日收市已知的 SPY[idx]、VIX[idx]、VIX3M[idx]，零未來函數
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
OUT_BUCKET_CSV = ROOT / "backtest" / "results" / "us_vix_regime_buckets_20261213.csv"
OUT_SIZING_CSV = ROOT / "backtest" / "results" / "us_vix_regime_sizing_20261213.csv"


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


def _load_tz_normalized_csv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, index_col=0)
    idx = pd.to_datetime(df.index, utc=True).tz_convert("America/New_York").tz_localize(None).normalize()
    df.index = idx
    return sb.clean_ohlcv(df)


def run_vix_regime_experiment(years: int = 2, step_days: int = 10, hold_days: int = 21) -> tuple[pd.DataFrame, pd.DataFrame]:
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

    spy = sb.clean_ohlcv(pd.read_csv(CACHE_US_DIR / "SPY.csv", index_col=0, parse_dates=True))
    vix_df = _load_tz_normalized_csv(CACHE_US_DIR / "VIX.csv")
    vix3m_df = _load_tz_normalized_csv(CACHE_US_DIR / "VIX3M.csv")

    master = pd.DatetimeIndex(spy.index).sort_values().unique()
    spy_c = spy["Close"].reindex(master).ffill(limit=2)
    spy_sma20 = spy_c.rolling(20, min_periods=20).mean()
    spy_sma50 = spy_c.rolling(50, min_periods=50).mean()
    spy_chg1d = spy_c.pct_change() * 100.0

    vix_c = vix_df["Close"].reindex(master).ffill(limit=2)
    vix3m_c = vix3m_df["Close"].reindex(master).ffill(limit=2)
    vix_ratio_s = vix_c / vix3m_c.replace(0.0, np.nan)

    close_panel = pd.DataFrame({t: ind_frames[t]["Close"] for t in ind_frames}).reindex(master)
    high_panel = pd.DataFrame({t: ind_frames[t]["High"] for t in ind_frames}).reindex(master)
    low_panel = pd.DataFrame({t: ind_frames[t]["Low"] for t in ind_frames}).reindex(master)

    window_start = master[-1] - pd.DateOffset(years=years)
    first_idx = min(max(int(master.searchsorted(pd.Timestamp(window_start))), 60), len(master) - hold_days - 2)
    added = {it.ticker: it.date_added for it in universe}

    sig_indices = list(range(first_idx, len(master) - hold_days - 1, step_days))
    print(f"[VIX-BT] Testing {len(sig_indices)} bi-weekly signal dates across {len(ind_frames)} US stocks...", flush=True)

    events: list[dict] = []
    meta_by_idx: dict[int, dict] = {}

    for idx in sig_indices:
        ts = pd.Timestamp(master[idx])
        sc = float(spy_c.iloc[idx])
        s20 = float(spy_sma20.iloc[idx])
        s50 = float(spy_sma50.iloc[idx])
        schg = float(spy_chg1d.iloc[idx])
        vix_val = float(vix_c.iloc[idx])
        vix3m_val = float(vix3m_c.iloc[idx])
        ratio_val = float(vix_ratio_s.iloc[idx])

        if sc >= s20:
            s2_regime = "1_Bull"
        elif sc >= s50 and schg > -2.0:
            s2_regime = "2_MildWeak"
        else:
            s2_regime = "3_DeepWeak"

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

        entry_i = idx + 1
        end_i = min(entry_i + hold_days, len(master) - 1)
        picked_top3: list[dict] = []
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

            p_end = close_panel.at[master[end_i], tk]
            if pd.isna(p_end):
                continue
            raw_21_ret = float(p_end) / p_entry - 1.0 - fee
            rec = {
                **item,
                "sig_date": ts.strftime("%Y-%m-%d"),
                "s2_regime": s2_regime,
                "vix": vix_val,
                "vix3m": vix3m_val,
                "vix_ratio": ratio_val,
                "rank_pos": rank_pos,
                "oco_ret": oco_ret,
                "hold21_ret": raw_21_ret,
            }
            events.append(rec)
            if rank_pos <= 3:
                picked_top3.append(rec)

        meta_by_idx[idx] = {
            "s2_regime": s2_regime,
            "vix": vix_val,
            "vix3m": vix3m_val,
            "vix_ratio": ratio_val,
            "picks": picked_top3,
        }

    ev_df = pd.DataFrame(events)

    # 1. VIX 水位 / 期限結構 / S2 交叉分桶統計
    bucket_specs = (
        ("ALL_Near20MA_Top5", ev_df),
        ("VIX < 16 (低波平靜)", ev_df[ev_df["vix"] < 16.0]),
        ("VIX 16~20 (正常)", ev_df[(ev_df["vix"] >= 16.0) & (ev_df["vix"] < 20.0)]),
        ("VIX 20~25 (偏高警戒)", ev_df[(ev_df["vix"] >= 20.0) & (ev_df["vix"] < 25.0)]),
        ("VIX >= 25 (恐慌急震)", ev_df[ev_df["vix"] >= 25.0]),
        ("VIX/VIX3M < 0.90 (正價差順風)", ev_df[ev_df["vix_ratio"] < 0.90]),
        ("VIX/VIX3M 0.90~1.00 (逼近警戒)", ev_df[(ev_df["vix_ratio"] >= 0.90) & (ev_df["vix_ratio"] < 1.00)]),
        ("VIX/VIX3M >= 1.00 (期限倒掛・負Gamma恐慌)", ev_df[ev_df["vix_ratio"] >= 1.00]),
        ("Cross: SPY>=20MA & Ratio<1.0", ev_df[(ev_df["s2_regime"] == "1_Bull") & (ev_df["vix_ratio"] < 1.0)]),
        ("Cross: SPY>=20MA & Ratio>=1.0", ev_df[(ev_df["s2_regime"] == "1_Bull") & (ev_df["vix_ratio"] >= 1.0)]),
        ("Cross: SPY 20~50MA & Ratio<1.0", ev_df[(ev_df["s2_regime"] == "2_MildWeak") & (ev_df["vix_ratio"] < 1.0)]),
        ("Cross: SPY 20~50MA & Ratio>=1.0", ev_df[(ev_df["s2_regime"] == "2_MildWeak") & (ev_df["vix_ratio"] >= 1.0)]),
        ("Cross: SPY 20~50MA & VIX<25", ev_df[(ev_df["s2_regime"] == "2_MildWeak") & (ev_df["vix"] < 25.0)]),
        ("Cross: SPY 20~50MA & VIX>=25", ev_df[(ev_df["s2_regime"] == "2_MildWeak") & (ev_df["vix"] >= 25.0)]),
        ("Cross: SPY<50MA & Ratio<1.0", ev_df[(ev_df["s2_regime"] == "3_DeepWeak") & (ev_df["vix_ratio"] < 1.0)]),
        ("Cross: SPY<50MA & Ratio>=1.0", ev_df[(ev_df["s2_regime"] == "3_DeepWeak") & (ev_df["vix_ratio"] >= 1.0)]),
    )

    rows_b = []
    for grp_title, sub in bucket_specs:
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

    # 2. 無重疊 20 日步進組合模擬（Baseline_S2 vs 6 種 VIX 變體）
    non_overlap_indices = sig_indices[::2]
    strategies = (
        ("Baseline_S2", "現行 S2：>=20MA滿倉 | 20~50MA半注 | <50MA停買"),
        ("S2_V1_StopInv", "S2 + 凡 VIX/VIX3M >= 1.0 停買 (0.0x)"),
        ("S2_V2_HalfInv", "S2 + 凡 VIX/VIX3M >= 1.0 注碼減半 (*0.5)"),
        ("S2_V3_StopVix25", "S2 + 凡 VIX >= 25 停買 (0.0x)"),
        ("S2_V4_CapHalfVix22", "S2 + 凡 VIX >= 22 上限壓至半注 (<=0.5x)"),
        ("S2_V5_StopInvOrVix28", "S2 + (VIX/VIX3M>=1.0 或 VIX>=28) 停買 (0.0x)"),
        ("S2_V6_ContrarianCheck", "反證：20~50MA倒掛維持1.0x 且 <50MA高恐慌VIX>=25試半注0.5x"),
    )

    port_rows = []
    for s_key, s_label in strategies:
        eq = 1.0
        peak = 1.0
        max_dd = 0.0
        p_rets = []
        active_periods = 0

        for idx in non_overlap_indices:
            meta = meta_by_idx[idx]
            picks = meta["picks"]
            if not picks:
                p_rets.append(0.0)
                continue

            reg = meta["s2_regime"]
            vix_v = meta["vix"]
            ratio_v = meta["vix_ratio"]

            base_mult = 1.0 if reg == "1_Bull" else (0.5 if reg == "2_MildWeak" else 0.0)

            if s_key == "Baseline_S2":
                mult = base_mult
            elif s_key == "S2_V1_StopInv":
                mult = 0.0 if ratio_v >= 1.0 else base_mult
            elif s_key == "S2_V2_HalfInv":
                mult = base_mult * (0.5 if ratio_v >= 1.0 else 1.0)
            elif s_key == "S2_V3_StopVix25":
                mult = 0.0 if vix_v >= 25.0 else base_mult
            elif s_key == "S2_V4_CapHalfVix22":
                mult = min(base_mult, 0.5) if vix_v >= 22.0 else base_mult
            elif s_key == "S2_V5_StopInvOrVix28":
                mult = 0.0 if (ratio_v >= 1.0 or vix_v >= 28.0) else base_mult
            elif s_key == "S2_V6_ContrarianCheck":
                if reg == "2_MildWeak" and ratio_v >= 1.0:
                    mult = 1.0
                elif reg == "3_DeepWeak" and vix_v >= 25.0:
                    mult = 0.5
                else:
                    mult = base_mult
            else:
                mult = base_mult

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
        _, wr_p, pf_p, _ = _stats(active_only)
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
    OUT_BUCKET_CSV.parent.mkdir(parents=True, exist_ok=True)
    bucket_df.to_csv(OUT_BUCKET_CSV, index=False, encoding="utf-8-sig")
    port_df.to_csv(OUT_SIZING_CSV, index=False, encoding="utf-8-sig")
    return bucket_df, port_df


def main() -> int:
    b_df, p_df = run_vix_regime_experiment()
    print("\n=== [1] VIX / VIX3M 期權恐慌結構分桶實證 (502 隻美股 2 年零未來函數 | OCO -7%/+15% vs 21日持有) ===")
    print(b_df.to_string(index=False))
    print("\n=== [2] S2 現行基準 vs VIX / VIX3M 優化組合對比 (Top 3 集中倉, 無重疊 20 日步進) ===")
    print(p_df.to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
