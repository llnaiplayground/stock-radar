# -*- coding: utf-8 -*-
"""
backtest/regime_exit_protection_bt.py
純研究・零未來函數 2 年回測：驗證美股 (503 股) 與港股 (85 股) 在「大市氣氛轉差 (紅燈／急挫 >=2%／VIX>=22)」時，
主動提早鎖利／減半／清倉逃生門對總回報、Profit Factor、最大回撤、OOS 6 個月與離場後 10 日走勢之真實影響。

嚴格零未來函數紀律：
- 大市燈號 / VIX / 個股收市價 / MA20 僅於當日 T 收市後評估。
- 收緊止蝕價於 T+1 日盤中起生效。
- 強制提早沽出（全倉或半倉）於 T+1 日收市價執行（若 T+1 盤中已先觸及 SL/TP 則按 SL/TP 結算）。
- 扣除真實雙邊交易成本：美股 0.10% (單邊 0.05%)，港股 0.38% (單邊 0.19%)。
- 不改動任何實盤程式碼、Prompt 或排程。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backtest import score_backtest as sb  # noqa: E402
from backtest.us_dual_track_breakout_bt import build_dual_track_dataset  # noqa: E402
from backtest.vix_regime_backtest import _load_tz_normalized_csv  # noqa: E402

CACHE_US_DIR = ROOT / "backtest" / "data_cache" / "US"
CACHE_HK_DIR = ROOT / "backtest" / "data_cache" / "HK"
RESULTS_DIR = ROOT / "backtest" / "results"
OUT_US_CSV = RESULTS_DIR / "regime_exit_protection_us.csv"
OUT_HK_CSV = RESULTS_DIR / "regime_exit_protection_hk.csv"


@dataclass
class OpenPos:
    ticker: str
    entry_idx: int
    entry_date: str
    entry_px: float
    shares: float
    cost_basis: float
    stop_px: float
    tp_px: float
    step_stage: int = 0
    trimmed: bool = False
    pending_exit: str | None = None  # "FULL:<reason>" or "HALF:<reason>"


def _calc_pf_from_list(vals: list[float]) -> float:
    wins = sum(v for v in vals if v > 0)
    losses = abs(sum(v for v in vals if v < 0))
    if losses <= 1e-12:
        return 99.0 if wins > 0 else 0.0
    return wins / losses


def _forward_10d_ret(close_p: pd.DataFrame, master: pd.DatetimeIndex, d_idx: int, ticker: str, exit_px: float) -> float | None:
    fwd_i = min(d_idx + 10, len(master) - 1)
    if fwd_i <= d_idx or exit_px <= 0:
        return None
    fwd_px = close_p.at[master[fwd_i], ticker]
    if pd.isna(fwd_px) or float(fwd_px) <= 0:
        return None
    return (float(fwd_px) / exit_px - 1.0) * 100.0


def _summarize(
    market: str,
    variant: str,
    desc: str,
    eq_curve: list[float],
    oos_offset: int,
    closed_rows: list[dict],
) -> dict:
    eq = np.array(eq_curve, dtype=float)
    peak = np.maximum.accumulate(eq)
    dd = (eq / peak - 1.0) * 100.0
    tot_ret = float((eq[-1] / eq[0] - 1.0) * 100.0)
    max_dd = float(dd.min()) if len(dd) else 0.0
    r_dd = (tot_ret / abs(max_dd)) if max_dd < -1e-6 else 0.0

    oos_eq = eq[oos_offset:] if oos_offset < len(eq) else eq
    oos_peak = np.maximum.accumulate(oos_eq)
    oos_dd = float(((oos_eq / oos_peak - 1.0) * 100.0).min()) if len(oos_eq) else 0.0
    oos_ret = float((oos_eq[-1] / oos_eq[0] - 1.0) * 100.0) if len(oos_eq) >= 2 else 0.0

    rets = [r["net_ret"] for r in closed_rows]
    pnls = [r["pnl"] for r in closed_rows]
    wins = sum(1 for r in rets if r > 0)
    wr = (wins / len(rets) * 100.0) if rets else 0.0
    t_pf = _calc_pf_from_list(rets)
    d_pf = _calc_pf_from_list(pnls)

    oos_rows = [r for r in closed_rows if r["phase"] == "OOS"]
    oos_pf = _calc_pf_from_list([r["net_ret"] for r in oos_rows]) if oos_rows else 0.0

    early_rows = [r for r in closed_rows if r["exit_reason"].startswith("EARLY_")]
    fwd_vals = [r["fwd10d_pct"] for r in early_rows if r.get("fwd10d_pct") is not None]
    fwd10_avg = float(np.mean(fwd_vals)) if fwd_vals else None

    return {
        "Market": market,
        "Variant": variant,
        "Desc": desc,
        "Trades": len(closed_rows),
        "Early_Exits": len(early_rows),
        "WinRate_Pct": round(wr, 2),
        "Trade_PF": round(t_pf, 2),
        "Dollar_PF": round(d_pf, 2),
        "TotRet_2Y_Pct": round(tot_ret, 2),
        "MaxDD_2Y_Pct": round(max_dd, 2),
        "Ret_to_DD": round(r_dd, 2),
        "OOS_6M_Ret_Pct": round(oos_ret, 2),
        "OOS_6M_PF": round(oos_pf, 2),
        "OOS_6M_MaxDD_Pct": round(oos_dd, 2),
        "PostExit10d_Avg_Pct": round(fwd10_avg, 2) if fwd10_avg is not None else None,
    }


def _simulate_portfolio(
    market: str,
    variant: str,
    desc: str,
    master: pd.DatetimeIndex,
    first_idx: int,
    oos_start_idx: int,
    close_p: pd.DataFrame,
    high_p: pd.DataFrame,
    low_p: pd.DataFrame,
    ma20_p: pd.DataFrame,
    signals: dict[int, dict],
    mkt_red: np.ndarray,
    mkt_stress: np.ndarray,
    fee_side: float,
    max_hold_days: int,
    entry_builder,
    step_l1_gain: float = 0.10,
    step_l1_sl: float = 0.05,
    step_l1_tp: float = 0.24,
    step_l2_gain: float = 0.22,
    step_l2_sl: float = 0.15,
    step_l2_tp: float = 0.38,
) -> dict:
    max_slots = 6
    max_new_per_week = 2
    cash = 1.0
    last_known_px: dict[str, float] = {}
    open_positions: list[OpenPos] = []
    pending_orders: list[dict] = []
    closed_rows: list[dict] = []
    eq_curve: list[float] = []

    def _equity(dt: pd.Timestamp) -> float:
        mtm = 0.0
        for p in open_positions:
            px = close_p.at[dt, p.ticker]
            if pd.notna(px) and float(px) > 0:
                last_known_px[p.ticker] = float(px)
            mtm += p.shares * last_known_px.get(p.ticker, p.entry_px)
        return cash + mtm

    for d in range(first_idx, len(master)):
        dt = master[d]
        is_red = bool(mkt_red[d])
        is_stress = bool(mkt_stress[d])

        still_open: list[OpenPos] = []
        for p in open_positions:
            if d <= p.entry_idx:
                still_open.append(p)
                continue

            lo = low_p.at[dt, p.ticker]
            hi = high_p.at[dt, p.ticker]
            cl = close_p.at[dt, p.ticker]
            if pd.notna(cl) and float(cl) > 0:
                last_known_px[p.ticker] = float(cl)
            cl_f = float(cl) if (pd.notna(cl) and float(cl) > 0) else last_known_px.get(p.ticker, p.entry_px)

            held_days = d - p.entry_idx
            exit_px = None
            exit_reason = None

            # 1) Intraday SL / TP checked first (zero look-ahead)
            if pd.notna(lo) and float(lo) <= p.stop_px:
                exit_px = p.stop_px
                exit_reason = "SL" if p.step_stage == 0 else f"STEP{p.step_stage}_SL"
            elif pd.notna(hi) and float(hi) >= p.tp_px:
                exit_px = p.tp_px
                exit_reason = "TP" if p.step_stage == 0 else f"STEP{p.step_stage}_TP"
            elif p.pending_exit is not None:
                kind, tag = p.pending_exit.split(":", 1)
                p.pending_exit = None
                if kind == "FULL":
                    exit_px = cl_f
                    exit_reason = f"EARLY_{tag}"
                elif kind == "HALF" and not p.trimmed:
                    sell_shares = p.shares * 0.5
                    slice_cost = p.cost_basis * 0.5
                    proceeds = sell_shares * cl_f * (1.0 - fee_side)
                    cash += proceeds
                    p.shares -= sell_shares
                    p.cost_basis -= slice_cost
                    p.trimmed = True
                    closed_rows.append({
                        "ticker": p.ticker,
                        "exit_reason": f"EARLY_{tag}",
                        "net_ret": (proceeds / slice_cost) - 1.0,
                        "pnl": proceeds - slice_cost,
                        "phase": "OOS" if p.entry_idx >= oos_start_idx else "IS",
                        "fwd10d_pct": _forward_10d_ret(close_p, master, d, p.ticker, cl_f),
                    })
            if exit_px is None and held_days >= max_hold_days:
                exit_px = cl_f
                exit_reason = "TIME"

            if exit_px is not None:
                proceeds = p.shares * exit_px * (1.0 - fee_side)
                cash += proceeds
                fwd10 = _forward_10d_ret(close_p, master, d, p.ticker, exit_px) if str(exit_reason).startswith("EARLY_") else None
                closed_rows.append({
                    "ticker": p.ticker,
                    "exit_reason": exit_reason,
                    "net_ret": (proceeds / p.cost_basis) - 1.0,
                    "pnl": proceeds - p.cost_basis,
                    "phase": "OOS" if p.entry_idx >= oos_start_idx else "IS",
                    "fwd10d_pct": fwd10,
                })
                continue

            # 2) EOD StepUp 1B evaluation (effective d+1 onward)
            m20_v = ma20_p.at[dt, p.ticker]
            above_ma20 = pd.notna(m20_v) and cl_f >= float(m20_v)
            if above_ma20:
                if p.step_stage < 2 and cl_f >= p.entry_px * (1.0 + step_l2_gain):
                    p.stop_px = max(p.stop_px, p.entry_px * (1.0 + step_l2_sl))
                    p.tp_px = max(p.tp_px, p.entry_px * (1.0 + step_l2_tp))
                    p.step_stage = 2
                elif p.step_stage < 1 and cl_f >= p.entry_px * (1.0 + step_l1_gain):
                    p.stop_px = max(p.stop_px, p.entry_px * (1.0 + step_l1_sl))
                    p.tp_px = max(p.tp_px, p.entry_px * (1.0 + step_l1_tp))
                    p.step_stage = 1

            # 3) EOD Market-Deterioration Early-Exit / Profit-Lock Rules (effective d+1 onward)
            gain = (cl_f / p.entry_px) - 1.0
            if variant == "E1_Red_TrailBE_Gain5" and is_red and gain >= 0.05:
                p.stop_px = max(p.stop_px, p.entry_px * 1.01)
            elif variant == "E2_Red_SellHalf_Gain5" and is_red and (not p.trimmed) and gain >= 0.05:
                p.stop_px = max(p.stop_px, p.entry_px * 1.01)
                p.pending_exit = "HALF:RED_TRIM5"
            elif variant == "E3_Red_ExitWinners_Gain4" and is_red and gain >= 0.04:
                p.pending_exit = "FULL:RED_WIN4"
            elif variant == "E4_Red_ExitAll" and is_red:
                p.pending_exit = "FULL:RED_ALL"
            elif variant == "E5_Red_OnlyBroken20MA" and is_red:
                if pd.notna(m20_v) and cl_f < float(m20_v):
                    p.pending_exit = "FULL:RED_BRK20"
                elif gain >= 0.05:
                    p.stop_px = max(p.stop_px, p.entry_px * 1.01)
            elif variant == "E6_VIX22_or_Red_TrailBE_Gain5" and is_stress and gain >= 0.05:
                p.stop_px = max(p.stop_px, p.entry_px * 1.01)

            still_open.append(p)
        open_positions = still_open

        # 4) Execute pending T+1 Close orders
        if pending_orders:
            for order in pending_orders:
                if len(open_positions) >= max_slots:
                    break
                tk = order["ticker"]
                if any(p.ticker == tk for p in open_positions):
                    continue
                p_entry = close_p.at[dt, tk]
                if pd.isna(p_entry) or float(p_entry) <= 0:
                    continue
                p_entry = float(p_entry)
                last_known_px[tk] = p_entry

                tot_eq = _equity(dt)
                target_alloc = min((tot_eq / float(max_slots)) * order["mult"], tot_eq * 0.20)
                max_afford = cash / (1.0 + fee_side)
                alloc = min(target_alloc, max_afford)
                if alloc <= 1e-6:
                    continue
                shares = alloc / p_entry
                cost_basis = alloc * (1.0 + fee_side)
                cash -= cost_basis
                open_positions.append(OpenPos(
                    ticker=tk,
                    entry_idx=d,
                    entry_date=dt.strftime("%Y-%m-%d"),
                    entry_px=p_entry,
                    shares=shares,
                    cost_basis=cost_basis,
                    stop_px=p_entry * (1.0 - order["stop_pct"]),
                    tp_px=p_entry * (1.0 + order["tp_pct"]),
                ))
            pending_orders = []

        # 5) Weekly entry signal at EOD d
        if d in signals and (d + 1) < len(master):
            avail = max_slots - len(open_positions)
            if avail > 0:
                pending_orders = entry_builder(signals[d], {p.ticker for p in open_positions}, min(max_new_per_week, avail))

        eq_curve.append(_equity(dt))

    # Mark-to-market close at end of window
    final_dt = master[-1]
    for p in open_positions:
        cl = close_p.at[final_dt, p.ticker]
        exit_px = float(cl) if (pd.notna(cl) and float(cl) > 0) else last_known_px.get(p.ticker, p.entry_px)
        proceeds = p.shares * exit_px * (1.0 - fee_side)
        closed_rows.append({
            "ticker": p.ticker,
            "exit_reason": "EOD",
            "net_ret": (proceeds / p.cost_basis) - 1.0,
            "pnl": proceeds - p.cost_basis,
            "phase": "OOS" if p.entry_idx >= oos_start_idx else "IS",
            "fwd10d_pct": None,
        })

    return _summarize(market, variant, desc, eq_curve, max(0, oos_start_idx - first_idx), closed_rows)


def _us_entry_builder(sig: dict, open_tks: set[str], quota: int) -> list[dict]:
    base_mult = float(sig.get("s2_vix22_mult", 0.0))
    if base_mult <= 0.0:
        return []
    chosen: list[dict] = []
    for cand in sig.get("pullback", []):
        tk = cand["ticker"]
        if tk in open_tks:
            continue
        atr_v = float(cand["atr14_pct"])
        stop_pct = float(np.clip((2.5 * atr_v) / 100.0, 0.05, 0.12))
        tp_pct = stop_pct * (15.0 / 7.0)
        vol_mult = float(np.clip(0.07 / stop_pct, 0.45, 1.25))
        chosen.append({"ticker": tk, "mult": base_mult * vol_mult, "stop_pct": stop_pct, "tp_pct": tp_pct})
        open_tks.add(tk)
        if len(chosen) >= quota:
            break
    return chosen


def _hk_entry_builder(sig: dict, open_tks: set[str], quota: int) -> list[dict]:
    base_mult = float(sig.get("hk_mult", 0.0))
    if base_mult <= 0.0:
        return []
    chosen: list[dict] = []
    for cand in sig.get("candidates", []):
        tk = cand["ticker"]
        if tk in open_tks:
            continue
        chosen.append({"ticker": tk, "mult": base_mult, "stop_pct": 0.08, "tp_pct": 0.18})
        open_tks.add(tk)
        if len(chosen) >= quota:
            break
    return chosen


def build_hk_dataset(years: int = 2) -> dict:
    universe, _ = sb.load_universe("HK")
    ind_frames: dict[str, pd.DataFrame] = {}
    for it in universe:
        p = CACHE_HK_DIR / f"{it.ticker}.csv"
        if not p.exists():
            continue
        raw = pd.read_csv(p, index_col=0, parse_dates=True)
        if len(raw) < sb.MIN_VALID_BARS:
            continue
        try:
            ind_frames[it.ticker] = sb.attach_indicators(raw)
        except Exception:
            continue

    bench = sb.clean_ohlcv(pd.read_csv(CACHE_HK_DIR / "2800.HK.csv", index_col=0, parse_dates=True))
    master = pd.DatetimeIndex(bench.index).sort_values().unique()
    hc = bench["Close"].reindex(master).ffill(limit=2)
    h_sma20 = hc.rolling(20, min_periods=20).mean()
    h_sma50 = hc.rolling(50, min_periods=50).mean()
    h_chg1d = hc.pct_change() * 100.0
    h_ret20 = hc.pct_change(20) * 100.0

    close_p = pd.DataFrame({t: ind_frames[t]["Close"] for t in ind_frames}).reindex(master)
    high_p = pd.DataFrame({t: ind_frames[t]["High"] for t in ind_frames}).reindex(master)
    low_p = pd.DataFrame({t: ind_frames[t]["Low"] for t in ind_frames}).reindex(master)
    ma20_p = pd.DataFrame({t: ind_frames[t]["BOLL_MID"] for t in ind_frames}).reindex(master)

    window_start = master[-1] - pd.DateOffset(years=years)
    first_idx = max(int(master.searchsorted(pd.Timestamp(window_start))), 60)
    oos_start = master[-1] - pd.DateOffset(months=6)
    oos_idx = max(int(master.searchsorted(pd.Timestamp(oos_start))), first_idx)

    hk_red = np.zeros(len(master), dtype=bool)
    for i in range(len(master)):
        c_v, s20, s50, chg = hc.iloc[i], h_sma20.iloc[i], h_sma50.iloc[i], h_chg1d.iloc[i]
        if pd.notna(s20) and pd.notna(s50):
            hk_red[i] = bool((c_v < s20 and c_v < s50) or (pd.notna(chg) and chg <= -2.0))

    added = {it.ticker: it.date_added for it in universe}
    signals_by_idx: dict[int, dict] = {}
    for idx in range(first_idx, len(master) - 1, 5):
        ts = pd.Timestamp(master[idx])
        c_v, s20, s50, chg = float(hc.iloc[idx]), float(h_sma20.iloc[idx]), float(h_sma50.iloc[idx]), float(h_chg1d.iloc[idx])
        if hk_red[idx]:
            hk_mult = 0.0
        elif c_v >= s20 and c_v >= s50:
            hk_mult = 1.0
        else:
            hk_mult = 0.5
        br20 = float(h_ret20.iloc[idx]) if pd.notna(h_ret20.iloc[idx]) else 0.0

        cands: list[dict] = []
        if hk_mult > 0.0:
            for tk, f in ind_frames.items():
                if tk == "2800.HK":
                    continue
                if not sb.eligible_at(f, ts, sb.MIN_DOLLAR_ADV20["HK"], added.get(tk)):
                    continue
                hist = f.loc[:ts]
                if len(hist) < 55:
                    continue
                last_row = hist.iloc[-1]
                cl_v = float(last_row["Close"])
                b_mid = float(last_row.get("BOLL_MID", np.nan))
                sma50_v = float(hist["Close"].tail(50).mean())
                if not (np.isfinite(b_mid) and b_mid > 0 and cl_v >= sma50_v):
                    continue
                dist_pct = (cl_v - b_mid) / b_mid * 100.0
                if not (-2.0 <= dist_pct <= 5.0):
                    continue
                c_20 = float(hist["Close"].iloc[-21])
                rs20 = (cl_v / c_20 - 1.0) * 100.0 - br20 if c_20 > 0 else -99.0
                if rs20 <= 0.0:
                    continue
                g_score = sb.score_at(f, ts, timeframe="1d") or 0.0
                if g_score < 5.0:
                    continue
                cands.append({"ticker": tk, "gate_score": float(g_score), "rs20": rs20})
            cands.sort(key=lambda x: (x["gate_score"], x["rs20"]), reverse=True)
        signals_by_idx[idx] = {"hk_mult": hk_mult, "candidates": cands}

    return {
        "n_tickers": len(ind_frames),
        "master": master,
        "first_idx": first_idx,
        "oos_start_idx": oos_idx,
        "close_panel": close_p,
        "high_panel": high_p,
        "low_panel": low_p,
        "ma20_panel": ma20_p,
        "signals_by_idx": signals_by_idx,
        "hk_red": hk_red,
    }


def main() -> int:
    print("[US] Building 503-stock dual-track dataset...", flush=True)
    us = build_dual_track_dataset(years=2)
    master_us = us["master"]
    spy = sb.clean_ohlcv(pd.read_csv(CACHE_US_DIR / "SPY.csv", index_col=0, parse_dates=True))
    spy_c = spy["Close"].reindex(master_us).ffill(limit=2)
    spy_s20 = spy_c.rolling(20, min_periods=20).mean()
    spy_s50 = spy_c.rolling(50, min_periods=50).mean()
    spy_chg = spy_c.pct_change() * 100.0

    vix_raw = _load_tz_normalized_csv(CACHE_US_DIR / "VIX.csv")
    vix_c = vix_raw["Close"].reindex(master_us).ffill(limit=3)
    valid_vix = int(vix_c.notna().sum())
    print(f"[US] Aligned VIX non-null bars: {valid_vix}/{len(master_us)}", flush=True)
    if valid_vix == 0:
        raise RuntimeError("VIX alignment failed (all NaN).")

    us_red = np.zeros(len(master_us), dtype=bool)
    us_stress = np.zeros(len(master_us), dtype=bool)
    for i in range(len(master_us)):
        sc, s20, s50, chg, vx = spy_c.iloc[i], spy_s20.iloc[i], spy_s50.iloc[i], spy_chg.iloc[i], vix_c.iloc[i]
        red = bool((pd.notna(s20) and pd.notna(s50) and sc < s20 and sc < s50) or (pd.notna(chg) and chg <= -2.0))
        us_red[i] = red
        us_stress[i] = bool(red or (pd.notna(vx) and float(vx) >= 22.0))
    print(f"[US] In-window Red days: {int(us_red[us['first_idx']:].sum())} | Stress(Red or VIX>=22) days: {int(us_stress[us['first_idx']:].sum())}", flush=True)

    us_variants = [
        ("E0_Baseline_Live1B", "現行：無大市轉差早走"),
        ("E1_Red_TrailBE_Gain5", "紅燈日浮盈>=5%移保本+1%"),
        ("E2_Red_SellHalf_Gain5", "紅燈日浮盈>=5%先沽半+餘半保本+1%"),
        ("E3_Red_ExitWinners_Gain4", "紅燈日浮盈>=4%全數落袋"),
        ("E4_Red_ExitAll", "紅燈日全倉無差別離場"),
        ("E5_Red_OnlyBroken20MA", "紅燈日只沽穿20MA股(企穩>=5%移保本)"),
        ("E6_VIX22_or_Red_TrailBE_Gain5", "紅燈或VIX>=22浮盈>=5%移保本+1%"),
    ]
    us_rows = [
        _simulate_portfolio(
            "US", key, desc,
            master_us, us["first_idx"], us["oos_start_idx"],
            us["close_panel"], us["high_panel"], us["low_panel"], us["ma20_panel"],
            us["signals_by_idx"], us_red, us_stress,
            fee_side=0.0005, max_hold_days=21, entry_builder=_us_entry_builder,
        )
        for key, desc in us_variants
    ]
    us_df = pd.DataFrame(us_rows)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    us_df.to_csv(OUT_US_CSV, index=False, encoding="utf-8-sig")
    print("\n=== US (503 stocks, 2Y, S2+VIX22 + 2.5xATR + 1B + 21d) REGIME EXIT PROTECTION ===")
    print(us_df.to_string(index=False))

    print("\n[HK] Building 85-stock HK dataset...", flush=True)
    hk = build_hk_dataset(years=2)
    print(f"[HK] {hk['n_tickers']} stocks | In-window Red days: {int(hk['hk_red'][hk['first_idx']:].sum())}", flush=True)
    hk_variants = [
        ("E0_Baseline_Live1B", "現行：無大市轉差早走"),
        ("E1_Red_TrailBE_Gain5", "紅燈日浮盈>=5%移保本+1%"),
        ("E2_Red_SellHalf_Gain5", "紅燈日浮盈>=5%先沽半+餘半保本+1%"),
        ("E3_Red_ExitWinners_Gain4", "紅燈日浮盈>=4%全數落袋"),
        ("E4_Red_ExitAll", "紅燈日全倉無差別離場"),
        ("E5_Red_OnlyBroken20MA", "紅燈日只沽穿20MA股(企穩>=5%移保本)"),
    ]
    hk_rows = [
        _simulate_portfolio(
            "HK", key, desc,
            hk["master"], hk["first_idx"], hk["oos_start_idx"],
            hk["close_panel"], hk["high_panel"], hk["low_panel"], hk["ma20_panel"],
            hk["signals_by_idx"], hk["hk_red"], hk["hk_red"],
            fee_side=0.0019, max_hold_days=35, entry_builder=_hk_entry_builder,
        )
        for key, desc in hk_variants
    ]
    hk_df = pd.DataFrame(hk_rows)
    hk_df.to_csv(OUT_HK_CSV, index=False, encoding="utf-8-sig")
    print("\n=== HK (85 stocks, 2Y, 4-Gate + -8%/+18% + 1B + 35d, 0.38% fee) REGIME EXIT PROTECTION ===")
    print(hk_df.to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
