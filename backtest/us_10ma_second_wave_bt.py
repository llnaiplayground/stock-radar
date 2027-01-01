# -*- coding: utf-8 -*-
"""
backtest/us_10ma_second_wave_bt.py
純研究・零未來函數 ＋ 三段式鎖箱盲測（IS / VAL / LOCKBOX）：
驗證「美股逼空強勢股 10MA 二波上車機制（5% < dist_20MA <= 15% 且 dist_10MA in [-1%, +3%] 且 SMA10 > SMA20）」，
疊加於現行 v3.15 美股實盤基線（S2+VIX22 + 2.5×ATR + 1B + E2 紅燈高位鎖半利 + 21d）之上，
是否真正具備正期望與通過 Lockbox 閘門（絕不直接改動任何實盤規則或 Prompt）。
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
from backtest.lockbox_guard import (  # noqa: E402
    compute_three_way_splits,
    evaluate_lockbox_gate,
    record_lockbox_peek,
)
from backtest.vix_regime_backtest import _load_tz_normalized_csv  # noqa: E402
from radar_signals.trend_rs_vcp import evaluate_trend_rs_vcp  # noqa: E402

CACHE_US_DIR = ROOT / "backtest" / "data_cache" / "US"
OUT_CSV = ROOT / "backtest" / "results" / "us_10ma_second_wave_bt.csv"


@dataclass
class OpenPos:
    ticker: str
    leg: str  # "20MA" or "10MA"
    entry_idx: int
    entry_date: str
    entry_px: float
    shares: float
    cost_basis: float
    stop_px: float
    tp_px: float
    step_stage: int = 0
    trimmed: bool = False
    pending_exit: str | None = None


def _calc_pf(vals: list[float]) -> float:
    wins = sum(v for v in vals if v > 0)
    losses = abs(sum(v for v in vals if v < 0))
    if losses <= 1e-12:
        return 99.0 if wins > 0 else 0.0
    return wins / losses


def build_dataset(years: int = 2) -> dict:
    universe, _ = sb.load_universe("US")
    frames: dict[str, pd.DataFrame] = {}
    for it in universe:
        p = CACHE_US_DIR / f"{it.ticker}.csv"
        if not p.exists():
            continue
        raw = pd.read_csv(p, index_col=0, parse_dates=True)
        if len(raw) < sb.MIN_VALID_BARS:
            continue
        try:
            frames[it.ticker] = sb.clean_ohlcv(raw)
        except Exception:
            continue

    spy = sb.clean_ohlcv(pd.read_csv(CACHE_US_DIR / "SPY.csv", index_col=0, parse_dates=True))
    vix = _load_tz_normalized_csv(CACHE_US_DIR / "VIX.csv")

    master = pd.DatetimeIndex(spy.index).sort_values().unique()
    spy_c = spy["Close"].reindex(master).ffill(limit=2)
    spy_ma20 = spy_c.rolling(20, min_periods=20).mean()
    spy_ma50 = spy_c.rolling(50, min_periods=50).mean()
    spy_chg = spy_c.pct_change() * 100.0
    vix_c = vix["Close"].reindex(master).ffill(limit=3)

    window_start = master[-1] - pd.DateOffset(years=years)
    first_idx = max(int(master.searchsorted(pd.Timestamp(window_start))), 210)
    splits = compute_three_way_splits(master[first_idx:], val_days=126, lockbox_days=126)

    us_red = np.zeros(len(master), dtype=bool)
    for i in range(len(master)):
        sc, s20, s50, chg = spy_c.iloc[i], spy_ma20.iloc[i], spy_ma50.iloc[i], spy_chg.iloc[i]
        if pd.notna(s20) and pd.notna(s50):
            us_red[i] = bool((sc < s20 and sc < s50) or (pd.notna(chg) and chg <= -2.0))

    close_p = pd.DataFrame({t: f["Close"] for t, f in frames.items()}).reindex(master)
    high_p = pd.DataFrame({t: f["High"] for t, f in frames.items()}).reindex(master)
    low_p = pd.DataFrame({t: f["Low"] for t, f in frames.items()}).reindex(master)
    ma20_p = pd.DataFrame({t: f["Close"].rolling(20, min_periods=20).mean() for t, f in frames.items()}).reindex(master)

    # Precompute causal indicator panels
    ind_map: dict[str, pd.DataFrame] = {}
    for tk, f in frames.items():
        c = f["Close"]
        h = f["High"]
        lo = f["Low"]
        prev_c = c.shift(1)
        tr = pd.concat([(h - lo), (h - prev_c).abs(), (lo - prev_c).abs()], axis=1).max(axis=1)
        atr14_pct = (tr.rolling(14, min_periods=14).mean() / c.replace(0.0, np.nan)) * 100.0
        ma10 = c.rolling(10, min_periods=10).mean()
        ma20 = c.rolling(20, min_periods=20).mean()
        std20 = c.rolling(20, min_periods=20).std()
        bw = (4.0 * std20 / ma20.replace(0.0, np.nan)) * 100.0
        ma50 = c.rolling(50, min_periods=50).mean()
        ma150 = c.rolling(150, min_periods=150).mean()
        ma200 = c.rolling(200, min_periods=200).mean()
        ind_map[tk] = pd.DataFrame({
            "c": c,
            "ma10": ma10,
            "ma20": ma20,
            "ma50": ma50,
            "ma150": ma150,
            "ma200": ma200,
            "bw": bw,
            "atr_pct": atr14_pct,
            "dist10": (c - ma10) / ma10.replace(0.0, np.nan) * 100.0,
            "dist20": (c - ma20) / ma20.replace(0.0, np.nan) * 100.0,
        }).reindex(master)

    sig_indices = list(range(first_idx, len(master) - 2, 5))
    signals_by_idx: dict[int, dict] = {}
    sample_rs: list[float] = []

    for idx in sig_indices:
        ts = master[idx]
        sc = float(spy_c.iloc[idx])
        m20 = float(spy_ma20.iloc[idx])
        m50 = float(spy_ma50.iloc[idx])
        chg = float(spy_chg.iloc[idx]) if pd.notna(spy_chg.iloc[idx]) else 0.0
        vx = float(vix_c.iloc[idx]) if pd.notna(vix_c.iloc[idx]) else 18.0

        if (sc < m20 and sc < m50) or chg <= -2.0:
            s2_mult, s2_reg = 0.0, "RED"
        elif sc < m20 or sc < m50 or vx >= 22.0:
            s2_mult, s2_reg = 0.5, "YELLOW"
        else:
            s2_mult, s2_reg = 1.0, "GREEN"

        bt = spy_c.iloc[: idx + 1]
        pool_20: list[dict] = []
        pool_10_all: list[dict] = []
        pool_10_toprs: list[dict] = []

        for tk, idf in ind_map.items():
            row = idf.iloc[idx]
            c_v, d10, d20 = row["c"], row["dist10"], row["dist20"]
            m10_v, m20_v, m50_v, m150_v, m200_v = row["ma10"], row["ma20"], row["ma50"], row["ma150"], row["ma200"]
            bw_v, atr_v = row["bw"], row["atr_pct"]
            if any(pd.isna(x) for x in (c_v, d10, d20, m10_v, m20_v, m50_v, m150_v, m200_v, bw_v, atr_v)):
                continue
            if bw_v < 3.0 or atr_v < 0.8:
                continue
            if not (c_v > m50_v > m150_v and c_v > m200_v):
                continue

            in_20 = -1.5 <= d20 <= 5.0
            in_10 = (5.0 < d20 <= 15.0) and (m10_v > m20_v) and (-1.0 <= d10 <= 3.0)
            if not (in_20 or in_10):
                continue

            hist = frames[tk].loc[:ts]
            if len(hist) < 200:
                continue
            sig = evaluate_trend_rs_vcp(hist, bt, "US")
            if not (sig.get("trend_ok") and sig.get("rs_value") is not None and float(sig["rs_value"]) > 0):
                continue
            rs_v = float(sig["rs_value"])  # percentage points: 25.0 = +25%
            if len(sample_rs) < 5:
                sample_rs.append(rs_v)
            vcp_ok = bool(sig.get("vcp_tight"))
            spy_al = bt.reindex(hist.index).ffill()
            rsl = (hist["Close"] / spy_al.replace(0.0, np.nan)).tail(63)
            rs_max = float(rsl.max()) if not rsl.empty else 0.0
            rs_last = float(rsl.iloc[-1]) if not rsl.empty else 0.0
            rs98 = bool(rs_max > 0 and rs_last >= rs_max * 0.98)
            rs95 = bool(rs_max > 0 and rs_last >= rs_max * 0.95)

            rec = {
                "ticker": tk,
                "rs_value": rs_v,
                "vcp_tight": vcp_ok,
                "rs98": rs98,
                "rs95": rs95,
                "atr14_pct": float(atr_v),
                "dist20_pct": float(d20),
                "dist10_pct": float(d10),
                "rank_score": rs_v + (5.0 if vcp_ok else 0.0) + (15.0 if rs98 else 0.0),
            }
            if in_20:
                pool_20.append(rec)
            if in_10:
                pool_10_all.append(rec)
                if rs_v >= 25.0 and rs95:
                    pool_10_toprs.append(rec)

        pool_20.sort(key=lambda x: x["rank_score"], reverse=True)
        pool_10_all.sort(key=lambda x: x["rank_score"], reverse=True)
        pool_10_toprs.sort(key=lambda x: x["rank_score"], reverse=True)

        signals_by_idx[idx] = {
            "sig_date": ts.strftime("%Y-%m-%d"),
            "s2_regime": s2_reg,
            "s2_vix22_mult": s2_mult,
            "pool_20": pool_20[:20],
            "pool_10_all": pool_10_all[:20],
            "pool_10_toprs": pool_10_toprs[:20],
        }

    print(f"[DATA] {len(frames)} US stocks | {master[first_idx].date()}..{master[-1].date()} | sample rs_value(pct)={sample_rs}", flush=True)
    return {
        "master": master,
        "first_idx": first_idx,
        "splits": splits,
        "us_red": us_red,
        "spy_c": spy_c,
        "close_p": close_p,
        "high_p": high_p,
        "low_p": low_p,
        "ma20_p": ma20_p,
        "signals_by_idx": signals_by_idx,
    }


def _make_order(cand: dict, leg: str, mult: float) -> dict:
    atr_v = float(cand["atr14_pct"])
    stop_pct = float(np.clip((2.5 * atr_v) / 100.0, 0.05, 0.12))
    tp_pct = stop_pct * (15.0 / 7.0)
    vol_mult = float(np.clip(0.07 / stop_pct, 0.45, 1.25))
    return {
        "ticker": cand["ticker"],
        "leg": leg,
        "mult": mult * vol_mult,
        "stop_pct": stop_pct,
        "tp_pct": tp_pct,
    }


def simulate_variant(data: dict, variant: str, desc: str) -> dict:
    master: pd.DatetimeIndex = data["master"]
    first_idx: int = data["first_idx"]
    splits: dict = data["splits"]
    us_red: np.ndarray = data["us_red"]
    close_p: pd.DataFrame = data["close_p"]
    high_p: pd.DataFrame = data["high_p"]
    low_p: pd.DataFrame = data["low_p"]
    ma20_p: pd.DataFrame = data["ma20_p"]
    signals: dict[int, dict] = data["signals_by_idx"]

    val_start: pd.Timestamp = splits["val_start"]
    lb_start: pd.Timestamp = splits["lockbox_start"]
    val_off = max(0, int(master.searchsorted(val_start)) - first_idx)
    lb_off = max(0, int(master.searchsorted(lb_start)) - first_idx)

    fee = 0.0005  # 0.05%/side = 0.10% round-trip
    max_slots = 6
    max_new_per_week = 2
    max_hold = 21

    cash = 1.0
    last_px: dict[str, float] = {}
    open_pos: list[OpenPos] = []
    pending_orders: list[dict] = []
    closed_rows: list[dict] = []
    eq_curve: list[float] = []

    def _equity(dt: pd.Timestamp) -> float:
        mtm = 0.0
        for p in open_pos:
            px = close_p.at[dt, p.ticker]
            if pd.notna(px) and float(px) > 0:
                last_px[p.ticker] = float(px)
            mtm += p.shares * last_px.get(p.ticker, p.entry_px)
        return cash + mtm

    for d in range(first_idx, len(master)):
        dt = master[d]
        is_red = bool(us_red[d])

        still: list[OpenPos] = []
        for p in open_pos:
            if d <= p.entry_idx:
                still.append(p)
                continue
            lo = low_p.at[dt, p.ticker]
            hi = high_p.at[dt, p.ticker]
            cl = close_p.at[dt, p.ticker]
            if pd.notna(cl) and float(cl) > 0:
                last_px[p.ticker] = float(cl)
            cl_f = float(cl) if (pd.notna(cl) and float(cl) > 0) else last_px.get(p.ticker, p.entry_px)

            exit_px = None
            exit_reason = None
            if pd.notna(lo) and float(lo) <= p.stop_px:
                exit_px, exit_reason = p.stop_px, "SL"
            elif pd.notna(hi) and float(hi) >= p.tp_px:
                exit_px, exit_reason = p.tp_px, "TP"
            elif p.pending_exit == "HALF" and not p.trimmed:
                p.pending_exit = None
                s_sh = p.shares * 0.5
                s_cb = p.cost_basis * 0.5
                proc = s_sh * cl_f * (1.0 - fee)
                cash += proc
                p.shares -= s_sh
                p.cost_basis -= s_cb
                p.trimmed = True
                closed_rows.append({
                    "ticker": p.ticker,
                    "leg": p.leg,
                    "entry_date": p.entry_date,
                    "exit_date": dt.strftime("%Y-%m-%d"),
                    "exit_reason": "EARLY_E2_HALF",
                    "net_ret": (proc / s_cb) - 1.0,
                    "pnl": proc - s_cb,
                })
            if exit_px is None and (d - p.entry_idx) >= max_hold:
                exit_px, exit_reason = cl_f, "TIME"

            if exit_px is not None:
                proc = p.shares * exit_px * (1.0 - fee)
                cash += proc
                closed_rows.append({
                    "ticker": p.ticker,
                    "leg": p.leg,
                    "entry_date": p.entry_date,
                    "exit_date": dt.strftime("%Y-%m-%d"),
                    "exit_reason": exit_reason,
                    "net_ret": (proc / p.cost_basis) - 1.0,
                    "pnl": proc - p.cost_basis,
                })
                continue

            # EOD 1B StepUp + E2 Red-Light high-level profit lock (effective d+1)
            m20_v = ma20_p.at[dt, p.ticker]
            if pd.notna(m20_v) and cl_f >= float(m20_v):
                if p.step_stage < 2 and cl_f >= p.entry_px * 1.22:
                    p.stop_px = max(p.stop_px, p.entry_px * 1.15)
                    p.tp_px = max(p.tp_px, p.entry_px * 1.38)
                    p.step_stage = 2
                elif p.step_stage < 1 and cl_f >= p.entry_px * 1.10:
                    p.stop_px = max(p.stop_px, p.entry_px * 1.05)
                    p.tp_px = max(p.tp_px, p.entry_px * 1.24)
                    p.step_stage = 1
            if is_red and (not p.trimmed) and (cl_f / p.entry_px - 1.0) >= 0.05:
                p.stop_px = max(p.stop_px, p.entry_px * 1.01)
                p.pending_exit = "HALF"

            still.append(p)
        open_pos = still

        if pending_orders:
            for od in pending_orders:
                if len(open_pos) >= max_slots:
                    break
                tk = od["ticker"]
                if any(p.ticker == tk for p in open_pos):
                    continue
                p_en = close_p.at[dt, tk]
                if pd.isna(p_en) or float(p_en) <= 0:
                    continue
                p_en = float(p_en)
                last_px[tk] = p_en
                tot_eq = _equity(dt)
                alloc = min((tot_eq / float(max_slots)) * od["mult"], tot_eq * 0.20, cash / (1.0 + fee))
                if alloc <= 1e-6:
                    continue
                cash -= alloc * (1.0 + fee)
                open_pos.append(OpenPos(
                    ticker=tk,
                    leg=od["leg"],
                    entry_idx=d,
                    entry_date=dt.strftime("%Y-%m-%d"),
                    entry_px=p_en,
                    shares=alloc / p_en,
                    cost_basis=alloc * (1.0 + fee),
                    stop_px=p_en * (1.0 - od["stop_pct"]),
                    tp_px=p_en * (1.0 + od["tp_pct"]),
                ))
            pending_orders = []

        if d in signals and (d + 1) < len(master):
            sig = signals[d]
            base_m = float(sig["s2_vix22_mult"])
            reg = sig["s2_regime"]
            avail = min(max_new_per_week, max_slots - len(open_pos))
            if base_m > 0.0 and avail > 0:
                held = {p.ticker for p in open_pos}
                chosen: list[dict] = []

                def _take(pool: list[dict], leg: str, quota: int, mult: float) -> None:
                    taken = 0
                    for cand in pool:
                        if taken >= quota or len(chosen) >= avail:
                            break
                        if cand["ticker"] in held:
                            continue
                        chosen.append(_make_order(cand, leg, mult))
                        held.add(cand["ticker"])
                        taken += 1

                if variant == "M0_Baseline_20MA_Only":
                    _take(sig["pool_20"], "20MA", avail, base_m)
                elif variant == "M1_FillEmpty_10MA_All":
                    _take(sig["pool_20"], "20MA", avail, base_m)
                    if len(chosen) < avail:
                        _take(sig["pool_10_all"], "10MA", avail - len(chosen), base_m)
                elif variant == "M2_FillEmpty_10MA_GreenHalf":
                    _take(sig["pool_20"], "20MA", avail, base_m)
                    if reg == "GREEN" and len(chosen) < avail:
                        _take(sig["pool_10_all"], "10MA", 1, base_m * 0.5)
                elif variant == "M3_Reserve1_10MA_TopRS_GreenFull":
                    if reg == "GREEN":
                        _take(sig["pool_10_toprs"], "10MA", 1, base_m)
                    _take(sig["pool_20"], "20MA", avail - len(chosen), base_m)
                elif variant == "M4_Reserve1_10MA_TopRS_GreenHalf":
                    if reg == "GREEN":
                        _take(sig["pool_10_toprs"], "10MA", 1, base_m * 0.5)
                    _take(sig["pool_20"], "20MA", avail - len(chosen), base_m)
                elif variant in ("M5_Merged_Rank_AllRegime", "M6_Merged_Rank_GreenOnly", "M7_Merged_Rank_GreenOnly_075x"):
                    allow_10 = True if variant == "M5_Merged_Rank_AllRegime" else (reg == "GREEN")
                    merged: list[tuple[dict, str]] = [(c, "20MA") for c in sig["pool_20"]]
                    if allow_10:
                        merged.extend((c, "10MA") for c in sig["pool_10_toprs"])
                    merged.sort(key=lambda pair: pair[0]["rank_score"], reverse=True)
                    for cand, leg in merged:
                        if len(chosen) >= avail:
                            break
                        if cand["ticker"] in held:
                            continue
                        use_mult = (base_m * 0.75) if (variant == "M7_Merged_Rank_GreenOnly_075x" and leg == "10MA") else base_m
                        chosen.append(_make_order(cand, leg, use_mult))
                        held.add(cand["ticker"])
                elif variant == "LEG_10MA_All_Only":
                    _take(sig["pool_10_all"], "10MA", avail, base_m)
                elif variant == "LEG_10MA_TopRS_Only":
                    _take(sig["pool_10_toprs"], "10MA", avail, base_m)
                pending_orders = chosen

        eq_curve.append(_equity(dt))

    final_dt = master[-1]
    for p in open_pos:
        cl = close_p.at[final_dt, p.ticker]
        ex = float(cl) if (pd.notna(cl) and float(cl) > 0) else last_px.get(p.ticker, p.entry_px)
        proc = p.shares * ex * (1.0 - fee)
        closed_rows.append({
            "ticker": p.ticker,
            "leg": p.leg,
            "entry_date": p.entry_date,
            "exit_date": final_dt.strftime("%Y-%m-%d"),
            "exit_reason": "EOD",
            "net_ret": (proc / p.cost_basis) - 1.0,
            "pnl": proc - p.cost_basis,
        })

    eq = np.array(eq_curve, dtype=float)
    peak = np.maximum.accumulate(eq)
    tot_ret = float((eq[-1] / eq[0] - 1.0) * 100.0)
    max_dd = float(((eq / peak - 1.0) * 100.0).min())
    r_dd = tot_ret / abs(max_dd) if max_dd < -1e-6 else 0.0

    lb_eq = eq[lb_off:] if lb_off < len(eq) else eq
    lb_peak = np.maximum.accumulate(lb_eq)
    lb_ret = float((lb_eq[-1] / lb_eq[0] - 1.0) * 100.0) if len(lb_eq) >= 2 else 0.0
    lb_dd = float(((lb_eq / lb_peak - 1.0) * 100.0).min()) if len(lb_eq) else 0.0

    tdf = pd.DataFrame(closed_rows)
    gate = evaluate_lockbox_gate(tdf, val_start=val_start, lockbox_start=lb_start)
    wr = float((tdf["net_ret"] > 0).mean() * 100.0) if not tdf.empty else 0.0
    d_pf = _calc_pf(tdf["pnl"].tolist()) if not tdf.empty else 0.0
    w2_n = int((tdf["leg"] == "10MA").sum()) if not tdf.empty else 0

    return {
        "Variant": variant,
        "Desc": desc,
        "Trades": len(tdf),
        "Wave2_Trades": w2_n,
        "WinRate_Pct": round(wr, 1),
        "Dollar_PF": round(d_pf, 2),
        "TotRet_2Y_Pct": round(tot_ret, 2),
        "MaxDD_2Y_Pct": round(max_dd, 2),
        "Ret_to_DD": round(r_dd, 2),
        "IS_PF": gate["is"]["pf"],
        "VAL_PF": gate["val"]["pf"],
        "LOCKBOX_N": gate["lockbox"]["n"],
        "LOCKBOX_Ret_Pct": round(lb_ret, 2),
        "LOCKBOX_PF": gate["lockbox"]["pf"],
        "LOCKBOX_DD_Pct": round(lb_dd, 2),
        "Lockbox_Verdict": gate["verdict"],
    }


def main() -> int:
    data = build_dataset(years=2)
    splits = data["splits"]
    print(
        f"[SPLITS] IS: {splits['is_start'].date()}..{splits['is_end'].date()} ({splits['is_days']}d) | "
        f"VAL: {splits['val_start'].date()}..{splits['val_end'].date()} ({splits['val_days']}d) | "
        f"LOCKBOX: {splits['lockbox_start'].date()}..{splits['lockbox_end'].date()} ({splits['lockbox_days']}d)",
        flush=True,
    )
    # Quick pool density sanity check
    p10_all_tot = sum(len(s["pool_10_all"]) for s in data["signals_by_idx"].values())
    p10_top_tot = sum(len(s["pool_10_toprs"]) for s in data["signals_by_idx"].values())
    print(f"[POOLS] Total weekly appearances -> Pool_B_10MA_All: {p10_all_tot} | Pool_B_10MA_TopRS(>=25%,rs95): {p10_top_tot}", flush=True)

    variants = [
        ("M0_Baseline_20MA_Only", "現行v3.15基線：100% 貼20MA"),
        ("M5_Merged_Rank_AllRegime", "合併按RS排序(綠+黃燈均允許10MA強龍頭)"),
        ("M6_Merged_Rank_GreenOnly", "合併按RS排序(僅綠燈允許10MA強龍頭 1.0x)"),
        ("M7_Merged_Rank_GreenOnly_075x", "合併按RS排序(僅綠燈允許10MA強龍頭 0.75x)"),
        ("LEG_10MA_TopRS_Only", "獨立檢驗：純10MA強龍頭(RS>=25%)"),
    ]
    rows = [simulate_variant(data, v, d) for v, d in variants]

    # Compute SPY Buy-and-Hold over identical window for context
    master = data["master"]
    first_idx = data["first_idx"]
    lb_start = splits["lockbox_start"]
    spy_win = data["spy_c"].iloc[first_idx:].dropna().to_numpy(dtype=float)
    spy_peak = np.maximum.accumulate(spy_win)
    spy_ret = float((spy_win[-1] / spy_win[0] - 1.0) * 100.0)
    spy_dd = float(((spy_win / spy_peak - 1.0) * 100.0).min())
    spy_rdd = spy_ret / abs(spy_dd) if spy_dd < -1e-6 else 0.0
    spy_lb = data["spy_c"].loc[lb_start:].dropna().to_numpy(dtype=float)
    spy_lb_peak = np.maximum.accumulate(spy_lb)
    spy_lb_ret = float((spy_lb[-1] / spy_lb[0] - 1.0) * 100.0)
    spy_lb_dd = float(((spy_lb / spy_lb_peak - 1.0) * 100.0).min())

    df = pd.DataFrame(rows)
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT_CSV, index=False, encoding="utf-8-sig")
    verdicts = ", ".join(f"{r['Variant']}={r['Lockbox_Verdict']}" for r in rows)
    peek = record_lockbox_peek(
        "us_10ma_second_wave",
        "2Y unified-pool merged ranking M5/M6/M7 vs M0 + SPY benchmark",
        verdicts,
    )
    print(f"[LOCKBOX] Audit peek recorded: {peek}", flush=True)
    print("\n=== US 10MA UNIFIED-POOL MERGED RANKING — 2Y + 3-WAY LOCKBOX RESULTS ===")
    print(df.to_string(index=False))
    print(
        f"\n[BENCHMARK] SPY Buy & Hold ({master[first_idx].date()}..{master[-1].date()}): "
        f"2Y={spy_ret:+.2f}% | MaxDD={spy_dd:.2f}% | R/DD={spy_rdd:.2f} | "
        f"LOCKBOX({lb_start.date()}..{master[-1].date()})={spy_lb_ret:+.2f}% (DD={spy_lb_dd:.2f}%)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
