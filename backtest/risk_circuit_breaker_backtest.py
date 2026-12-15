# -*- coding: utf-8 -*-
"""
backtest/risk_circuit_breaker_backtest.py
專項零未來函數組合回測：在現行 live S2 + VIX22 策略之上，評估：
1. 連續止蝕／連續虧損冷靜斷路器 (Consecutive-Loss / Stop-Loss Circuit Breaker)
2. 同方向／同 GICS 板塊持倉數量上限 (Same-Sector Exposure Cap)
沿用 backtest/data_cache/US/ 本地快取（502+ 隻美股）、SPY.csv、VIX.csv、Stage2+RS63+VCP 貼近 20 日線篩選，
以及事件驅動逐日組合模擬（T+1 收市進場、-7%/+15% OCO 或 21 日到期平倉、單邊 0.05% 交易成本），嚴禁任何未來函數。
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
UNIVERSE_CSV = ROOT / "backtest" / "universes" / "us_sp500_snapshot.csv"
OUT_STRAT_CSV = ROOT / "backtest" / "results" / "us_circuit_breaker_strategies_20261215.csv"
OUT_BUCKET_CSV = ROOT / "backtest" / "results" / "us_circuit_breaker_buckets_20261215.csv"


@dataclass
class OpenPosition:
    ticker: str
    sector: str
    entry_idx: int
    entry_date: str
    entry_px: float
    shares: float
    cost_basis: float
    stop_px: float
    tp_px: float
    consec_losses_at_entry: int
    consec_sl_at_entry: int
    same_sector_at_entry: int


@dataclass(frozen=True)
class StrategyConfig:
    key: str
    label: str
    max_per_sector: int | None = None
    cb_metric: str | None = None  # "loss" or "sl"
    cb_threshold: int = 0
    cb_action_mult: float = 1.0  # 0.5 for half, 0.0 for pause
    cb_cooldown_days: int = 10
    reset_cooldown_on_win: bool = False


def load_sector_map(path: Path = UNIVERSE_CSV) -> dict[str, str]:
    df = pd.read_csv(path)
    out: dict[str, str] = {}
    for _, row in df.iterrows():
        tk = str(row.get("yahoo_ticker", "")).strip()
        sec = str(row.get("gics_sector", "")).strip() or "Unknown"
        if tk:
            out[tk] = sec
    return out


def prepare_market_data(years: int = 2, step_days: int = 5, hold_days: int = 21) -> dict:
    universe, _ = sb.load_universe("US")
    sector_map = load_sector_map()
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
            ind_frames[it.ticker] = sb.attach_indicators(raw)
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

    close_panel = pd.DataFrame({t: ind_frames[t]["Close"] for t in ind_frames}).reindex(master)
    high_panel = pd.DataFrame({t: ind_frames[t]["High"] for t in ind_frames}).reindex(master)
    low_panel = pd.DataFrame({t: ind_frames[t]["Low"] for t in ind_frames}).reindex(master)

    window_start = master[-1] - pd.DateOffset(years=years)
    first_idx = min(max(int(master.searchsorted(pd.Timestamp(window_start))), 60), len(master) - hold_days - 2)
    sig_indices = list(range(first_idx, len(master) - hold_days - 1, step_days))

    print(
        f"[CB-BT] Precomputing weekly signals ({len(sig_indices)} dates) across {len(ind_frames)} US stocks...",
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

        # Exact S2 + VIX22 live regime multiplier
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
                "sector": sector_map.get(tk, "Unknown"),
                "rs_value": rs_v,
                "vcp_tight": vcp_ok,
                "gate_score": float(gate_score),
                "rank_score": rank_score,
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
        "hold_days": hold_days,
        "close_panel": close_panel,
        "high_panel": high_panel,
        "low_panel": low_panel,
        "signals_by_idx": signals_by_idx,
    }


def simulate_strategy(data: dict, cfg: StrategyConfig) -> tuple[dict, list[dict]]:
    master: pd.DatetimeIndex = data["master"]
    first_idx: int = data["first_idx"]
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

    consec_losses = 0
    consec_sl = 0
    cooldown_until_idx = -1
    trigger_count = 0
    skipped_or_halved = 0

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

        # 1. Check exits on d for any open position entered before d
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
                    "sector": pos.sector,
                    "entry_date": pos.entry_date,
                    "exit_date": dt.strftime("%Y-%m-%d"),
                    "exit_reason": exit_reason,
                    "net_ret": net_ret,
                    "consec_losses_at_entry": pos.consec_losses_at_entry,
                    "consec_sl_at_entry": pos.consec_sl_at_entry,
                    "same_sector_at_entry": pos.same_sector_at_entry,
                })

                # Update loss / SL streaks strictly upon trade close
                if net_ret > 0:
                    consec_losses = 0
                else:
                    consec_losses += 1

                if exit_reason == "SL":
                    consec_sl += 1
                elif net_ret > 0:
                    consec_sl = 0

                if cfg.reset_cooldown_on_win and net_ret > 0 and d <= cooldown_until_idx:
                    cooldown_until_idx = -1

                # Trigger circuit breaker cooldown when streak threshold reached
                if cfg.cb_metric == "loss" and cfg.cb_threshold > 0 and consec_losses >= cfg.cb_threshold:
                    cooldown_until_idx = max(cooldown_until_idx, d + cfg.cb_cooldown_days)
                    trigger_count += 1
                    consec_losses = 0
                elif cfg.cb_metric == "sl" and cfg.cb_threshold > 0 and consec_sl >= cfg.cb_threshold:
                    cooldown_until_idx = max(cooldown_until_idx, d + cfg.cb_cooldown_days)
                    trigger_count += 1
                    consec_sl = 0
            else:
                still_open.append(pos)
        open_positions = still_open

        # 2. Execute pending T+1 Close orders scheduled for day d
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
                max_afford = cash / (1.0 + fee)
                alloc = min(target_alloc, max_afford)
                if alloc <= 1e-6:
                    continue
                shares = alloc / p_entry
                cost_basis = alloc * (1.0 + fee)
                cash -= cost_basis

                open_positions.append(OpenPosition(
                    ticker=tk,
                    sector=order["sector"],
                    entry_idx=d,
                    entry_date=dt.strftime("%Y-%m-%d"),
                    entry_px=p_entry,
                    shares=shares,
                    cost_basis=cost_basis,
                    stop_px=p_entry * 0.93,
                    tp_px=p_entry * 1.15,
                    consec_losses_at_entry=order["consec_losses_snap"],
                    consec_sl_at_entry=order["consec_sl_snap"],
                    same_sector_at_entry=order["same_sector_snap"],
                ))
            pending_orders = []

        # 3. Evaluate weekly signal at Close of d (zero lookahead -> enters T+1 Close)
        if d in signals_by_idx and (d + 1) < len(master):
            sig = signals_by_idx[d]
            base_mult = sig["s2_vix22_mult"]
            in_cooldown = (cfg.cb_metric is not None) and (d <= cooldown_until_idx)

            eff_mult = base_mult
            if base_mult > 0.0 and in_cooldown:
                eff_mult = min(base_mult, cfg.cb_action_mult) if cfg.cb_action_mult > 0 else 0.0
                if eff_mult < base_mult:
                    skipped_or_halved += 1

            avail_slots = max_slots - len(open_positions)
            if eff_mult > 0.0 and avail_slots > 0:
                open_tickers = {p.ticker for p in open_positions}
                sector_counts: dict[str, int] = {}
                for p in open_positions:
                    sector_counts[p.sector] = sector_counts.get(p.sector, 0) + 1

                to_take = min(max_new_per_week, avail_slots)
                chosen: list[dict] = []
                for cand in sig["candidates"]:
                    tk = cand["ticker"]
                    sec = cand["sector"]
                    if tk in open_tickers:
                        continue
                    cur_sec_cnt = sector_counts.get(sec, 0)
                    if cfg.max_per_sector is not None and cur_sec_cnt >= cfg.max_per_sector:
                        skipped_or_halved += 1
                        continue
                    chosen.append({
                        "ticker": tk,
                        "sector": sec,
                        "mult": eff_mult,
                        "consec_losses_snap": consec_losses,
                        "consec_sl_snap": consec_sl,
                        "same_sector_snap": cur_sec_cnt,
                    })
                    open_tickers.add(tk)
                    sector_counts[sec] = cur_sec_cnt + 1
                    if len(chosen) >= to_take:
                        break
                pending_orders = chosen

        # 4. Daily mark-to-market equity
        eq_curve.append(_portfolio_equity(d))

    # Close out any remaining open positions at final bar for trade log completeness
    final_dt = master[-1]
    for pos in open_positions:
        cl = close_panel.at[final_dt, pos.ticker]
        exit_px = float(cl) if (pd.notna(cl) and float(cl) > 0) else last_known_px.get(pos.ticker, pos.entry_px)
        proceeds = pos.shares * exit_px * (1.0 - fee)
        net_ret = (proceeds / pos.cost_basis) - 1.0
        closed_trades.append({
            "ticker": pos.ticker,
            "sector": pos.sector,
            "entry_date": pos.entry_date,
            "exit_date": final_dt.strftime("%Y-%m-%d"),
            "exit_reason": "EOD",
            "net_ret": net_ret,
            "consec_losses_at_entry": pos.consec_losses_at_entry,
            "consec_sl_at_entry": pos.consec_sl_at_entry,
            "same_sector_at_entry": pos.same_sector_at_entry,
        })

    eq_arr = np.array(eq_curve, dtype=float)
    peaks = np.maximum.accumulate(eq_arr)
    dds = (eq_arr / peaks) - 1.0
    max_dd_pct = float(dds.min() * 100.0) if len(dds) else 0.0
    cum_ret_pct = float((eq_arr[-1] - 1.0) * 100.0) if len(eq_arr) else 0.0
    ret_dd_ratio = round(cum_ret_pct / abs(max_dd_pct), 2) if max_dd_pct < -1e-6 else 99.0

    n_trades, wr_pct, pf, avg_ret_pct = _stats([t["net_ret"] for t in closed_trades])

    row = {
        "Strategy": cfg.key,
        "Label": cfg.label,
        "Trades": n_trades,
        "Trade_WinRate_Pct": wr_pct,
        "Trade_PF": pf,
        "Avg_Trade_Ret_Pct": avg_ret_pct,
        "Cum_Return_Pct": round(cum_ret_pct, 2),
        "Max_Drawdown_Pct": round(max_dd_pct, 2),
        "Return_to_DD_Ratio": ret_dd_ratio,
        "Trigger_Count": trigger_count,
        "Skipped_or_Halved": skipped_or_halved,
    }
    return row, closed_trades


def build_bucket_diagnostics(baseline_trades: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(baseline_trades)
    if df.empty:
        return pd.DataFrame()

    specs = (
        ("ALL_Baseline_Trades", df),
        ("ConsecLosses_At_Entry == 0", df[df["consec_losses_at_entry"] == 0]),
        ("ConsecLosses_At_Entry == 1", df[df["consec_losses_at_entry"] == 1]),
        ("ConsecLosses_At_Entry == 2", df[df["consec_losses_at_entry"] == 2]),
        ("ConsecLosses_At_Entry >= 3", df[df["consec_losses_at_entry"] >= 3]),
        ("ConsecSL_At_Entry == 0", df[df["consec_sl_at_entry"] == 0]),
        ("ConsecSL_At_Entry == 1", df[df["consec_sl_at_entry"] == 1]),
        ("ConsecSL_At_Entry >= 2", df[df["consec_sl_at_entry"] >= 2]),
        ("SameSector_Open_At_Entry == 0", df[df["same_sector_at_entry"] == 0]),
        ("SameSector_Open_At_Entry == 1", df[df["same_sector_at_entry"] == 1]),
        ("SameSector_Open_At_Entry >= 2", df[df["same_sector_at_entry"] >= 2]),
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


def run_experiment() -> tuple[pd.DataFrame, pd.DataFrame]:
    data = prepare_market_data(years=2, step_days=5, hold_days=21)

    strategies = (
        StrategyConfig("Baseline_S2_VIX22", "現行 S2 + VIX>=22半注（無斷路器・無板塊上限・最多6倉）"),
        StrategyConfig("SectorCap_Max2", "現行 + 同 GICS 板塊最多 2 隻", max_per_sector=2),
        StrategyConfig("SectorCap_Max1", "現行 + 同 GICS 板塊最多 1 隻", max_per_sector=1),
        StrategyConfig("CB_2Loss_Half10d", "現行 + 連輸2筆轉半注<=0.5x(10日)", cb_metric="loss", cb_threshold=2, cb_action_mult=0.5, cb_cooldown_days=10),
        StrategyConfig("CB_3Loss_Half10d", "現行 + 連輸3筆轉半注<=0.5x(10日)", cb_metric="loss", cb_threshold=3, cb_action_mult=0.5, cb_cooldown_days=10),
        StrategyConfig("CB_2Loss_Pause10d", "現行 + 連輸2筆暫停新開倉(10日)", cb_metric="loss", cb_threshold=2, cb_action_mult=0.0, cb_cooldown_days=10),
        StrategyConfig("CB_3Loss_Pause10d", "現行 + 連輸3筆暫停新開倉(10日)", cb_metric="loss", cb_threshold=3, cb_action_mult=0.0, cb_cooldown_days=10),
        StrategyConfig("CB_2SL_Pause10d", "現行 + 連中2次-7%硬止蝕暫停(10日)", cb_metric="sl", cb_threshold=2, cb_action_mult=0.0, cb_cooldown_days=10),
        StrategyConfig("CB_3SL_Half10d", "現行 + 連中3次-7%硬止蝕轉半注(10日)", cb_metric="sl", cb_threshold=3, cb_action_mult=0.5, cb_cooldown_days=10),
        StrategyConfig("Combo_SecCap2_CB2SLPause", "組合：同板塊<=2 + 連中2次-7%止蝕暫停(10日)", max_per_sector=2, cb_metric="sl", cb_threshold=2, cb_action_mult=0.0, cb_cooldown_days=10),
        StrategyConfig("Combo_SecCap2_CB3LossHalf", "組合：同板塊<=2 + 連輸3筆轉半注(10日)", max_per_sector=2, cb_metric="loss", cb_threshold=3, cb_action_mult=0.5, cb_cooldown_days=10),
        StrategyConfig("Combo_SecCap2_CB3LossPause", "組合：同板塊<=2 + 連輸3筆暫停(10日)", max_per_sector=2, cb_metric="loss", cb_threshold=3, cb_action_mult=0.0, cb_cooldown_days=10),
    )

    strat_rows: list[dict] = []
    baseline_trades: list[dict] = []
    for cfg in strategies:
        row, trades = simulate_strategy(data, cfg)
        strat_rows.append(row)
        if cfg.key == "Baseline_S2_VIX22":
            baseline_trades = trades

    strat_df = pd.DataFrame(strat_rows)
    bucket_df = build_bucket_diagnostics(baseline_trades)

    OUT_STRAT_CSV.parent.mkdir(parents=True, exist_ok=True)
    strat_df.to_csv(OUT_STRAT_CSV, index=False, encoding="utf-8-sig")
    bucket_df.to_csv(OUT_BUCKET_CSV, index=False, encoding="utf-8-sig")
    return strat_df, bucket_df


def main() -> int:
    strat_df, bucket_df = run_experiment()
    print("\n=== [1] 連續虧損/止蝕與同板塊敞口分桶診斷 (無約束 Baseline 實盤交易紀錄) ===")
    print(bucket_df.to_string(index=False))
    print("\n=== [2] 現行 S2+VIX22 vs 斷路器／同板塊上限 12 套組合實證對比 (2年逐日零未來函數) ===")
    print(strat_df.to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
