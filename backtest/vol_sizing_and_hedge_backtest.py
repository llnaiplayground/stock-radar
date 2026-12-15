# -*- coding: utf-8 -*-
"""
backtest/vol_sizing_and_hedge_backtest.py
專項零未來函數 ＋ 強制「樣本內 (前18個月) vs 樣本外盲測 (近6個月)」回測：
驗證兩大源自 Blave Threads 討論之實戰假設（均疊加於現行 live S2 + VIX22 規則之上）：
1. 個股「波動大就縮部位」：按個股 14 日 ATR% 反比例調整單倉注碼（或與 ATR 止蝕聯動），驗證能否壓低回撤。
2. 跌市避險比較：當 SPY < 50MA（或連續 2 日跌穿 50MA）停買個股期間，比較：
   - 純留現金 (0%)
   - 閒置現金泊 SGOV 短債 (~4.5% 年化)
   - 輕倉買入 1x 反向標普 ETF (SH，扣 0.89%/年費率＋0.05%單邊交易費，配 -7% 止蝕)
嚴格零未來函數（T 收市出訊號，T+1 收市進／出）。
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
from radar_signals.trend_rs_vcp import evaluate_trend_rs_vcp  # noqa: E402

CACHE_US_DIR = ROOT / "backtest" / "data_cache" / "US"
OUT_STRAT_CSV = ROOT / "backtest" / "results" / "us_vol_sizing_hedge_strategies_20261215.csv"
OUT_BUCKET_CSV = ROOT / "backtest" / "results" / "us_vol_sizing_atr_buckets_20261215.csv"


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
    atr14_pct: float
    vol_mult_used: float


@dataclass
class ShHedgePosition:
    entry_idx: int
    entry_date: str
    shares: float
    cost_basis: float
    px: float = 1.0


@dataclass(frozen=True)
class StrategyConfig:
    key: str
    label: str
    vol_mode: str | None = None  # None | "target" | "cap_half" | "risk_parity_stop"
    vol_target_atr: float = 2.5
    vol_min_mult: float = 0.35
    vol_max_mult: float = 1.0
    vol_cap_atr: float = 3.5
    hedge_mode: str | None = None  # None | "sgov" | "sh_deepweak" | "sh_2day50"
    hedge_alloc: float = 0.15


def _attach_atr14_pct(frame: pd.DataFrame) -> pd.DataFrame:
    out = sb.attach_indicators(frame)
    prev_c = out["Close"].shift(1)
    tr = pd.concat(
        [
            out["High"] - out["Low"],
            (out["High"] - prev_c).abs(),
            (out["Low"] - prev_c).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr14 = tr.rolling(14, min_periods=14).mean()
    out["ATR14_PCT"] = (atr14 / out["Close"].replace(0.0, np.nan)) * 100.0
    return out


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
    spy_sma20 = spy_c.rolling(20, min_periods=20).mean()
    spy_sma50 = spy_c.rolling(50, min_periods=50).mean()
    spy_chg1d = spy_c.pct_change() * 100.0
    vix_c = vix_df["Close"].reindex(master).ffill(limit=2)

    below_50_streak = pd.Series(0, index=master, dtype=int)
    streak = 0
    for i in range(len(master)):
        sc = spy_c.iloc[i]
        s50 = spy_sma50.iloc[i]
        if pd.notna(sc) and pd.notna(s50) and float(sc) < float(s50):
            streak += 1
        else:
            streak = 0
        below_50_streak.iloc[i] = streak

    close_panel = pd.DataFrame({t: ind_frames[t]["Close"] for t in ind_frames}).reindex(master)
    high_panel = pd.DataFrame({t: ind_frames[t]["High"] for t in ind_frames}).reindex(master)
    low_panel = pd.DataFrame({t: ind_frames[t]["Low"] for t in ind_frames}).reindex(master)

    window_start = master[-1] - pd.DateOffset(years=years)
    first_idx = min(max(int(master.searchsorted(pd.Timestamp(window_start))), 60), len(master) - hold_days - 2)
    oos_split_ts = master[-1] - pd.DateOffset(months=6)
    oos_start_idx = min(max(int(master.searchsorted(pd.Timestamp(oos_split_ts))), first_idx + 10), len(master) - 2)

    sig_indices = list(range(first_idx, len(master) - hold_days - 1, step_days))
    print(
        f"[VOL-HEDGE-BT] Precomputing weekly signals ({len(sig_indices)} dates, "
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
            near_cands.append({
                "ticker": tk,
                "rs_value": rs_v,
                "vcp_tight": vcp_ok,
                "gate_score": float(gate_score),
                "rank_score": rank_score,
                "atr14_pct": atr_pct,
            })

        near_cands.sort(key=lambda x: (x["rank_score"], x["gate_score"]), reverse=True)
        signals_by_idx[idx] = {
            "sig_date": ts.strftime("%Y-%m-%d"),
            "s2_regime": s2_regime,
            "vix": vix_val,
            "s2_vix22_mult": s2_vix22_mult,
            "candidates": near_cands[:15],
        }

    return {
        "master": master,
        "first_idx": first_idx,
        "oos_start_idx": oos_start_idx,
        "hold_days": hold_days,
        "spy_c": spy_c,
        "spy_sma20": spy_sma20,
        "spy_sma50": spy_sma50,
        "spy_chg1d": spy_chg1d,
        "below_50_streak": below_50_streak,
        "close_panel": close_panel,
        "high_panel": high_panel,
        "low_panel": low_panel,
        "signals_by_idx": signals_by_idx,
    }


def _curve_metrics(seg: np.ndarray) -> tuple[float, float, float]:
    if len(seg) < 2 or seg[0] <= 0:
        return 0.0, 0.0, 0.0
    norm = seg / seg[0]
    peaks = np.maximum.accumulate(norm)
    dds = (norm / peaks) - 1.0
    cum_ret = float((norm[-1] - 1.0) * 100.0)
    max_dd = float(dds.min() * 100.0)
    ret_dd = round(cum_ret / abs(max_dd), 2) if max_dd < -1e-6 else (99.0 if cum_ret > 0 else 0.0)
    return round(cum_ret, 2), round(max_dd, 2), ret_dd


def simulate_vol_hedge_strategy(data: dict, cfg: StrategyConfig) -> tuple[dict, list[dict], list[dict]]:
    master: pd.DatetimeIndex = data["master"]
    first_idx: int = data["first_idx"]
    oos_start_idx: int = data["oos_start_idx"]
    hold_days: int = data["hold_days"]
    spy_c: pd.Series = data["spy_c"]
    spy_sma20: pd.Series = data["spy_sma20"]
    spy_sma50: pd.Series = data["spy_sma50"]
    spy_chg1d: pd.Series = data["spy_chg1d"]
    below_50_streak: pd.Series = data["below_50_streak"]
    close_panel: pd.DataFrame = data["close_panel"]
    high_panel: pd.DataFrame = data["high_panel"]
    low_panel: pd.DataFrame = data["low_panel"]
    signals_by_idx: dict[int, dict] = data["signals_by_idx"]

    fee = 0.0005
    sgov_daily = (1.0 + 0.045) ** (1.0 / 252.0) - 1.0
    sh_daily_drag = 0.0089 / 252.0
    max_slots = 6
    max_new_per_week = 2

    cash = 1.0
    last_known_px: dict[str, float] = {}
    open_positions: list[OpenPosition] = []
    pending_orders: list[dict] = []
    closed_trades: list[dict] = []

    sh_pos: ShHedgePosition | None = None
    pending_sh_enter = False
    pending_sh_exit = False
    hedge_wait_reset = False
    hedge_trades: list[dict] = []
    hedge_net_contrib_dollars = 0.0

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
        sh_val = (sh_pos.shares * sh_pos.px) if sh_pos is not None else 0.0
        return cash + mtm + sh_val

    for d in range(first_idx, len(master)):
        dt = master[d]

        # 0. Idle cash SGOV daily accrual on days after start
        if cfg.hedge_mode == "sgov" and d > first_idx and cash > 0:
            cash *= (1.0 + sgov_daily)

        # 0b. Update synthetic SH price and handle scheduled/SL SH exits
        if sh_pos is not None and d > sh_pos.entry_idx:
            prev_spy = float(spy_c.iloc[d - 1])
            cur_spy = float(spy_c.iloc[d])
            spy_ret = (cur_spy / prev_spy - 1.0) if prev_spy > 0 else 0.0
            sh_pos.px = max(0.01, sh_pos.px * (1.0 - spy_ret - sh_daily_drag))

            sh_exit_reason = None
            if pending_sh_exit:
                sh_exit_reason = "SPY>=50MA"
                pending_sh_exit = False
            elif sh_pos.px <= 0.93:
                sh_exit_reason = "SH_SL"
                hedge_wait_reset = True

            if sh_exit_reason is not None:
                proceeds = sh_pos.shares * sh_pos.px * (1.0 - fee)
                cash += proceeds
                net_ret = (proceeds / sh_pos.cost_basis) - 1.0
                hedge_net_contrib_dollars += (proceeds - sh_pos.cost_basis)
                hedge_trades.append({
                    "entry_date": sh_pos.entry_date,
                    "exit_date": dt.strftime("%Y-%m-%d"),
                    "reason": sh_exit_reason,
                    "net_ret": net_ret,
                })
                sh_pos = None

        # 1. Check stock exits on d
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
                    "atr14_pct": pos.atr14_pct,
                    "vol_mult_used": pos.vol_mult_used,
                    "phase": "OOS" if pos.entry_idx >= oos_start_idx else "IS",
                })
            else:
                still_open.append(pos)
        open_positions = still_open

        # 2. Execute pending T+1 Close stock orders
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
                target_alloc = (tot_eq / float(max_slots)) * order["mult"]
                if cfg.vol_mode is not None:
                    target_alloc = min(target_alloc, tot_eq * 0.20)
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
                    atr14_pct=order["atr14_pct"],
                    vol_mult_used=order["vol_mult"],
                ))
            pending_orders = []

        # 2b. Execute pending T+1 SH entry
        if pending_sh_enter:
            pending_sh_enter = False
            if sh_pos is None:
                tot_eq = _portfolio_equity(d)
                target_alloc = tot_eq * cfg.hedge_alloc
                max_afford = cash / (1.0 + fee)
                alloc = min(target_alloc, max_afford)
                if alloc > 1e-6:
                    cost_basis = alloc * (1.0 + fee)
                    cash -= cost_basis
                    sh_pos = ShHedgePosition(
                        entry_idx=d,
                        entry_date=dt.strftime("%Y-%m-%d"),
                        shares=alloc,
                        cost_basis=cost_basis,
                        px=1.0,
                    )

        # 3. Evaluate weekly stock signals at Close of d (zero lookahead -> T+1 Close)
        if d in signals_by_idx and (d + 1) < len(master):
            sig = signals_by_idx[d]
            base_mult = sig["s2_vix22_mult"]
            avail_slots = max_slots - len(open_positions)
            if base_mult > 0.0 and avail_slots > 0:
                open_tickers = {p.ticker for p in open_positions}
                to_take = min(max_new_per_week, avail_slots)
                chosen: list[dict] = []
                for cand in sig["candidates"]:
                    tk = cand["ticker"]
                    if tk in open_tickers:
                        continue
                    atr_v = cand["atr14_pct"]
                    stop_pct = 0.07
                    tp_pct = 0.15
                    vol_mult = 1.0
                    eff_mult = base_mult

                    if cfg.vol_mode == "target":
                        vol_mult = float(np.clip(cfg.vol_target_atr / atr_v, cfg.vol_min_mult, cfg.vol_max_mult))
                        eff_mult = base_mult * vol_mult
                    elif cfg.vol_mode == "cap_half":
                        if atr_v >= cfg.vol_cap_atr:
                            vol_mult = min(base_mult, 0.5) / base_mult if base_mult > 0 else 1.0
                            eff_mult = min(base_mult, 0.5)
                    elif cfg.vol_mode == "risk_parity_stop":
                        stop_pct = float(np.clip((2.5 * atr_v) / 100.0, 0.05, 0.12))
                        tp_pct = stop_pct * (15.0 / 7.0)
                        vol_mult = float(np.clip(0.07 / stop_pct, 0.45, 1.25))
                        eff_mult = base_mult * vol_mult

                    chosen.append({
                        "ticker": tk,
                        "mult": eff_mult,
                        "stop_pct": stop_pct,
                        "tp_pct": tp_pct,
                        "atr14_pct": atr_v,
                        "vol_mult": vol_mult,
                    })
                    open_tickers.add(tk)
                    if len(chosen) >= to_take:
                        break
                pending_orders = chosen

        # 3b. Evaluate SH hedge state at Close of d (zero lookahead -> T+1 Close)
        if cfg.hedge_mode in ("sh_deepweak", "sh_2day50") and (d + 1) < len(master):
            sc = float(spy_c.iloc[d])
            s20 = float(spy_sma20.iloc[d])
            s50 = float(spy_sma50.iloc[d])
            schg = float(spy_chg1d.iloc[d])
            b50 = int(below_50_streak.iloc[d])
            is_deep_weak = (sc < s50) or (sc < s20 and schg <= -2.0)

            if sc >= s50:
                hedge_wait_reset = False

            if sh_pos is not None and not pending_sh_exit:
                if sc >= s50:
                    pending_sh_exit = True
            elif sh_pos is None and not pending_sh_enter and not hedge_wait_reset:
                trig = is_deep_weak if cfg.hedge_mode == "sh_deepweak" else (b50 >= 2)
                if trig:
                    pending_sh_enter = True

        # 4. Daily MTM equity
        eq_curve.append(_portfolio_equity(d))

    # Close out open positions at final bar for trade log completeness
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
            "atr14_pct": pos.atr14_pct,
            "vol_mult_used": pos.vol_mult_used,
            "phase": "OOS" if pos.entry_idx >= oos_start_idx else "IS",
        })
    if sh_pos is not None:
        proceeds = sh_pos.shares * sh_pos.px * (1.0 - fee)
        net_ret = (proceeds / sh_pos.cost_basis) - 1.0
        hedge_net_contrib_dollars += (proceeds - sh_pos.cost_basis)
        hedge_trades.append({
            "entry_date": sh_pos.entry_date,
            "exit_date": final_dt.strftime("%Y-%m-%d"),
            "reason": "EOD",
            "net_ret": net_ret,
        })

    eq_arr = np.array(eq_curve, dtype=float)
    oos_rel = oos_start_idx - first_idx
    cum_ret, max_dd, ret_dd = _curve_metrics(eq_arr)
    is_ret, is_dd, is_ratio = _curve_metrics(eq_arr[:oos_rel])
    oos_ret, oos_dd, oos_ratio = _curve_metrics(eq_arr[oos_rel:])

    n_trades, wr_pct, pf, avg_ret = _stats([t["net_ret"] for t in closed_trades])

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
        "IS_Ratio": is_ratio,
        "OOS_Ret_Pct": oos_ret,
        "OOS_DD_Pct": oos_dd,
        "OOS_Ratio": oos_ratio,
        "Hedge_Trades": len(hedge_trades),
        "Hedge_Net_Pct": round(hedge_net_contrib_dollars * 100.0, 2),
    }
    return row, closed_trades, hedge_trades


def build_atr_bucket_diagnostics(baseline_trades: list[dict], oos_trades_by_key: dict | None = None) -> pd.DataFrame:
    df = pd.DataFrame(baseline_trades)
    if df.empty:
        return pd.DataFrame()

    specs = (
        ("ALL_Baseline_2Y", df),
        ("ATR14 < 2.0% (低波穩健)", df[df["atr14_pct"] < 2.0]),
        ("ATR14 2.0% ~ 3.0% (中波主力)", df[(df["atr14_pct"] >= 2.0) & (df["atr14_pct"] < 3.0)]),
        ("ATR14 3.0% ~ 4.0% (高波警戒)", df[(df["atr14_pct"] >= 3.0) & (df["atr14_pct"] < 4.0)]),
        ("ATR14 >= 4.0% (高波狂震)", df[df["atr14_pct"] >= 4.0]),
        ("Phase: IS (前18個月樣本內)", df[df["phase"] == "IS"]),
        ("Phase: OOS (近6個月樣本外)", df[df["phase"] == "OOS"]),
    )
    rows = []
    for name, sub in specs:
        n, wr, pf, avg = _stats(sub["net_ret"].tolist() if not sub.empty else [])
        sl_rate = round(float((sub["exit_reason"] == "SL").mean() * 100.0), 2) if not sub.empty else 0.0
        rows.append({
            "Segment": name,
            "Trades": n,
            "WinRate_Pct": wr,
            "PF": pf,
            "Avg_Ret_Pct": avg,
            "SL_Hit_Rate_Pct": sl_rate,
        })
    return pd.DataFrame(rows)


def run_experiment() -> tuple[pd.DataFrame, pd.DataFrame, dict[str, list[dict]]]:
    data = prepare_market_data(years=2, step_days=5, hold_days=21)

    strategies = (
        StrategyConfig("Baseline_S2_VIX22", "現行 S2 + VIX>=22半注（等權・現金0%）"),
        StrategyConfig("VolTarget_ATR2.5", "個股波動縮倉 clip(2.5%/ATR, 0.35~1.0x)", vol_mode="target", vol_target_atr=2.5, vol_min_mult=0.35, vol_max_mult=1.0),
        StrategyConfig("VolTarget_ATR2.0", "個股波動嚴縮 clip(2.0%/ATR, 0.35~1.0x)", vol_mode="target", vol_target_atr=2.0, vol_min_mult=0.35, vol_max_mult=1.0),
        StrategyConfig("VolCap_ATR3.5_Half", "高波半注閥值：ATR>=3.5% 上限壓至 0.5x", vol_mode="cap_half", vol_cap_atr=3.5),
        StrategyConfig("VolCap_ATR4.0_Half", "高波半注閥值：ATR>=4.0% 上限壓至 0.5x", vol_mode="cap_half", vol_cap_atr=4.0),
        StrategyConfig("VolTarget_ATR2.5_Up1.25", "波動平價雙向 clip(2.5%/ATR, 0.35~1.25x)", vol_mode="target", vol_target_atr=2.5, vol_min_mult=0.35, vol_max_mult=1.25),
        StrategyConfig("RiskParity_ATRStop_2.5x", "動態 2.5xATR 止蝕(5%~12%)+反比注碼", vol_mode="risk_parity_stop"),
        StrategyConfig("Hedge_SH_15pct_DeepWeak", "跌市對沖：DeepWeak 買15% 1x反向SPY(SH, SL-7%)", hedge_mode="sh_deepweak", hedge_alloc=0.15),
        StrategyConfig("Hedge_SH_30pct_DeepWeak", "跌市對沖：DeepWeak 買30% 1x反向SPY(SH, SL-7%)", hedge_mode="sh_deepweak", hedge_alloc=0.30),
        StrategyConfig("Hedge_SH_15pct_2Day50MA", "跌市對沖：連兩日<50MA買15% SH(SL-7%)", hedge_mode="sh_2day50", hedge_alloc=0.15),
        StrategyConfig("Cash_SGOV_4.5pct", "跌市純留現金泊 SGOV (年化 ~4.5%)", hedge_mode="sgov"),
        StrategyConfig("Combo_VolATR2.5_SGOV", "組合：波動縮倉 ATR2.5 + 閒錢泊 SGOV", vol_mode="target", vol_target_atr=2.5, hedge_mode="sgov"),
        StrategyConfig("Combo_VolATR2.5_SH15", "組合：波動縮倉 ATR2.5 + 連2日<50MA 15% SH", vol_mode="target", vol_target_atr=2.5, hedge_mode="sh_2day50", hedge_alloc=0.15),
    )

    strat_rows: list[dict] = []
    baseline_trades: list[dict] = []
    hedge_logs: dict[str, list[dict]] = {}

    for cfg in strategies:
        row, trades, h_trades = simulate_vol_hedge_strategy(data, cfg)
        strat_rows.append(row)
        if cfg.key == "Baseline_S2_VIX22":
            baseline_trades = trades
        if h_trades:
            hedge_logs[cfg.key] = h_trades

    strat_df = pd.DataFrame(strat_rows)
    bucket_df = build_atr_bucket_diagnostics(baseline_trades)

    OUT_STRAT_CSV.parent.mkdir(parents=True, exist_ok=True)
    strat_df.to_csv(OUT_STRAT_CSV, index=False, encoding="utf-8-sig")
    bucket_df.to_csv(OUT_BUCKET_CSV, index=False, encoding="utf-8-sig")
    return strat_df, bucket_df, hedge_logs


def main() -> int:
    strat_df, bucket_df, hedge_logs = run_experiment()
    print("\n=== [1] 個股 ATR14% 波動分桶 ＆ 樣本內(IS) vs 樣本外(OOS) 基準診斷 ===")
    print(bucket_df.to_string(index=False))

    print("\n=== [2] 13 套策略 2年全期 ＋ 前18月IS ＋ 近6月OOS 實證對比 ===")
    cols = [
        "Strategy", "Trades", "WinRate_Pct", "PF",
        "Cum_Return_Pct", "Max_DD_Pct", "Ret_to_DD",
        "IS_Ret_Pct", "IS_DD_Pct", "OOS_Ret_Pct", "OOS_DD_Pct",
        "Hedge_Trades", "Hedge_Net_Pct",
    ]
    print(strat_df[cols].to_string(index=False))

    if hedge_logs:
        print("\n=== [3] 反向標普 ETF (SH) 獨立對沖單成績拆解 ===")
        for skey, h_list in hedge_logs.items():
            n, wr, pf, avg = _stats([h["net_ret"] for h in h_list])
            worst = min(h["net_ret"] for h in h_list) * 100.0
            print(f"  - {skey}: 共 {n} 次對沖 | 勝率 {wr}% | PF {pf} | 單次平均 {avg:+.2f}% | 最差單筆 {worst:+.2f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
