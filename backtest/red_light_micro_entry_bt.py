# -*- coding: utf-8 -*-
"""
backtest/red_light_micro_entry_bt.py
零未來函數專項回測：驗證美股 (SPY) 與港股 (2800.HK) 在「紅燈深度偏弱」時，
嚴格停買 (0.0x) vs 微注/半注試倉 (0.30x / 0.50x) 對長期勝率、Profit Factor 與最大回撤之影響。

設計原則：
1. 嚴格零未來函數：T 日收市產生訊號 -> T+1 收市價進場 -> T+2..T+21 盤中 Low/High 判定 OCO 止蝕/止賺。
2. 扣除真實雙邊交易成本：美股 0.05%，港股 0.38%（含雙邊印花稅 + 佣金/平台費/徵費）。
3. 四級大市燈號對齊實盤：
   - 1_GREEN          : Close >= SMA20 且 Close >= SMA50
   - 2_YELLOW_PULLBACK: Close < SMA20 且 Close >= SMA50 且 單日跌幅 > -2.0%
   - 3_YELLOW_REBOUND : Close >= SMA20 且 Close < SMA50 且 單日跌幅 > -2.0%
   - 4_RED_DEEP       : (Close < SMA20 且 Close < SMA50) 或 單日急挫 <= -2.0%
4. 使用無重疊 21 日步進組合對比真實淨值、最大回撤與回報回撤比 (Calmar-like)。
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
CACHE_HK_DIR = ROOT / "backtest" / "data_cache" / "HK"
OUT_US_CSV = ROOT / "backtest" / "results" / "red_light_micro_entry_us.csv"
OUT_HK_CSV = ROOT / "backtest" / "results" / "red_light_micro_entry_hk.csv"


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


def _classify_regime(c: float, s20: float, s50: float, chg1d: float) -> str:
    if c >= s20 and c >= s50:
        return "1_GREEN"
    if chg1d <= -2.0:
        return "4_RED_DEEP"
    if c < s20 and c >= s50:
        return "2_YELLOW_PULLBACK"
    if c >= s20 and c < s50:
        return "3_YELLOW_REBOUND"
    return "4_RED_DEEP"


def _sim_oco(
    entry_px: float,
    d_lows: list[float],
    d_highs: list[float],
    exit_px: float,
    sl_pct: float,
    tp_pct: float,
    fee: float,
) -> tuple[float, float]:
    stop_px = entry_px * (1.0 - sl_pct)
    tp_px = entry_px * (1.0 + tp_pct)
    oco_ret = None
    for lo, hi in zip(d_lows, d_highs):
        if pd.notna(lo) and float(lo) <= stop_px:
            oco_ret = -sl_pct - fee
            break
        if pd.notna(hi) and float(hi) >= tp_px:
            oco_ret = tp_pct - fee
            break
    hold_ret = (exit_px / entry_px - 1.0 - fee) if pd.notna(exit_px) else 0.0
    if oco_ret is None:
        oco_ret = hold_ret
    return oco_ret, hold_ret


def _load_market_frames(market: str, cache_dir: Path, bench_file: str):
    universe, _ = sb.load_universe(market)
    ind_frames: dict[str, pd.DataFrame] = {}
    for it in universe:
        p = cache_dir / f"{it.ticker}.csv"
        if not p.exists():
            continue
        raw = pd.read_csv(p, index_col=0, parse_dates=True)
        if len(raw) < sb.MIN_VALID_BARS:
            continue
        try:
            ind_frames[it.ticker] = sb.attach_indicators(raw)
        except Exception:
            continue
    bench_raw = pd.read_csv(cache_dir / bench_file, index_col=0, parse_dates=True)
    bench = sb.clean_ohlcv(bench_raw)
    master = pd.DatetimeIndex(bench.index).sort_values().unique()
    bc = bench["Close"].reindex(master).ffill(limit=2)
    return universe, ind_frames, master, bc


def run_us_backtest(years: int = 2, step_days: int = 10, hold_days: int = 21) -> pd.DataFrame:
    fee = 0.0005
    sl_pct, tp_pct = 0.07, 0.15
    universe, ind_frames, master, spy_c = _load_market_frames("US", CACHE_US_DIR, "SPY.csv")
    spy_sma20 = spy_c.rolling(20, min_periods=20).mean()
    spy_sma50 = spy_c.rolling(50, min_periods=50).mean()
    spy_chg1d = spy_c.pct_change() * 100.0

    close_panel = pd.DataFrame({t: ind_frames[t]["Close"] for t in ind_frames}).reindex(master)
    high_panel = pd.DataFrame({t: ind_frames[t]["High"] for t in ind_frames}).reindex(master)
    low_panel = pd.DataFrame({t: ind_frames[t]["Low"] for t in ind_frames}).reindex(master)
    added = {it.ticker: it.date_added for it in universe}

    window_start = master[-1] - pd.DateOffset(years=years)
    first_idx = min(max(int(master.searchsorted(pd.Timestamp(window_start))), 60), len(master) - hold_days - 2)
    sig_indices = list(range(first_idx, len(master) - hold_days - 1, step_days))
    print(f"[US] {len(sig_indices)} bi-weekly dates across {len(ind_frames)} stocks ({master[first_idx].date()}..{master[-1].date()})", flush=True)

    events: list[dict] = []
    by_idx: dict[int, dict] = {}

    for idx in sig_indices:
        ts = pd.Timestamp(master[idx])
        sc = float(spy_c.iloc[idx])
        s20 = float(spy_sma20.iloc[idx])
        s50 = float(spy_sma50.iloc[idx])
        schg = float(spy_chg1d.iloc[idx])
        sc_3d_ago = float(spy_c.iloc[idx - 3]) if idx >= 3 else sc
        regime = _classify_regime(sc, s20, s50, schg)
        stabilizing = (schg > -1.5) and (sc > sc_3d_ago)

        bt = spy_c.iloc[: idx + 1].dropna().tail(260)
        cands: list[dict] = []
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
            rs_v = float(sig["rs_value"])
            vcp_ok = bool(sig.get("vcp_tight"))
            gate_score = sb.score_at(f, ts, timeframe="1d") or 0.0
            elite = (rs_v >= 25.0) and vcp_ok and (-1.5 <= dist_pct <= 4.0) and (schg > -1.5)
            cands.append({
                "ticker": tk,
                "rs_value": rs_v,
                "vcp_tight": vcp_ok,
                "dist_pct": dist_pct,
                "gate_score": float(gate_score),
                "elite": elite,
                "rank_score": rs_v + (5.0 if vcp_ok else 0.0),
            })

        cands.sort(key=lambda x: (x["rank_score"], x["gate_score"]), reverse=True)
        entry_i = idx + 1
        end_i = min(entry_i + hold_days, len(master) - 1)

        enriched: list[dict] = []
        for item in cands[:5]:
            tk = item["ticker"]
            p_entry = close_panel.at[master[entry_i], tk]
            if pd.isna(p_entry) or float(p_entry) <= 0:
                continue
            lows = [low_panel.at[master[d_i], tk] for d_i in range(entry_i + 1, end_i + 1)]
            highs = [high_panel.at[master[d_i], tk] for d_i in range(entry_i + 1, end_i + 1)]
            p_exit = close_panel.at[master[end_i], tk]
            if pd.isna(p_exit):
                continue
            oco_r, hold_r = _sim_oco(float(p_entry), lows, highs, float(p_exit), sl_pct, tp_pct, fee)
            rec = {
                **item,
                "sig_date": ts.strftime("%Y-%m-%d"),
                "regime": regime,
                "spy_chg1d": schg,
                "stabilizing": stabilizing,
                "oco_ret": oco_r,
                "hold21_ret": hold_r,
            }
            enriched.append(rec)
            events.append(rec)

        by_idx[idx] = {
            "regime": regime,
            "spy_chg1d": schg,
            "stabilizing": stabilizing,
            "top3": enriched[:3],
            "top3_elite": [r for r in enriched if r["elite"]][:3],
        }

    ev_df = pd.DataFrame(events)
    rows: list[dict] = []

    def _add_bucket(label: str, sub: pd.DataFrame):
        n, wr_o, pf_o, avg_o = _stats(sub["oco_ret"].tolist() if not sub.empty else [])
        _, wr_h, pf_h, avg_h = _stats(sub["hold21_ret"].tolist() if not sub.empty else [])
        rows.append({
            "Type": "BUCKET",
            "Name": label,
            "Trades_or_Active": str(n),
            "OCO_WR_Pct": wr_o,
            "OCO_PF": pf_o,
            "OCO_AvgRet_Pct": avg_o,
            "Hold21_WR_Pct": wr_h,
            "Hold21_PF": pf_h,
            "Hold21_AvgRet_Pct": avg_h,
            "CumRet_Pct": None,
            "MaxDD_Pct": None,
            "Ret_to_DD": None,
        })

    _add_bucket("US_ALL_Top5", ev_df)
    _add_bucket("1_GREEN (SPY>=20MA & >=50MA)", ev_df[ev_df["regime"] == "1_GREEN"])
    _add_bucket("2_YELLOW_PULLBACK (<20MA & >=50MA)", ev_df[ev_df["regime"] == "2_YELLOW_PULLBACK"])
    _add_bucket("3_YELLOW_REBOUND (>=20MA & <50MA)", ev_df[ev_df["regime"] == "3_YELLOW_REBOUND"])
    _add_bucket("4_RED_DEEP (<20MA & <50MA or <=-2%)", ev_df[ev_df["regime"] == "4_RED_DEEP"])
    _add_bucket("4a_RED_Elite (RS>=25,VCP,dist<=4%,chg>-1.5%)", ev_df[(ev_df["regime"] == "4_RED_DEEP") & (ev_df["elite"] == True)])
    _add_bucket("4b_RED_Stabilizing (chg>-1.5% & SPY>3d ago)", ev_df[(ev_df["regime"] == "4_RED_DEEP") & (ev_df["stabilizing"] == True)])

    non_overlap = sig_indices[::2]
    policies = (
        ("P0_Current_RedStop", "Green 1.0x | Yellow 0.5x | Red 0.0x"),
        ("P1_Red_Micro030_All", "Green 1.0x | Yellow 0.5x | Red 0.30x (chg>-1.5%)"),
        ("P2_Red_Micro030_Elite", "Green 1.0x | Yellow 0.5x | Red 0.30x Elite only"),
        ("P3_Red_Half050_All", "Green 1.0x | Yellow 0.5x | Red 0.50x (chg>-2.0%)"),
    )
    for p_key, _p_desc in policies:
        eq, peak, max_dd = 1.0, 1.0, 0.0
        act_rets: list[float] = []
        for idx in non_overlap:
            info = by_idx[idx]
            reg = info["regime"]
            chg = info["spy_chg1d"]
            picks = info["top3"]
            mult = 0.0
            if reg == "1_GREEN":
                mult = 1.0
            elif reg in ("2_YELLOW_PULLBACK", "3_YELLOW_REBOUND"):
                mult = 0.5
            else:
                if p_key == "P0_Current_RedStop":
                    mult = 0.0
                elif p_key == "P1_Red_Micro030_All":
                    mult = 0.30 if chg > -1.5 else 0.0
                elif p_key == "P2_Red_Micro030_Elite":
                    picks = info["top3_elite"]
                    mult = 0.30 if (chg > -1.5 and picks) else 0.0
                elif p_key == "P3_Red_Half050_All":
                    mult = 0.50 if chg > -2.0 else 0.0
            if mult <= 0.0 or not picks:
                continue
            r = float(np.mean([p["oco_ret"] for p in picks])) * mult
            act_rets.append(r)
            eq *= (1.0 + r)
            peak = max(peak, eq)
            max_dd = min(max_dd, eq / peak - 1.0)
        _, wr_p, pf_p, avg_p = _stats(act_rets)
        cum = (eq - 1.0) * 100.0
        rdd = round(cum / abs(max_dd * 100.0), 2) if max_dd < -1e-6 else 99.0
        rows.append({
            "Type": "POLICY",
            "Name": p_key,
            "Trades_or_Active": f"{len(act_rets)}/{len(non_overlap)}",
            "OCO_WR_Pct": wr_p,
            "OCO_PF": pf_p,
            "OCO_AvgRet_Pct": avg_p,
            "Hold21_WR_Pct": None,
            "Hold21_PF": None,
            "Hold21_AvgRet_Pct": None,
            "CumRet_Pct": round(cum, 2),
            "MaxDD_Pct": round(max_dd * 100.0, 2),
            "Ret_to_DD": rdd,
        })

    df = pd.DataFrame(rows)
    OUT_US_CSV.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT_US_CSV, index=False, encoding="utf-8-sig")
    return df


def run_hk_backtest(years: int = 2, step_days: int = 10, hold_days: int = 21) -> pd.DataFrame:
    fee = 0.0038
    sl_pct, tp_pct = 0.08, 0.15
    universe, ind_frames, master, hsi_c = _load_market_frames("HK", CACHE_HK_DIR, "2800.HK.csv")
    h_sma20 = hsi_c.rolling(20, min_periods=20).mean()
    h_sma50 = hsi_c.rolling(50, min_periods=50).mean()
    h_chg1d = hsi_c.pct_change() * 100.0
    h_ret20 = hsi_c.pct_change(20) * 100.0

    close_panel = pd.DataFrame({t: ind_frames[t]["Close"] for t in ind_frames}).reindex(master)
    high_panel = pd.DataFrame({t: ind_frames[t]["High"] for t in ind_frames}).reindex(master)
    low_panel = pd.DataFrame({t: ind_frames[t]["Low"] for t in ind_frames}).reindex(master)
    added = {it.ticker: it.date_added for it in universe}

    window_start = master[-1] - pd.DateOffset(years=years)
    first_idx = min(max(int(master.searchsorted(pd.Timestamp(window_start))), 60), len(master) - hold_days - 2)
    sig_indices = list(range(first_idx, len(master) - hold_days - 1, step_days))
    print(f"[HK] {len(sig_indices)} bi-weekly dates across {len(ind_frames)} stocks ({master[first_idx].date()}..{master[-1].date()})", flush=True)

    events: list[dict] = []
    by_idx: dict[int, dict] = {}

    for idx in sig_indices:
        ts = pd.Timestamp(master[idx])
        hc = float(hsi_c.iloc[idx])
        s20 = float(h_sma20.iloc[idx])
        s50 = float(h_sma50.iloc[idx])
        hchg = float(h_chg1d.iloc[idx])
        br20 = float(h_ret20.iloc[idx]) if pd.notna(h_ret20.iloc[idx]) else 0.0
        regime = _classify_regime(hc, s20, s50, hchg)

        cands: list[dict] = []
        for tk, f in ind_frames.items():
            if tk == "2800.HK":
                continue
            if not sb.eligible_at(f, ts, sb.MIN_DOLLAR_ADV20["HK"], added.get(tk)):
                continue
            hist = f.loc[:ts]
            if len(hist) < 55:
                continue
            last_row = hist.iloc[-1]
            c_val = float(last_row["Close"])
            b_mid = float(last_row.get("BOLL_MID", np.nan))
            sma50 = float(hist["Close"].tail(50).mean())
            if not (np.isfinite(b_mid) and b_mid > 0 and c_val >= sma50):
                continue
            dist_pct = (c_val - b_mid) / b_mid * 100.0
            if not (-2.0 <= dist_pct <= 5.0):
                continue
            c_20 = float(hist["Close"].iloc[-21])
            rs20 = (c_val / c_20 - 1.0) * 100.0 - br20 if c_20 > 0 else -99.0
            if rs20 <= 0.0:
                continue
            gate_score = sb.score_at(f, ts, timeframe="1d") or 0.0
            if gate_score < 5.0:
                continue
            cands.append({
                "ticker": tk,
                "rs20": rs20,
                "gate_score": float(gate_score),
                "dist_pct": dist_pct,
            })

        cands.sort(key=lambda x: (x["gate_score"], x["rs20"]), reverse=True)
        entry_i = idx + 1
        end_i = min(entry_i + hold_days, len(master) - 1)
        enriched: list[dict] = []
        for item in cands[:5]:
            tk = item["ticker"]
            p_entry = close_panel.at[master[entry_i], tk]
            if pd.isna(p_entry) or float(p_entry) <= 0:
                continue
            lows = [low_panel.at[master[d_i], tk] for d_i in range(entry_i + 1, end_i + 1)]
            highs = [high_panel.at[master[d_i], tk] for d_i in range(entry_i + 1, end_i + 1)]
            p_exit = close_panel.at[master[end_i], tk]
            if pd.isna(p_exit):
                continue
            oco_r, hold_r = _sim_oco(float(p_entry), lows, highs, float(p_exit), sl_pct, tp_pct, fee)
            rec = {
                **item,
                "sig_date": ts.strftime("%Y-%m-%d"),
                "regime": regime,
                "oco_ret": oco_r,
                "hold21_ret": hold_r,
            }
            enriched.append(rec)
            events.append(rec)

        by_idx[idx] = {"regime": regime, "hchg": hchg, "top3": enriched[:3]}

    ev_df = pd.DataFrame(events)
    rows: list[dict] = []

    def _add_bucket(label: str, sub: pd.DataFrame):
        n, wr_o, pf_o, avg_o = _stats(sub["oco_ret"].tolist() if not sub.empty else [])
        _, wr_h, pf_h, avg_h = _stats(sub["hold21_ret"].tolist() if not sub.empty else [])
        rows.append({
            "Type": "BUCKET",
            "Name": label,
            "Trades_or_Active": str(n),
            "OCO_WR_Pct": wr_o,
            "OCO_PF": pf_o,
            "OCO_AvgRet_Pct": avg_o,
            "Hold21_WR_Pct": wr_h,
            "Hold21_PF": pf_h,
            "Hold21_AvgRet_Pct": avg_h,
            "CumRet_Pct": None,
            "MaxDD_Pct": None,
            "Ret_to_DD": None,
        })

    _add_bucket("HK_ALL_Top5", ev_df)
    _add_bucket("1_GREEN (2800>=20MA & >=50MA)", ev_df[ev_df["regime"] == "1_GREEN"])
    _add_bucket("2_YELLOW_PULLBACK (<20MA & >=50MA)", ev_df[ev_df["regime"] == "2_YELLOW_PULLBACK"])
    _add_bucket("3_YELLOW_REBOUND (>=20MA & <50MA)", ev_df[ev_df["regime"] == "3_YELLOW_REBOUND"])
    _add_bucket("4_RED_DEEP (<20MA & <50MA or <=-2%)", ev_df[ev_df["regime"] == "4_RED_DEEP"])

    non_overlap = sig_indices[::2]
    for p_key in ("P0_HK_RedStop", "P1_HK_Red_Micro030", "P2_HK_Red_Half050"):
        eq, peak, max_dd = 1.0, 1.0, 0.0
        act_rets: list[float] = []
        for idx in non_overlap:
            info = by_idx[idx]
            reg = info["regime"]
            picks = info["top3"]
            if reg == "1_GREEN":
                mult = 1.0
            elif reg in ("2_YELLOW_PULLBACK", "3_YELLOW_REBOUND"):
                mult = 0.5
            else:
                if p_key == "P0_HK_RedStop":
                    mult = 0.0
                elif p_key == "P1_HK_Red_Micro030":
                    mult = 0.30 if info["hchg"] > -1.5 else 0.0
                else:
                    mult = 0.50 if info["hchg"] > -2.0 else 0.0
            if mult <= 0.0 or not picks:
                continue
            r = float(np.mean([p["oco_ret"] for p in picks])) * mult
            act_rets.append(r)
            eq *= (1.0 + r)
            peak = max(peak, eq)
            max_dd = min(max_dd, eq / peak - 1.0)
        _, wr_p, pf_p, avg_p = _stats(act_rets)
        cum = (eq - 1.0) * 100.0
        rdd = round(cum / abs(max_dd * 100.0), 2) if max_dd < -1e-6 else 99.0
        rows.append({
            "Type": "POLICY",
            "Name": p_key,
            "Trades_or_Active": f"{len(act_rets)}/{len(non_overlap)}",
            "OCO_WR_Pct": wr_p,
            "OCO_PF": pf_p,
            "OCO_AvgRet_Pct": avg_p,
            "Hold21_WR_Pct": None,
            "Hold21_PF": None,
            "Hold21_AvgRet_Pct": None,
            "CumRet_Pct": round(cum, 2),
            "MaxDD_Pct": round(max_dd * 100.0, 2),
            "Ret_to_DD": rdd,
        })

    df = pd.DataFrame(rows)
    OUT_HK_CSV.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT_HK_CSV, index=False, encoding="utf-8-sig")
    return df


def main() -> int:
    us_df = run_us_backtest()
    print("\n=== US (SPY) RED-LIGHT MICRO-ENTRY BACKTEST ===")
    print(us_df.to_string(index=False))

    hk_df = run_hk_backtest()
    print("\n=== HK (2800.HK) RED-LIGHT MICRO-ENTRY BACKTEST ===")
    print(hk_df.to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
