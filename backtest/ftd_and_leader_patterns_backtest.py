# -*- coding: utf-8 -*-
"""
backtest/ftd_and_leader_patterns_backtest.py
專項零未來函數 ＋ 強制「樣本內 (前18月) vs 樣本外盲測 (近6月)」回測：
驗證源自 X 趨勢大師討論（O'Neil / Minervini / Qullamaggie / Brian Shannon）之兩大假設，並與現行 live 基準 (RiskParity_ATRStop_2.5x) 對比：
1. 角度 A（大市弱勢 FTD 提前半注）：當 SPY < 50MA 期間，若出現零未來函數 IBD 跟進日（Day >= 4 放量急彈 >= 1.25% 或 1.00%，未跌穿 Day 1 反彈低位），提前解鎖半注/四分一注開倉 vs 死守停買。
2. 角度 B（領頭羊強勢形態加分／濾網）：
   - RS 線創 63 日新高附近 (rs_line_98: RS >= 98% of 63d high)
   - RS 線先創高但股價未破頂 (rs_lead_unbroken: RS >= 98% 且 Close <= 97% of 63d high)
   - Qullamaggie 推力浪後縮量收窄基地 (qulla_base_30 / qulla_base_20)
嚴禁任何居中擺動未來函數（純用當日及之前收市數據）。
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
from backtest.vix_regime_backtest import _load_tz_normalized_csv, _stats  # noqa: E402
from backtest.vol_sizing_and_hedge_backtest import _attach_atr14_pct, _curve_metrics  # noqa: E402
from radar_signals.trend_rs_vcp import evaluate_trend_rs_vcp  # noqa: E402

CACHE_US_DIR = ROOT / "backtest" / "data_cache" / "US"
OUT_STRAT_CSV = ROOT / "backtest" / "results" / "us_ftd_leader_strategies_20261216.csv"
OUT_BUCKET_CSV = ROOT / "backtest" / "results" / "us_ftd_leader_buckets_20261216.csv"


@dataclass
class OpenPosition:
    ticker: str
    entry_idx: int
    entry_date: str
    entry_px: float
    shares: float
    cost_basis: float
    stop_px: float
    tp_px: float
    is_ftd_entry: bool
    rs_line_98: bool
    rs_lead_unbroken: bool
    qulla_base_20: bool
    qulla_base_30: bool


@dataclass(frozen=True)
class StrategyConfig:
    key: str
    label: str
    ftd_thr: float | None = None      # None | 1.25 | 1.00
    ftd_mult: float = 0.0             # e.g. 0.5 or 0.25 when FTD active < 50MA
    ftd_require_rs98: bool = False
    rank_boost_key: str | None = None  # "rs_line_98" | "rs_lead_unbroken" | "qulla_base_30" | "qulla_base_20"
    hard_filter_key: str | None = None


def compute_spy_ftd_series(
    spy_c: pd.Series,
    spy_low: pd.Series,
    spy_vol: pd.Series,
    spy_sma50: pd.Series,
    thr_pct: float,
    first_idx: int,
) -> tuple[pd.Series, list[dict]]:
    """
    嚴格零未來函數 SPY Follow-Through Day 狀態機：
    只用 0..d 當日已知 OHLCV，絕不使用左右 5 日未來視窗。
    """
    active_flags = pd.Series(False, index=spy_c.index, dtype=bool)
    events: list[dict] = []

    rally_day = 0
    rally_low = np.nan
    ftd_active = False
    ftd_idx = -1
    cur_event_pos = -1

    for d in range(1, len(spy_c)):
        sc = float(spy_c.iloc[d]) if pd.notna(spy_c.iloc[d]) else np.nan
        prev_sc = float(spy_c.iloc[d - 1]) if pd.notna(spy_c.iloc[d - 1]) else np.nan
        s50 = float(spy_sma50.iloc[d]) if pd.notna(spy_sma50.iloc[d]) else np.nan
        lo_d = float(spy_low.iloc[d]) if pd.notna(spy_low.iloc[d]) else np.nan
        lo_prev = float(spy_low.iloc[d - 1]) if pd.notna(spy_low.iloc[d - 1]) else lo_d
        v_d = float(spy_vol.iloc[d]) if pd.notna(spy_vol.iloc[d]) else 0.0
        v_prev = float(spy_vol.iloc[d - 1]) if pd.notna(spy_vol.iloc[d - 1]) else 0.0

        if not (np.isfinite(sc) and np.isfinite(prev_sc) and np.isfinite(s50)):
            continue

        if sc >= s50:
            if ftd_active and cur_event_pos >= 0:
                events[cur_event_pos]["outcome"] = "RECOVER_50MA"
                events[cur_event_pos]["end_date"] = spy_c.index[d].strftime("%Y-%m-%d")
            rally_day = 0
            rally_low = np.nan
            ftd_active = False
            ftd_idx = -1
            cur_event_pos = -1
        else:
            if rally_day == 0:
                lo_win = float(spy_low.iloc[max(0, d - 10) : d + 1].min())
                pair_low = min(lo_d, lo_prev)
                if sc > prev_sc and np.isfinite(lo_win) and pair_low <= lo_win * 1.005:
                    rally_day = 1
                    rally_low = pair_low
                    ftd_active = False
            else:
                if np.isfinite(lo_d) and np.isfinite(rally_low) and lo_d < rally_low:
                    if ftd_active and cur_event_pos >= 0:
                        days_held = d - ftd_idx
                        events[cur_event_pos]["outcome"] = (
                            "FAILED_WITHIN_10D" if days_held <= 10 else "UNDERCUT_AFTER_10D"
                        )
                        events[cur_event_pos]["end_date"] = spy_c.index[d].strftime("%Y-%m-%d")
                    rally_day = 0
                    rally_low = np.nan
                    ftd_active = False
                    ftd_idx = -1
                    cur_event_pos = -1
                else:
                    rally_day += 1
                    chg1d = (sc / prev_sc - 1.0) * 100.0
                    if rally_day >= 4 and chg1d >= thr_pct and v_d > v_prev and not ftd_active:
                        ftd_active = True
                        ftd_idx = d
                        if d >= first_idx:
                            events.append({
                                "ftd_date": spy_c.index[d].strftime("%Y-%m-%d"),
                                "rally_day": rally_day,
                                "spy_chg_pct": round(chg1d, 2),
                                "thr_pct": thr_pct,
                                "outcome": "OPEN_OR_ONGOING",
                                "end_date": "",
                            })
                            cur_event_pos = len(events) - 1
                        else:
                            cur_event_pos = -1

        active_flags.iloc[d] = ftd_active

    return active_flags, events


def _has_qullamaggie_tight_base(hist: pd.DataFrame, min_thrust_pct: float = 30.0) -> bool:
    """條件 5（嚴格零未來函數）：過去有 <=21 日推力浪 + 10~40 日基地收窄、低點抬高、量縮。"""
    if len(hist) < 55:
        return False
    c_s = hist["Close"]
    sma20_val = float(c_s.rolling(20, min_periods=20).mean().iloc[-1])
    c_now = float(c_s.iloc[-1])
    if not (np.isfinite(sma20_val) and sma20_val > 0 and c_now >= 0.97 * sma20_val):
        return False

    for base_len in range(10, 41):
        if len(hist) < base_len + 12:
            break
        base = hist.iloc[-base_len:]
        half = base_len // 2
        low_first = float(base["Low"].iloc[:half].min())
        low_second = float(base["Low"].iloc[half:].min())
        if not (low_second > low_first):
            continue

        rng_init = float(base["High"].iloc[:10].max() - base["Low"].iloc[:10].min())
        rng_last = float(base["High"].iloc[-10:].max() - base["Low"].iloc[-10:].min())
        if rng_init <= 0 or rng_last > 0.70 * rng_init:
            continue

        thrust_start = max(0, len(hist) - base_len - 21)
        thrust_end = len(hist) - base_len
        thrust = hist.iloc[thrust_start:thrust_end]
        if len(thrust) < 8:
            continue

        cum_min_low = thrust["Low"].cummin().replace(0.0, np.nan)
        thrust_gains = ((thrust["High"] / cum_min_low) - 1.0) * 100.0
        max_gain = float(thrust_gains.max()) if not thrust_gains.empty else 0.0
        if not (np.isfinite(max_gain) and max_gain >= min_thrust_pct):
            continue

        thrust_peak_high = float(thrust["High"].max())
        if float(base["Low"].min()) < thrust_peak_high * 0.65:
            continue

        vol_thrust = float(thrust["Volume"].mean())
        vol_recent = float(base["Volume"].iloc[-10:].mean())
        if vol_thrust > 0 and vol_recent > 0.75 * vol_thrust:
            continue

        return True
    return False


def prepare_market_data(years: int = 2, step_days: int = 5, hold_days: int = 21) -> dict:
    universe, _ = sb.load_universe("US")
    added = {it.ticker: it.date_added for it in universe}

    ind_frames: dict[str, pd.DataFrame] = {}
    for it in universe:
        p = CACHE_US_DIR / f"{it.ticker}.csv"
        if not p.exists():
            continue
        raw = pd.read_csv(p, index_col=0, parse_dates=True)
        if len(raw) < sb.MIN_VALID_BARS:
            continue
        try:
            ind_frames[it.ticker] = _attach_atr14_pct(raw)
        except Exception:
            continue

    spy = sb.clean_ohlcv(pd.read_csv(CACHE_US_DIR / "SPY.csv", index_col=0, parse_dates=True))
    vix_df = _load_tz_normalized_csv(CACHE_US_DIR / "VIX.csv")

    master = pd.DatetimeIndex(spy.index).sort_values().unique()
    spy_c = spy["Close"].reindex(master).ffill(limit=2)
    spy_low = spy["Low"].reindex(master).ffill(limit=2)
    spy_vol = spy["Volume"].reindex(master).ffill(limit=2)
    spy_sma20 = spy_c.rolling(20, min_periods=20).mean()
    spy_sma50 = spy_c.rolling(50, min_periods=50).mean()
    spy_chg1d = spy_c.pct_change() * 100.0
    vix_c = vix_df["Close"].reindex(master).ffill(limit=2)

    close_panel = pd.DataFrame({t: ind_frames[t]["Close"] for t in ind_frames}).reindex(master)
    high_panel = pd.DataFrame({t: ind_frames[t]["High"] for t in ind_frames}).reindex(master)
    low_panel = pd.DataFrame({t: ind_frames[t]["Low"] for t in ind_frames}).reindex(master)

    window_start = master[-1] - pd.DateOffset(years=years)
    first_idx = min(max(int(master.searchsorted(pd.Timestamp(window_start))), 60), len(master) - hold_days - 2)
    oos_split_ts = master[-1] - pd.DateOffset(months=6)
    oos_start_idx = min(max(int(master.searchsorted(pd.Timestamp(oos_split_ts))), first_idx + 10), len(master) - 2)

    ftd125_series, ftd125_events = compute_spy_ftd_series(spy_c, spy_low, spy_vol, spy_sma50, 1.25, first_idx)
    ftd100_series, ftd100_events = compute_spy_ftd_series(spy_c, spy_low, spy_vol, spy_sma50, 1.00, first_idx)

    sig_indices = list(range(first_idx, len(master) - hold_days - 1, step_days))
    print(
        f"[FTD-BT] Precomputing weekly signals ({len(sig_indices)} dates, "
        f"IS={master[first_idx].strftime('%Y-%m-%d')}~{master[oos_start_idx - 1].strftime('%Y-%m-%d')}, "
        f"OOS={master[oos_start_idx].strftime('%Y-%m-%d')}~{master[-1].strftime('%Y-%m-%d')}) "
        f"across {len(ind_frames)} US stocks...",
        flush=True,
    )

    signals_by_idx: dict[int, dict] = {}
    for idx in sig_indices:
        ts = pd.Timestamp(master[idx])
        sc = float(spy_c.iloc[idx])
        s20 = float(spy_sma20.iloc[idx])
        s50 = float(spy_sma50.iloc[idx])
        schg = float(spy_chg1d.iloc[idx])
        vix_val = float(vix_c.iloc[idx])

        if sc >= s20:
            s2_regime = "1_Bull"
            s2_vix22_mult = 0.5 if (np.isfinite(vix_val) and vix_val >= 22.0) else 1.0
        elif sc >= s50 and schg > -2.0:
            s2_regime = "2_MildWeak"
            s2_vix22_mult = 0.5
        else:
            s2_regime = "3_DeepWeak"
            s2_vix22_mult = 0.0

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
            atr_pct = float(last_row.get("ATR14_PCT", np.nan))
            if not (np.isfinite(b_mid) and b_mid > 0 and np.isfinite(atr_pct) and atr_pct > 0):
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

            # 嚴格 <= ts 計算 RS 線創新高與 Qullamaggie 基地形態
            spy_aligned = bt.reindex(hist.index).ffill()
            rs_line = (hist["Close"] / spy_aligned.replace(0.0, np.nan)).tail(63)
            rs_max63 = float(rs_line.max()) if not rs_line.empty else np.nan
            rs_now = float(rs_line.iloc[-1]) if not rs_line.empty else np.nan
            rs_line_98 = bool(np.isfinite(rs_max63) and rs_max63 > 0 and rs_now >= rs_max63 * 0.98)

            c_max63 = float(hist["Close"].tail(63).max())
            rs_lead_unbroken = bool(rs_line_98 and c_val <= c_max63 * 0.97)

            qulla_20 = _has_qullamaggie_tight_base(hist, min_thrust_pct=20.0)
            qulla_30 = _has_qullamaggie_tight_base(hist, min_thrust_pct=30.0) if qulla_20 else False

            near_cands.append({
                "ticker": tk,
                "rs_value": rs_v,
                "vcp_tight": vcp_ok,
                "gate_score": float(gate_score),
                "rank_score": rank_score,
                "atr14_pct": atr_pct,
                "rs_line_98": rs_line_98,
                "rs_lead_unbroken": rs_lead_unbroken,
                "qulla_base_20": qulla_20,
                "qulla_base_30": qulla_30,
            })

        near_cands.sort(key=lambda x: (x["rank_score"], x["gate_score"]), reverse=True)
        signals_by_idx[idx] = {
            "sig_date": ts.strftime("%Y-%m-%d"),
            "s2_regime": s2_regime,
            "vix": vix_val,
            "s2_vix22_mult": s2_vix22_mult,
            "ftd_125_active": bool(ftd125_series.iloc[idx]),
            "ftd_100_active": bool(ftd100_series.iloc[idx]),
            "candidates": near_cands[:40],
        }

    return {
        "master": master,
        "first_idx": first_idx,
        "oos_start_idx": oos_start_idx,
        "hold_days": hold_days,
        "close_panel": close_panel,
        "high_panel": high_panel,
        "low_panel": low_panel,
        "signals_by_idx": signals_by_idx,
        "ftd125_events": ftd125_events,
        "ftd100_events": ftd100_events,
    }


def simulate_strategy(data: dict, cfg: StrategyConfig) -> tuple[dict, list[dict]]:
    master: pd.DatetimeIndex = data["master"]
    first_idx: int = data["first_idx"]
    oos_start_idx: int = data["oos_start_idx"]
    hold_days: int = data["hold_days"]
    close_panel: pd.DataFrame = data["close_panel"]
    high_panel: pd.DataFrame = data["high_panel"]
    low_panel: pd.DataFrame = data["low_panel"]
    signals_by_idx: dict[int, dict] = data["signals_by_idx"]

    fee = 0.0005
    max_slots = 6
    max_new_per_week = 2

    cash = 1.0
    last_known_px: dict[str, float] = {}
    open_positions: list[OpenPosition] = []
    pending_orders: list[dict] = []
    closed_trades: list[dict] = []
    eq_curve: list[float] = []

    def _portfolio_equity(day_i: int) -> float:
        mtm = 0.0
        dt = master[day_i]
        for pos in open_positions:
            px = close_panel.at[dt, pos.ticker]
            if pd.notna(px) and float(px) > 0:
                last_known_px[pos.ticker] = float(px)
            use_px = last_known_px.get(pos.ticker, pos.entry_px)
            mtm += pos.shares * use_px
        return cash + mtm

    for d in range(first_idx, len(master)):
        dt = master[d]

        # 1. Check exits on d
        still_open: list[OpenPosition] = []
        for pos in open_positions:
            if d <= pos.entry_idx:
                still_open.append(pos)
                continue

            lo = low_panel.at[dt, pos.ticker]
            hi = high_panel.at[dt, pos.ticker]
            cl = close_panel.at[dt, pos.ticker]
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
                fallback_cl = float(cl) if (pd.notna(cl) and float(cl) > 0) else last_known_px.get(pos.ticker, pos.entry_px)
                exit_px = fallback_cl
                exit_reason = "TIME"

            if exit_px is not None:
                proceeds = pos.shares * exit_px * (1.0 - fee)
                cash += proceeds
                net_ret = (proceeds / pos.cost_basis) - 1.0
                closed_trades.append({
                    "ticker": pos.ticker,
                    "entry_idx": pos.entry_idx,
                    "entry_date": pos.entry_date,
                    "exit_date": dt.strftime("%Y-%m-%d"),
                    "exit_reason": exit_reason,
                    "net_ret": net_ret,
                    "is_ftd_entry": pos.is_ftd_entry,
                    "rs_line_98": pos.rs_line_98,
                    "rs_lead_unbroken": pos.rs_lead_unbroken,
                    "qulla_base_20": pos.qulla_base_20,
                    "qulla_base_30": pos.qulla_base_30,
                    "phase": "OOS" if pos.entry_idx >= oos_start_idx else "IS",
                })
            else:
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
                p_entry = close_panel.at[dt, tk]
                if pd.isna(p_entry) or float(p_entry) <= 0:
                    continue
                p_entry = float(p_entry)
                last_known_px[tk] = p_entry

                tot_eq = _portfolio_equity(d)
                target_alloc = min((tot_eq / float(max_slots)) * order["mult"], tot_eq * 0.20)
                max_afford = cash / (1.0 + fee)
                alloc = min(target_alloc, max_afford)
                if alloc <= 1e-6:
                    continue
                shares = alloc / p_entry
                cost_basis = alloc * (1.0 + fee)
                cash -= cost_basis

                open_positions.append(OpenPosition(
                    ticker=tk,
                    entry_idx=d,
                    entry_date=dt.strftime("%Y-%m-%d"),
                    entry_px=p_entry,
                    shares=shares,
                    cost_basis=cost_basis,
                    stop_px=p_entry * (1.0 - order["stop_pct"]),
                    tp_px=p_entry * (1.0 + order["tp_pct"]),
                    is_ftd_entry=order["is_ftd_entry"],
                    rs_line_98=order["rs_line_98"],
                    rs_lead_unbroken=order["rs_lead_unbroken"],
                    qulla_base_20=order["qulla_base_20"],
                    qulla_base_30=order["qulla_base_30"],
                ))
            pending_orders = []

        # 3. Evaluate weekly signal at Close of d
        if d in signals_by_idx and (d + 1) < len(master):
            sig = signals_by_idx[d]
            base_mult = sig["s2_vix22_mult"]
            is_ftd_entry = False

            if base_mult == 0.0 and cfg.ftd_thr is not None:
                ftd_ok = sig["ftd_125_active"] if cfg.ftd_thr >= 1.2 else sig["ftd_100_active"]
                if ftd_ok:
                    base_mult = cfg.ftd_mult
                    is_ftd_entry = True

            avail_slots = max_slots - len(open_positions)
            if base_mult > 0.0 and avail_slots > 0:
                cands = list(sig["candidates"])
                if cfg.hard_filter_key:
                    cands = [c for c in cands if c.get(cfg.hard_filter_key)]
                if is_ftd_entry and cfg.ftd_require_rs98:
                    cands = [c for c in cands if c.get("rs_line_98")]

                if cfg.rank_boost_key:
                    cands.sort(
                        key=lambda c: (c["rank_score"] + (15.0 if c.get(cfg.rank_boost_key) else 0.0), c["gate_score"]),
                        reverse=True,
                    )

                open_tickers = {p.ticker for p in open_positions}
                to_take = min(max_new_per_week, avail_slots)
                chosen: list[dict] = []
                for cand in cands:
                    tk = cand["ticker"]
                    if tk in open_tickers:
                        continue
                    atr_v = cand["atr14_pct"]
                    stop_pct = float(np.clip((2.5 * atr_v) / 100.0, 0.05, 0.12))
                    tp_pct = stop_pct * (15.0 / 7.0)
                    vol_mult = float(np.clip(0.07 / stop_pct, 0.45, 1.25))
                    eff_mult = base_mult * vol_mult
                    chosen.append({
                        "ticker": tk,
                        "mult": eff_mult,
                        "stop_pct": stop_pct,
                        "tp_pct": tp_pct,
                        "is_ftd_entry": is_ftd_entry,
                        "rs_line_98": cand["rs_line_98"],
                        "rs_lead_unbroken": cand["rs_lead_unbroken"],
                        "qulla_base_20": cand["qulla_base_20"],
                        "qulla_base_30": cand["qulla_base_30"],
                    })
                    open_tickers.add(tk)
                    if len(chosen) >= to_take:
                        break
                pending_orders = chosen

        eq_curve.append(_portfolio_equity(d))

    final_dt = master[-1]
    for pos in open_positions:
        cl = close_panel.at[final_dt, pos.ticker]
        exit_px = float(cl) if (pd.notna(cl) and float(cl) > 0) else last_known_px.get(pos.ticker, pos.entry_px)
        proceeds = pos.shares * exit_px * (1.0 - fee)
        net_ret = (proceeds / pos.cost_basis) - 1.0
        closed_trades.append({
            "ticker": pos.ticker,
            "entry_idx": pos.entry_idx,
            "entry_date": pos.entry_date,
            "exit_date": final_dt.strftime("%Y-%m-%d"),
            "exit_reason": "EOD",
            "net_ret": net_ret,
            "is_ftd_entry": pos.is_ftd_entry,
            "rs_line_98": pos.rs_line_98,
            "rs_lead_unbroken": pos.rs_lead_unbroken,
            "qulla_base_20": pos.qulla_base_20,
            "qulla_base_30": pos.qulla_base_30,
            "phase": "OOS" if pos.entry_idx >= oos_start_idx else "IS",
        })

    eq_arr = np.array(eq_curve, dtype=float)
    oos_rel = oos_start_idx - first_idx
    cum_ret, max_dd, ret_dd = _curve_metrics(eq_arr)
    is_ret, is_dd, is_ratio = _curve_metrics(eq_arr[:oos_rel])
    oos_ret, oos_dd, oos_ratio = _curve_metrics(eq_arr[oos_rel:])

    n_trades, wr_pct, pf, avg_ret = _stats([t["net_ret"] for t in closed_trades])
    ftd_trades = [t["net_ret"] for t in closed_trades if t["is_ftd_entry"]]
    ftd_n, ftd_wr, ftd_pf, ftd_avg = _stats(ftd_trades)

    row = {
        "Strategy": cfg.key,
        "Label": cfg.label,
        "Trades": n_trades,
        "WinRate_Pct": wr_pct,
        "PF": pf,
        "Avg_Ret_Pct": avg_ret,
        "Cum_Return_Pct": cum_ret,
        "Max_DD_Pct": max_dd,
        "Ret_to_DD": ret_dd,
        "IS_Ret_Pct": is_ret,
        "IS_DD_Pct": is_dd,
        "OOS_Ret_Pct": oos_ret,
        "OOS_DD_Pct": oos_dd,
        "FTD_Trades": ftd_n,
        "FTD_WR_Pct": ftd_wr,
        "FTD_PF": ftd_pf,
    }
    return row, closed_trades


def evaluate_pattern_buckets(data: dict) -> pd.DataFrame:
    """在整個 2 年所有 Stage2+RS63+貼20日線候選交易（用統一 ATR2.5x OCO）中拆解 RS線與基地條件的真實邊際貢獻。"""
    master: pd.DatetimeIndex = data["master"]
    hold_days: int = data["hold_days"]
    close_panel: pd.DataFrame = data["close_panel"]
    high_panel: pd.DataFrame = data["high_panel"]
    low_panel: pd.DataFrame = data["low_panel"]
    signals_by_idx: dict[int, dict] = data["signals_by_idx"]
    fee = 0.0005

    all_events: list[dict] = []
    for idx, sig in signals_by_idx.items():
        if sig["s2_vix22_mult"] <= 0.0:
            continue
        entry_i = idx + 1
        end_i = min(entry_i + hold_days, len(master) - 1)
        for cand in sig["candidates"][:10]:
            tk = cand["ticker"]
            p_entry = close_panel.at[master[entry_i], tk]
            if pd.isna(p_entry) or float(p_entry) <= 0:
                continue
            p_entry = float(p_entry)
            stop_pct = float(np.clip((2.5 * cand["atr14_pct"]) / 100.0, 0.05, 0.12))
            tp_pct = stop_pct * (15.0 / 7.0)
            stop_px = p_entry * (1.0 - stop_pct)
            tp_px = p_entry * (1.0 + tp_pct)
            ret = None
            for d_i in range(entry_i + 1, end_i + 1):
                lo = low_panel.at[master[d_i], tk]
                hi = high_panel.at[master[d_i], tk]
                if pd.notna(lo) and float(lo) <= stop_px:
                    ret = -stop_pct - fee
                    break
                if pd.notna(hi) and float(hi) >= tp_px:
                    ret = tp_pct - fee
                    break
            if ret is None:
                p_end = close_panel.at[master[end_i], tk]
                if pd.isna(p_end) or float(p_end) <= 0:
                    continue
                ret = float(p_end) / p_entry - 1.0 - fee
            all_events.append({
                "ret": ret,
                "rs_line_98": cand["rs_line_98"],
                "rs_lead_unbroken": cand["rs_lead_unbroken"],
                "qulla_base_20": cand["qulla_base_20"],
                "qulla_base_30": cand["qulla_base_30"],
            })

    df = pd.DataFrame(all_events)
    if df.empty:
        return pd.DataFrame()

    specs = (
        ("ALL_Near20MA_Top10 (SPY>=50MA)", df),
        ("RS_Line >= 98% (RS近63日頂)", df[df["rs_line_98"]]),
        ("RS_Line < 98% (RS未近頂)", df[~df["rs_line_98"]]),
        ("RS_Lead_Unbroken (RS創高但價未破)", df[df["rs_lead_unbroken"]]),
        ("Qulla_Base >= 20% Thrust (推力+縮量收窄)", df[df["qulla_base_20"]]),
        ("Non_Qulla_Base (無推力緊縮基地)", df[~df["qulla_base_20"]]),
        ("Qulla_Base >= 30% Thrust (強推力+緊縮)", df[df["qulla_base_30"]]),
    )
    rows = []
    for name, sub in specs:
        n, wr, pf, avg = _stats(sub["ret"].tolist() if not sub.empty else [])
        rows.append({"Pattern_Bucket": name, "Signals": n, "WinRate_Pct": wr, "PF": pf, "Avg_Ret_Pct": avg})
    return pd.DataFrame(rows)


def run_experiment() -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    data = prepare_market_data(years=2, step_days=5, hold_days=21)

    strategies = (
        StrategyConfig("Baseline_Live_ATR2.5x", "現行 live：S2+VIX22+ATR2.5x配倉（破50MA停買）"),
        StrategyConfig("FTD_1.25_Half", "角度A：破50MA見FTD(>=1.25%)提前半注 0.5x", ftd_thr=1.25, ftd_mult=0.5),
        StrategyConfig("FTD_1.00_Half", "角度A：破50MA見FTD(>=1.00%)提前半注 0.5x", ftd_thr=1.00, ftd_mult=0.5),
        StrategyConfig("FTD_1.25_Quarter", "角度A：破50MA見FTD(>=1.25%)試探 0.25x", ftd_thr=1.25, ftd_mult=0.25),
        StrategyConfig("FTD_1.25_StrictRSLead", "角度A：FTD提前0.5x + 限RS近頂(>=98%)股", ftd_thr=1.25, ftd_mult=0.5, ftd_require_rs98=True),
        StrategyConfig("Boost_RSLine98", "角度B：RS線近63日頂(>=98%)排名加權+15", rank_boost_key="rs_line_98"),
        StrategyConfig("Filter_RSLine98_Only", "角度B：硬過濾只買 RS線>=98% 龍頭", hard_filter_key="rs_line_98"),
        StrategyConfig("Boost_RSLeadUnbroken", "角度B：RS創高+股價未破頂(<=97%)加權+15", rank_boost_key="rs_lead_unbroken"),
        StrategyConfig("Boost_QullaBase30", "角度B：Qullamaggie 30%推力縮量基地加權+15", rank_boost_key="qulla_base_30"),
        StrategyConfig("Boost_QullaBase20", "角度B：Qullamaggie 20%推力縮量基地加權+15", rank_boost_key="qulla_base_20"),
        StrategyConfig("Filter_QullaBase20_Only", "角度B：硬過濾只買 20%推力緊縮基地", hard_filter_key="qulla_base_20"),
        StrategyConfig("Combo_FTD1.25_BoostRS98", "組合：FTD提前0.5x + RS線近頂加權", ftd_thr=1.25, ftd_mult=0.5, rank_boost_key="rs_line_98"),
    )

    strat_rows = []
    for cfg in strategies:
        row, _ = simulate_strategy(data, cfg)
        strat_rows.append(row)

    strat_df = pd.DataFrame(strat_rows)
    bucket_df = evaluate_pattern_buckets(data)

    OUT_STRAT_CSV.parent.mkdir(parents=True, exist_ok=True)
    strat_df.to_csv(OUT_STRAT_CSV, index=False, encoding="utf-8-sig")
    bucket_df.to_csv(OUT_BUCKET_CSV, index=False, encoding="utf-8-sig")
    return strat_df, bucket_df, data


def main() -> int:
    strat_df, bucket_df, data = run_experiment()

    print("\n=== [1] SPY < 50MA 期間跟進日 (FTD) 零未來函數實戰觸發紀錄 ===")
    for lbl, evs in (("FTD >= 1.25%", data["ftd125_events"]), ("FTD >= 1.00%", data["ftd100_events"])):
        failed = sum(1 for e in evs if e["outcome"] == "FAILED_WITHIN_10D")
        print(f"  {lbl}: 共 {len(evs)} 次觸發（10日內跌穿失敗 {failed} 次）")
        for e in evs:
            print(f"    - {e['ftd_date']} (Day {e['rally_day']}, SPY {e['spy_chg_pct']:+.2f}%) -> {e['outcome']} {e['end_date']}")

    print("\n=== [2] 角度 B 形態分桶診斷 (無倉位約束・ATR2.5x OCO) ===")
    print(bucket_df.to_string(index=False))

    print("\n=== [3] 12 套策略 2年全期 ＋ 前18月IS ＋ 近6月OOS 對比現行基準 ===")
    cols = [
        "Strategy", "Trades", "WinRate_Pct", "PF",
        "Cum_Return_Pct", "Max_DD_Pct", "Ret_to_DD",
        "IS_Ret_Pct", "IS_DD_Pct", "OOS_Ret_Pct", "OOS_DD_Pct",
        "FTD_Trades", "FTD_WR_Pct",
    ]
    print(strat_df[cols].to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
