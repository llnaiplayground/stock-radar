# -*- coding: utf-8 -*-
"""
backtest/us_dual_track_breakout_bt.py
測試借鏡 @lee011532 之「雙線互補進場（回調 + 通道突破）」構想：
Track A (現行主力回調): -1.5% <= dist20 <= +5.0%
Track B (通道突破):
  - B1 Keltner(20, 2.0×ATR) 突破: +5.0% < dist20 <= +12.0% 且 Close > EMA20 + 2.0*ATR14
  - B2 Donchian 20 日新高放量突破: +5.0% < dist20 <= +12.0% 且 Close > max(High[t-20..t-1]) 且 Vol >= 1.2×VolMA20
  - B3 Donchian 55 日新高突破: +5.0% < dist20 <= +15.0% 且 Close > max(High[t-55..t-1])

完全零未來函數、離線讀取 backtest/data_cache/US/（2 年數據：前 18 月 IS + 近 6 月 OOS）。
純研究驗證，絕不改動任何實盤程式碼與規則。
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

from backtest import ftd_and_leader_patterns_backtest as fb  # noqa: E402
from backtest.vix_regime_backtest import _load_tz_normalized_csv  # noqa: E402
from radar_signals.trend_rs_vcp import evaluate_trend_rs_vcp  # noqa: E402

RESULTS_DIR = ROOT / "backtest" / "results"
OUT_CSV = RESULTS_DIR / "us_dual_track_breakout_20261223.csv"


@dataclass
class SimPos:
    ticker: str
    track: str  # "PULLBACK" or "BREAKOUT"
    entry_idx: int
    entry_date: str
    entry_px: float
    shares: float
    cost_basis: float
    stop_px: float
    tp_px: float
    step_stage: int = 0


@dataclass
class DualStrategyCfg:
    name: str
    desc: str
    slots_a: int
    slots_b: int
    b_pool: str | None  # "keltner" | "donch20" | "donch55" | None
    b_strong_only: bool = False


def build_dual_track_dataset(years: int = 2) -> dict:
    """預計算 2 年零未來函數之 Track A（回調）與 Track B1/B2/B3（通道突破）候選池。"""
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

    frames, closes, highs, lows, ma20_cols = {}, {}, {}, {}, {}
    csv_files = sorted(fb.CACHE_US_DIR.glob("*.csv"))
    for p in csv_files:
        tk = p.stem.upper()
        if tk in ("SPY", "VIX", "VIX3M"):
            continue
        try:
            df = _load_tz_normalized_csv(p)
            if len(df) < 120:
                continue
            frames[tk] = df
            c_re = df["Close"].reindex(master)
            closes[tk] = c_re
            highs[tk] = df["High"].reindex(master)
            lows[tk] = df["Low"].reindex(master)
            ma20_cols[tk] = df["Close"].astype(float).rolling(20, min_periods=20).mean().reindex(master)
        except Exception:
            continue

    n_tickers = len(frames)
    print(f"[DUAL-BT] Loaded {n_tickers} US tickers | master={master[first_idx].strftime('%Y-%m-%d')}..{master[-1].strftime('%Y-%m-%d')} | OOS>={master[oos_idx].strftime('%Y-%m-%d')}")

    close_p = pd.DataFrame(closes, index=master)
    high_p = pd.DataFrame(highs, index=master)
    low_p = pd.DataFrame(lows, index=master)
    ma20_p = pd.DataFrame(ma20_cols, index=master)

    ind_map = {}
    for tk, df in frames.items():
        c = df["Close"].astype(float)
        h = df["High"].astype(float)
        l = df["Low"].astype(float)
        v = df["Volume"].astype(float)

        ma20 = c.rolling(20, min_periods=20).mean()
        ema20 = c.ewm(span=20, adjust=False, min_periods=20).mean()
        sd20 = c.rolling(20, min_periods=20).std()
        bw = (4.0 * sd20 / ma20.replace(0, np.nan)) * 100.0
        dist20 = (c / ma20.replace(0, np.nan) - 1.0) * 100.0

        tr = pd.concat([(h - l), (h - c.shift(1)).abs(), (l - c.shift(1)).abs()], axis=1).max(axis=1)
        atr14 = tr.rolling(14, min_periods=14).mean()
        atr14_pct = (atr14 / c.replace(0, np.nan)) * 100.0

        ma50 = c.rolling(50, min_periods=50).mean()
        ma150 = c.rolling(150, min_periods=150).mean()
        ma200 = c.rolling(200, min_periods=200).mean()

        kc_upper20 = ema20 + 2.0 * atr14
        # Strictly shift(1) — zero look-ahead bias on Donchian breakouts
        donch20_hi = h.shift(1).rolling(20, min_periods=20).max()
        donch55_hi = h.shift(1).rolling(55, min_periods=55).max()
        vol_ma20 = v.rolling(20, min_periods=20).mean()
        vol_ratio20 = v / vol_ma20.replace(0, np.nan)

        ind_map[tk] = pd.DataFrame({
            "c": c,
            "bw": bw,
            "dist20": dist20,
            "atr_pct": atr14_pct,
            "ma50": ma50,
            "ma150": ma150,
            "ma200": ma200,
            "kc_up": kc_upper20,
            "d20_hi": donch20_hi,
            "d55_hi": donch55_hi,
            "vol_r20": vol_ratio20,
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

        bt = spy_c.iloc[: idx + 1]
        pullback_cands = []
        keltner_cands = []
        donch20_cands = []
        donch55_cands = []

        for tk, idf in ind_map.items():
            row = idf.iloc[idx]
            c_v = row["c"]
            d20 = row["dist20"]
            bw_v = row["bw"]
            atr_v = row["atr_pct"]
            m50_v = row["ma50"]
            m150_v = row["ma150"]
            m200_v = row["ma200"]
            if pd.isna(c_v) or pd.isna(d20) or pd.isna(bw_v) or pd.isna(atr_v) or pd.isna(m200_v):
                continue
            # Common live hygiene filter (including buyout-flatline guard ATR14 >= 0.8%)
            if bw_v < 3.0 or atr_v < 0.8:
                continue
            if not (c_v > m50_v > m150_v and c_v > m200_v):
                continue

            in_pullback = -1.5 <= d20 <= 5.0
            in_kc = (5.0 < d20 <= 12.0) and pd.notna(row["kc_up"]) and (c_v > row["kc_up"])
            in_d20 = (
                (5.0 < d20 <= 12.0)
                and pd.notna(row["d20_hi"])
                and (c_v > row["d20_hi"])
                and pd.notna(row["vol_r20"])
                and (row["vol_r20"] >= 1.2)
            )
            in_d55 = (5.0 < d20 <= 15.0) and pd.notna(row["d55_hi"]) and (c_v > row["d55_hi"])

            if not (in_pullback or in_kc or in_d20 or in_d55):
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

            # Note: rs_v in evaluate_trend_rs_vcp is decimal (e.g. 0.15 = +15%), matching monte_carlo_and_factor_health.py
            base_rec = {
                "ticker": tk,
                "rs_value": rs_v,
                "vcp_tight": vcp_ok,
                "rs_line_98": rs98,
                "atr14_pct": float(atr_v),
                "dist20_pct": float(d20),
                "rank_a": rs_v + (5.0 if vcp_ok else 0.0) + (15.0 if rs98 else 0.0),
                "rank_b": rs_v + (15.0 if rs98 else 0.0),
            }
            if in_pullback:
                pullback_cands.append(base_rec)
            if in_kc:
                keltner_cands.append(base_rec)
            if in_d20:
                donch20_cands.append(base_rec)
            if in_d55:
                donch55_cands.append(base_rec)

        pullback_cands.sort(key=lambda x: x["rank_a"], reverse=True)
        keltner_cands.sort(key=lambda x: x["rank_b"], reverse=True)
        donch20_cands.sort(key=lambda x: x["rank_b"], reverse=True)
        donch55_cands.sort(key=lambda x: x["rank_b"], reverse=True)

        signals_by_idx[idx] = {
            "sig_date": ts.strftime("%Y-%m-%d"),
            "s2_regime": s2_reg,
            "vix": vx,
            "s2_vix22_mult": s2_mult,
            "pullback": pullback_cands[:30],
            "keltner": keltner_cands[:30],
            "donch20": donch20_cands[:30],
            "donch55": donch55_cands[:30],
        }

    return {
        "n_tickers": n_tickers,
        "master": master,
        "first_idx": first_idx,
        "oos_start_idx": oos_idx,
        "close_panel": close_p,
        "high_panel": high_p,
        "low_panel": low_p,
        "ma20_panel": ma20_p,
        "signals_by_idx": signals_by_idx,
    }


def _calc_metrics(eq_curve: list[float], oos_offset: int, trades: list[dict], hold_mode: str, cfg: DualStrategyCfg) -> dict:
    eq = np.array(eq_curve, dtype=float)
    peak = np.maximum.accumulate(eq)
    dd = (eq / peak - 1.0) * 100.0
    cum_ret = (eq[-1] / eq[0] - 1.0) * 100.0
    max_dd = float(dd.min()) if len(dd) else 0.0

    # IS / OOS equity return
    if 0 < oos_offset < len(eq):
        is_ret = (eq[oos_offset - 1] / eq[0] - 1.0) * 100.0
        oos_ret = (eq[-1] / eq[oos_offset - 1] - 1.0) * 100.0
        oos_eq = eq[oos_offset - 1:]
        oos_pk = np.maximum.accumulate(oos_eq)
        oos_dd = float(((oos_eq / oos_pk - 1.0) * 100.0).min())
    else:
        is_ret, oos_ret, oos_dd = cum_ret, 0.0, 0.0

    def _sub_stats(tlist: list[dict]) -> tuple[int, float, float, float]:
        n = len(tlist)
        if n == 0:
            return 0, 0.0, 0.0, 0.0
        rets = np.array([t["net_ret"] for t in tlist], dtype=float)
        wr = float((rets > 0).mean() * 100.0)
        avg = float(rets.mean() * 100.0)
        gp = float(rets[rets > 0].sum())
        gl = float(-rets[rets < 0].sum())
        pf = (gp / gl) if gl > 1e-9 else (99.0 if gp > 0 else 0.0)
        return n, wr, avg, pf

    tot_n, tot_wr, tot_avg, tot_pf = _sub_stats(trades)
    is_trades = [t for t in trades if t["phase"] == "IS"]
    oos_trades = [t for t in trades if t["phase"] == "OOS"]
    is_n, is_wr, is_avg, is_pf = _sub_stats(is_trades)
    oos_n, oos_wr, oos_avg, oos_pf = _sub_stats(oos_trades)

    bo_trades = [t for t in trades if t["track"] == "BREAKOUT"]
    bo_oos = [t for t in bo_trades if t["phase"] == "OOS"]
    bo_n, bo_wr, bo_avg, bo_pf = _sub_stats(bo_trades)
    bo_oos_n, bo_oos_wr, bo_oos_avg, bo_oos_pf = _sub_stats(bo_oos)

    return {
        "Exit_Mode": hold_mode,
        "Strategy": cfg.name,
        "Desc": cfg.desc,
        "Trades": tot_n,
        "WinRate_Pct": round(tot_wr, 1),
        "Avg_Ret_Pct": round(tot_avg, 2),
        "PF": round(tot_pf, 2),
        "Cum_Ret_Pct": round(cum_ret, 2),
        "Max_DD_Pct": round(max_dd, 2),
        "Ret_DD": round(cum_ret / abs(max_dd), 2) if max_dd < -1e-6 else 0.0,
        "IS_Trades": is_n,
        "IS_Ret_Pct": round(is_ret, 2),
        "IS_PF": round(is_pf, 2),
        "OOS_Trades": oos_n,
        "OOS_Ret_Pct": round(oos_ret, 2),
        "OOS_DD_Pct": round(oos_dd, 2),
        "OOS_WR_Pct": round(oos_wr, 1),
        "OOS_PF": round(oos_pf, 2),
        "BO_Trades": bo_n,
        "BO_WR_Pct": round(bo_wr, 1),
        "BO_Avg_Pct": round(bo_avg, 2),
        "BO_PF": round(bo_pf, 2),
        "BO_OOS_Trades": bo_oos_n,
        "BO_OOS_Avg_Pct": round(bo_oos_avg, 2),
        "BO_OOS_PF": round(bo_oos_pf, 2),
    }


def simulate_dual(data: dict, cfg: DualStrategyCfg, hold_mode: str) -> tuple[dict, list[dict]]:
    master: pd.DatetimeIndex = data["master"]
    first_idx: int = data["first_idx"]
    oos_start_idx: int = data["oos_start_idx"]
    close_p: pd.DataFrame = data["close_panel"]
    high_p: pd.DataFrame = data["high_panel"]
    low_p: pd.DataFrame = data["low_panel"]
    ma20_p: pd.DataFrame = data["ma20_panel"]
    signals_by_idx: dict[int, dict] = data["signals_by_idx"]

    if hold_mode == "21d_ATR_OCO":
        hold_days = 21
        use_step_up = False
    elif hold_mode == "Live_1B_StepUp10_45d":
        hold_days = 45
        use_step_up = True
    else:
        raise ValueError(f"Unknown hold_mode: {hold_mode}")

    fee = 0.0005  # 0.05% per side = 0.10% round-trip
    max_slots = 6
    max_new_per_week = 2

    cash = 1.0
    last_known_px: dict[str, float] = {}
    open_positions: list[SimPos] = []
    pending_orders: list[dict] = []
    closed_trades: list[dict] = []
    eq_curve: list[float] = []

    def _equity(dt: pd.Timestamp) -> float:
        mtm = 0.0
        for pos in open_positions:
            px = close_p.at[dt, pos.ticker]
            if pd.notna(px) and float(px) > 0:
                last_known_px[pos.ticker] = float(px)
            mtm += pos.shares * last_known_px.get(pos.ticker, pos.entry_px)
        return cash + mtm

    for d in range(first_idx, len(master)):
        dt = master[d]

        # 1. Check exits on day d BEFORE any end-of-day step-up (zero look-ahead)
        still_open: list[SimPos] = []
        for pos in open_positions:
            if d <= pos.entry_idx:
                still_open.append(pos)
                continue

            lo = low_p.at[dt, pos.ticker]
            hi = high_p.at[dt, pos.ticker]
            cl = close_p.at[dt, pos.ticker]
            if pd.notna(cl) and float(cl) > 0:
                last_known_px[pos.ticker] = float(cl)

            exit_px = None
            exit_reason = None
            if pd.notna(lo) and float(lo) <= pos.stop_px:
                exit_px = pos.stop_px
                exit_reason = "SL"
            elif pd.notna(hi) and float(hi) >= pos.tp_px:
                exit_px = pos.tp_px
                exit_reason = "TP"
            elif d >= pos.entry_idx + hold_days:
                exit_px = float(cl) if (pd.notna(cl) and float(cl) > 0) else last_known_px.get(pos.ticker, pos.entry_px)
                exit_reason = "TIME"

            if exit_px is not None:
                proceeds = pos.shares * exit_px * (1.0 - fee)
                cash += proceeds
                net_ret = (proceeds / pos.cost_basis) - 1.0
                closed_trades.append({
                    "ticker": pos.ticker,
                    "track": pos.track,
                    "entry_idx": pos.entry_idx,
                    "entry_date": pos.entry_date,
                    "exit_date": dt.strftime("%Y-%m-%d"),
                    "exit_reason": exit_reason,
                    "net_ret": net_ret,
                    "phase": "OOS" if pos.entry_idx >= oos_start_idx else "IS",
                })
            else:
                # End-of-day Live 1B StepUp-Only check (strictly takes effect from d+1 onward)
                if use_step_up and pd.notna(cl) and float(cl) > 0:
                    cl_f = float(cl)
                    m20_v = ma20_p.at[dt, pos.ticker]
                    if pd.notna(m20_v) and cl_f >= float(m20_v):
                        if pos.step_stage < 2 and cl_f >= pos.entry_px * 1.22:
                            pos.stop_px = max(pos.stop_px, pos.entry_px * 1.15)
                            pos.tp_px = max(pos.tp_px, pos.entry_px * 1.38)
                            pos.step_stage = 2
                        elif pos.step_stage < 1 and cl_f >= pos.entry_px * 1.10:
                            pos.stop_px = max(pos.stop_px, pos.entry_px * 1.05)
                            pos.tp_px = max(pos.tp_px, pos.entry_px * 1.24)
                            pos.step_stage = 1
                still_open.append(pos)
        open_positions = still_open

        # 2. Execute pending T+1 Close orders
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
                max_afford = cash / (1.0 + fee)
                alloc = min(target_alloc, max_afford)
                if alloc <= 1e-6:
                    continue
                shares = alloc / p_entry
                cost_basis = alloc * (1.0 + fee)
                cash -= cost_basis

                open_positions.append(SimPos(
                    ticker=tk,
                    track=order["track"],
                    entry_idx=d,
                    entry_date=dt.strftime("%Y-%m-%d"),
                    entry_px=p_entry,
                    shares=shares,
                    cost_basis=cost_basis,
                    stop_px=p_entry * (1.0 - order["stop_pct"]),
                    tp_px=p_entry * (1.0 + order["tp_pct"]),
                    step_stage=0,
                ))
            pending_orders = []

        # 3. Evaluate weekly signals at Close of d
        if d in signals_by_idx and (d + 1) < len(master):
            sig = signals_by_idx[d]
            base_mult = sig["s2_vix22_mult"]
            if base_mult > 0.0:
                open_a = sum(1 for p in open_positions if p.track == "PULLBACK")
                open_b = sum(1 for p in open_positions if p.track == "BREAKOUT")
                avail_a = max(0, cfg.slots_a - open_a)
                avail_b = max(0, cfg.slots_b - open_b)

                allow_b = cfg.b_pool is not None and avail_b > 0
                if cfg.b_strong_only and sig["s2_regime"] != "STRONG":
                    allow_b = False

                open_tickers = {p.ticker for p in open_positions}
                chosen: list[dict] = []

                def _make_order(cand: dict, track: str) -> dict:
                    atr_v = cand["atr14_pct"]
                    stop_pct = float(np.clip((2.5 * atr_v) / 100.0, 0.05, 0.12))
                    tp_pct = stop_pct * (15.0 / 7.0)
                    vol_mult = float(np.clip(0.07 / stop_pct, 0.45, 1.25))
                    return {
                        "ticker": cand["ticker"],
                        "track": track,
                        "mult": base_mult * vol_mult,
                        "stop_pct": stop_pct,
                        "tp_pct": tp_pct,
                    }

                # Track B quota: up to 1/week when dual-track, or up to 2/week when pure Track B
                if allow_b:
                    b_quota = min(max_new_per_week if cfg.slots_a == 0 else 1, avail_b)
                    b_taken = 0
                    for cand in sig[cfg.b_pool]:
                        if b_taken >= b_quota:
                            break
                        if cand["ticker"] in open_tickers:
                            continue
                        chosen.append(_make_order(cand, "BREAKOUT"))
                        open_tickers.add(cand["ticker"])
                        b_taken += 1

                # Fill remaining weekly quota from Track A
                rem_quota = max_new_per_week - len(chosen)
                if rem_quota > 0 and avail_a > 0:
                    a_quota = min(rem_quota, avail_a)
                    a_taken = 0
                    for cand in sig["pullback"]:
                        if a_taken >= a_quota:
                            break
                        if cand["ticker"] in open_tickers:
                            continue
                        chosen.append(_make_order(cand, "PULLBACK"))
                        open_tickers.add(cand["ticker"])
                        a_taken += 1

                pending_orders = chosen

        eq_curve.append(_equity(dt))

    # Mark-to-market close remaining open positions at end of sample
    final_dt = master[-1]
    for pos in open_positions:
        cl = close_p.at[final_dt, pos.ticker]
        exit_px = float(cl) if (pd.notna(cl) and float(cl) > 0) else last_known_px.get(pos.ticker, pos.entry_px)
        proceeds = pos.shares * exit_px * (1.0 - fee)
        net_ret = (proceeds / pos.cost_basis) - 1.0
        closed_trades.append({
            "ticker": pos.ticker,
            "track": pos.track,
            "entry_idx": pos.entry_idx,
            "entry_date": pos.entry_date,
            "exit_date": final_dt.strftime("%Y-%m-%d"),
            "exit_reason": "EOD",
            "net_ret": net_ret,
            "phase": "OOS" if pos.entry_idx >= oos_start_idx else "IS",
        })

    oos_offset = oos_start_idx - first_idx
    summary = _calc_metrics(eq_curve, oos_offset, closed_trades, hold_mode, cfg)
    return summary, closed_trades


def print_mode_table(rows: list[dict], hold_mode: str) -> None:
    print(f"\n=== EXIT MODE: {hold_mode} ===")
    hdr = (
        f"{'Strategy':34s} | {'N':>3s} {'WR%':>5s} {'Avg%':>6s} {'PF':>4s} "
        f"| {'2Y%':>7s} {'DD%':>6s} {'R/DD':>4s} "
        f"| {'IS%':>7s} {'IS_PF':>5s} "
        f"| {'OOS_N':>5s} {'OOS%':>7s} {'OOS_PF':>6s} "
        f"| {'BO_N':>4s} {'BO_WR':>5s} {'BO_Avg':>6s} {'BO_PF':>5s} {'BO_OOS_PF':>9s}"
    )
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        print(
            f"{r['Strategy']:34s} | {r['Trades']:3d} {r['WinRate_Pct']:5.1f} {r['Avg_Ret_Pct']:+6.2f} {r['PF']:4.2f} "
            f"| {r['Cum_Ret_Pct']:+7.2f} {r['Max_DD_Pct']:6.2f} {r['Ret_DD']:4.2f} "
            f"| {r['IS_Ret_Pct']:+7.2f} {r['IS_PF']:5.2f} "
            f"| {r['OOS_Trades']:5d} {r['OOS_Ret_Pct']:+7.2f} {r['OOS_PF']:6.2f} "
            f"| {r['BO_Trades']:4d} {r['BO_WR_Pct']:5.1f} {r['BO_Avg_Pct']:+6.2f} {r['BO_PF']:5.2f} {r['BO_OOS_PF']:9.2f}"
        )


def main() -> int:
    print("[DUAL-BT] Building 2Y zero-look-ahead US dual-track dataset...")
    data = build_dual_track_dataset(years=2)

    # Diagnostic: how often does each pool have candidates on active signal weeks?
    act_weeks = [s for s in data["signals_by_idx"].values() if s["s2_vix22_mult"] > 0]
    pb_nonempty = sum(1 for s in act_weeks if s["pullback"])
    kc_nonempty = sum(1 for s in act_weeks if s["keltner"])
    d20_nonempty = sum(1 for s in act_weeks if s["donch20"])
    d55_nonempty = sum(1 for s in act_weeks if s["donch55"])
    print(
        f"[DUAL-BT] Active weeks={len(act_weeks)} | Pullback={pb_nonempty} "
        f"| Keltner={kc_nonempty} | Donch20+Vol={d20_nonempty} | Donch55={d55_nonempty}"
    )

    cfgs = [
        DualStrategyCfg("S0_Live_100_Pullback", "現行100%貼20MA回調(6格)", 6, 0, None),
        DualStrategyCfg("S1_Pure_Keltner_BO", "純Keltner(20,2ATR)突破(6格)", 0, 6, "keltner"),
        DualStrategyCfg("S2_Pure_Donchian20_BO", "純Donchian20放量突破(6格)", 0, 6, "donch20"),
        DualStrategyCfg("S3_Pure_Donchian55_BO", "純Donchian55突破(6格)", 0, 6, "donch55"),
        DualStrategyCfg("S4_Dual_67A_33B_Keltner", "雙線4回調+2Keltner突破", 4, 2, "keltner"),
        DualStrategyCfg("S5_Dual_67A_33B_Donchian20", "雙線4回調+2Donch20突破", 4, 2, "donch20"),
        DualStrategyCfg("S6_Dual_67A_33B_StrongOnly_D20", "雙線4回調+2Donch20(僅綠燈開B)", 4, 2, "donch20", b_strong_only=True),
        DualStrategyCfg("S7_Dual_83A_17B_Donchian55", "雙線5回調+1Donch55突破", 5, 1, "donch55"),
    ]

    all_rows = []
    for mode in ("21d_ATR_OCO", "Live_1B_StepUp10_45d"):
        mode_rows = []
        for cfg in cfgs:
            summary, _ = simulate_dual(data, cfg, mode)
            mode_rows.append(summary)
            all_rows.append(summary)
        print_mode_table(mode_rows, mode)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(all_rows).to_csv(OUT_CSV, index=False, encoding="utf-8-sig")
    print(f"\n[DUAL-BT] Saved results to {OUT_CSV}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
