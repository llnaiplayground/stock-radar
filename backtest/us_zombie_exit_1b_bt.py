# -*- coding: utf-8 -*-
"""
backtest/us_zombie_exit_1b_bt.py
驗證 2 項改善 6 格有限資金組合（實盤真實情境）之提案：
1. 21 交易日僵屍倉換馬（Zombie Exit）：
   - 未達 +10% 升階門檻之橫盤股於第 zombie_days（測 15d / 21d / 25d）平倉騰位；
   - 已升階贏家（step_stage >= 1）容許繼續抱最多 45 交易日。
2. 低波大注股（ATR14 < 2.8%，現行 1.25x 配倉）之 StepUp 校準：
   - V6: 低波股保留原固定 ATR 止賺，不硬推上 +24%
   - V7: 全場改按個股 init_tp_pct 等比例升階鎖利（ATR_SCALED）
   - V8: 將 ATR 波幅配倉倍數上限由 1.25x 壓至 1.00x

完全零未來函數、離線重用 build_dual_track_dataset()（503 隻美股 2 年數據）。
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

from backtest.us_dual_track_breakout_bt import build_dual_track_dataset  # noqa: E402

RESULTS_DIR = ROOT / "backtest" / "results"
OUT_CSV = RESULTS_DIR / "us_zombie_exit_1b_20261223.csv"


@dataclass
class ZombiePos:
    ticker: str
    entry_idx: int
    entry_date: str
    entry_px: float
    shares: float
    cost_basis: float
    stop_px: float
    tp_px: float
    init_tp_pct: float
    atr14_pct: float
    step_stage: int = 0


@dataclass
class VariantCfg:
    name: str
    desc: str
    zombie_days: int
    max_hold_days: int
    step_mode: str  # "NONE" | "LIVE_1B" | "LOW_ATR_NO_STEP" | "ATR_SCALED"
    vol_cap: float = 1.25


def simulate_variant(data: dict, cfg: VariantCfg) -> tuple[dict, pd.DataFrame]:
    master: pd.DatetimeIndex = data["master"]
    first_idx: int = data["first_idx"]
    oos_start_idx: int = data["oos_start_idx"]
    close_p: pd.DataFrame = data["close_panel"]
    high_p: pd.DataFrame = data["high_panel"]
    low_p: pd.DataFrame = data["low_panel"]
    ma20_p: pd.DataFrame = data["ma20_panel"]
    signals: dict[int, dict] = data["signals_by_idx"]

    fee = 0.0005  # 0.05% per side = 0.10% round-trip
    max_slots = 6
    max_new_per_week = 2

    cash = 1.0
    last_known_px: dict[str, float] = {}
    open_positions: list[ZombiePos] = []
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

        # 1. Check intraday SL / TP first, then time exit (zero look-ahead)
        still_open: list[ZombiePos] = []
        for p in open_positions:
            if d <= p.entry_idx:
                still_open.append(p)
                continue

            lo = low_p.at[dt, p.ticker]
            hi = high_p.at[dt, p.ticker]
            cl = close_p.at[dt, p.ticker]
            if pd.notna(cl) and float(cl) > 0:
                last_known_px[p.ticker] = float(cl)

            exit_px = None
            exit_reason = None
            held_days = d - p.entry_idx
            time_limit = cfg.zombie_days if p.step_stage == 0 else cfg.max_hold_days

            if pd.notna(lo) and float(lo) <= p.stop_px:
                exit_px = p.stop_px
                exit_reason = "SL" if p.step_stage == 0 else f"STEP{p.step_stage}_SL"
            elif pd.notna(hi) and float(hi) >= p.tp_px:
                exit_px = p.tp_px
                exit_reason = "TP" if p.step_stage == 0 else f"STEP{p.step_stage}_TP"
            elif held_days >= time_limit:
                exit_px = float(cl) if (pd.notna(cl) and float(cl) > 0) else last_known_px.get(p.ticker, p.entry_px)
                if p.step_stage == 0 and cfg.zombie_days < cfg.max_hold_days:
                    exit_reason = "ZOMBIE_TIME"
                else:
                    exit_reason = "TIME"

            if exit_px is not None:
                proceeds = p.shares * exit_px * (1.0 - fee)
                cash += proceeds
                net_ret = (proceeds / p.cost_basis) - 1.0
                closed_rows.append({
                    "ticker": p.ticker,
                    "entry_idx": p.entry_idx,
                    "entry_date": p.entry_date,
                    "exit_date": dt.strftime("%Y-%m-%d"),
                    "exit_reason": exit_reason,
                    "net_ret": net_ret,
                    "pnl": proceeds - p.cost_basis,
                    "cost_basis": p.cost_basis,
                    "atr14_pct": p.atr14_pct,
                    "hold_days": held_days,
                    "phase": "OOS" if p.entry_idx >= oos_start_idx else "IS",
                })
            else:
                # 3. End-of-day StepUp evaluation (effective strictly from d+1 onward)
                if cfg.step_mode != "NONE" and pd.notna(cl) and float(cl) > 0:
                    cl_f = float(cl)
                    m20_v = ma20_p.at[dt, p.ticker]
                    if pd.notna(m20_v) and cl_f >= float(m20_v):
                        if cfg.step_mode == "LIVE_1B" or (cfg.step_mode == "LOW_ATR_NO_STEP" and p.atr14_pct >= 2.8):
                            if p.step_stage < 2 and cl_f >= p.entry_px * 1.22:
                                p.stop_px = max(p.stop_px, p.entry_px * 1.15)
                                p.tp_px = max(p.tp_px, p.entry_px * 1.38)
                                p.step_stage = 2
                            elif p.step_stage < 1 and cl_f >= p.entry_px * 1.10:
                                p.stop_px = max(p.stop_px, p.entry_px * 1.05)
                                p.tp_px = max(p.tp_px, p.entry_px * 1.24)
                                p.step_stage = 1
                        elif cfg.step_mode == "ATR_SCALED":
                            t_pct = p.init_tp_pct
                            l1_trig = 1.0 + max(0.08, 0.80 * t_pct)
                            l2_trig = 1.0 + 1.40 * t_pct
                            if p.step_stage < 2 and cl_f >= p.entry_px * l2_trig:
                                p.stop_px = max(p.stop_px, p.entry_px * (1.0 + 1.00 * t_pct))
                                p.tp_px = max(p.tp_px, p.entry_px * (1.0 + 2.20 * t_pct))
                                p.step_stage = 2
                            elif p.step_stage < 1 and cl_f >= p.entry_px * l1_trig:
                                p.stop_px = max(p.stop_px, p.entry_px * (1.0 + 0.45 * t_pct))
                                p.tp_px = max(p.tp_px, p.entry_px * (1.0 + 1.50 * t_pct))
                                p.step_stage = 1
                still_open.append(p)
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

                open_positions.append(ZombiePos(
                    ticker=tk,
                    entry_idx=d,
                    entry_date=dt.strftime("%Y-%m-%d"),
                    entry_px=p_entry,
                    shares=shares,
                    cost_basis=cost_basis,
                    stop_px=p_entry * (1.0 - order["stop_pct"]),
                    tp_px=p_entry * (1.0 + order["tp_pct"]),
                    init_tp_pct=order["tp_pct"],
                    atr14_pct=order["atr14_pct"],
                    step_stage=0,
                ))
            pending_orders = []

        # 3. Evaluate weekly signal at Close of d (S0 Pullback pool)
        if d in signals and (d + 1) < len(master):
            sig = signals[d]
            base_mult = sig["s2_vix22_mult"]
            avail = max_slots - len(open_positions)
            if base_mult > 0.0 and avail > 0:
                open_tks = {p.ticker for p in open_positions}
                chosen: list[dict] = []
                for cand in sig["pullback"]:
                    tk = cand["ticker"]
                    if tk in open_tks:
                        continue
                    atr_v = float(cand["atr14_pct"])
                    stop_pct = float(np.clip((2.5 * atr_v) / 100.0, 0.05, 0.12))
                    tp_pct = stop_pct * (15.0 / 7.0)
                    vol_mult = float(np.clip(0.07 / stop_pct, 0.45, cfg.vol_cap))
                    chosen.append({
                        "ticker": tk,
                        "mult": base_mult * vol_mult,
                        "stop_pct": stop_pct,
                        "tp_pct": tp_pct,
                        "atr14_pct": atr_v,
                    })
                    open_tks.add(tk)
                    if len(chosen) >= min(max_new_per_week, avail):
                        break
                pending_orders = chosen

        eq_curve.append(_equity(dt))

    # Close remaining open positions at EOD mark-to-market
    final_dt = master[-1]
    for p in open_positions:
        cl = close_p.at[final_dt, p.ticker]
        exit_px = float(cl) if (pd.notna(cl) and float(cl) > 0) else last_known_px.get(p.ticker, p.entry_px)
        proceeds = p.shares * exit_px * (1.0 - fee)
        net_ret = (proceeds / p.cost_basis) - 1.0
        closed_rows.append({
            "ticker": p.ticker,
            "entry_idx": p.entry_idx,
            "entry_date": p.entry_date,
            "exit_date": final_dt.strftime("%Y-%m-%d"),
            "exit_reason": "EOD",
            "net_ret": net_ret,
            "pnl": proceeds - p.cost_basis,
            "cost_basis": p.cost_basis,
            "atr14_pct": p.atr14_pct,
            "hold_days": len(master) - 1 - p.entry_idx,
            "phase": "OOS" if p.entry_idx >= oos_start_idx else "IS",
        })

    eq = np.array(eq_curve, dtype=float)
    peak = np.maximum.accumulate(eq)
    dd = (eq / peak - 1.0) * 100.0
    cum_ret = float((eq[-1] / eq[0] - 1.0) * 100.0)
    max_dd = float(dd.min())

    oos_off = oos_start_idx - first_idx
    is_ret = float((eq[oos_off - 1] / eq[0] - 1.0) * 100.0)
    oos_ret = float((eq[-1] / eq[oos_off - 1] - 1.0) * 100.0)
    oos_eq = eq[oos_off - 1:]
    oos_dd = float(((oos_eq / np.maximum.accumulate(oos_eq) - 1.0) * 100.0).min())

    df = pd.DataFrame(closed_rows)
    gp = float(df.loc[df["net_ret"] > 0, "net_ret"].sum())
    gl = float(-df.loc[df["net_ret"] < 0, "net_ret"].sum())
    pf = gp / gl if gl > 1e-9 else 99.0

    gp_d = float(df.loc[df["pnl"] > 0, "pnl"].sum())
    gl_d = float(-df.loc[df["pnl"] < 0, "pnl"].sum())
    dollar_pf = gp_d / gl_d if gl_d > 1e-9 else 99.0

    is_df = df[df["phase"] == "IS"]
    is_gp = float(is_df.loc[is_df["net_ret"] > 0, "net_ret"].sum())
    is_gl = float(-is_df.loc[is_df["net_ret"] < 0, "net_ret"].sum())
    is_pf = is_gp / is_gl if is_gl > 1e-9 else 99.0

    oos_df = df[df["phase"] == "OOS"]
    o_gp = float(oos_df.loc[oos_df["net_ret"] > 0, "net_ret"].sum())
    o_gl = float(-oos_df.loc[oos_df["net_ret"] < 0, "net_ret"].sum())
    oos_pf = o_gp / o_gl if o_gl > 1e-9 else 99.0

    z_df = df[df["exit_reason"] == "ZOMBIE_TIME"]
    low_pnl = float(df.loc[df["atr14_pct"] < 2.8, "pnl"].sum() * 100.0)
    high_pnl = float(df.loc[df["atr14_pct"] >= 2.8, "pnl"].sum() * 100.0)

    summary = {
        "Variant": cfg.name,
        "Desc": cfg.desc,
        "Trades": int(len(df)),
        "Avg_Hold_d": round(float(df["hold_days"].mean()), 1),
        "WinRate_Pct": round(float((df["net_ret"] > 0).mean() * 100.0), 1),
        "Avg_Ret_Pct": round(float(df["net_ret"].mean() * 100.0), 2),
        "PF": round(pf, 2),
        "Dollar_PF": round(dollar_pf, 2),
        "Cum_Ret_Pct": round(cum_ret, 2),
        "Max_DD_Pct": round(max_dd, 2),
        "Ret_DD": round(cum_ret / abs(max_dd), 2) if max_dd < -1e-6 else 0.0,
        "IS_Ret_Pct": round(is_ret, 2),
        "IS_PF": round(is_pf, 2),
        "OOS_Trades": int(len(oos_df)),
        "OOS_Ret_Pct": round(oos_ret, 2),
        "OOS_DD_Pct": round(oos_dd, 2),
        "OOS_PF": round(oos_pf, 2),
        "Zombie_Exits": int(len(z_df)),
        "Zombie_Avg_Pct": round(float(z_df["net_ret"].mean() * 100.0), 2) if len(z_df) else 0.0,
        "LowATR_PnL_Pct": round(low_pnl, 2),
        "HighATR_PnL_Pct": round(high_pnl, 2),
    }
    return summary, df


def main() -> int:
    print("[ZOMBIE-BT] Building 2Y zero-look-ahead US dataset (reusing S0 pullback pool)...")
    data = build_dual_track_dataset(years=2)

    cfgs = [
        VariantCfg("V0_21d_Fixed_OCO", "基準: 21日固定ATR OCO", 21, 21, "NONE", 1.25),
        VariantCfg("V1_45d_Live1B_Current", "現行: 45日硬揸+1B", 45, 45, "LIVE_1B", 1.25),
        VariantCfg("V2_21d_Hard_1B", "對照: 21日硬平+1B", 21, 21, "LIVE_1B", 1.25),
        VariantCfg("V3_21d_Zombie_Ride45_1B", "主測: 21日清僵屍/贏家抱45日", 21, 45, "LIVE_1B", 1.25),
        VariantCfg("V4_15d_Zombie_Ride45_1B", "敏感: 15日清僵屍/贏家抱45日", 15, 45, "LIVE_1B", 1.25),
        VariantCfg("V5_25d_Zombie_Ride45_1B", "敏感: 25日清僵屍/贏家抱45日", 25, 45, "LIVE_1B", 1.25),
        VariantCfg("V6_21d_Zombie_LowATR_FixedTP", "低波固定TP+21日清僵屍", 21, 45, "LOW_ATR_NO_STEP", 1.25),
        VariantCfg("V7_21d_Zombie_ATR_Scaled_StepUp", "按ATR等比升階+21日清僵屍", 21, 45, "ATR_SCALED", 1.25),
        VariantCfg("V8_21d_Zombie_Ride45_CapVol1.0", "配倉上限1.0x+21日清僵屍", 21, 45, "LIVE_1B", 1.00),
    ]

    rows = []
    dfs: dict[str, pd.DataFrame] = {}
    for cfg in cfgs:
        summary, df = simulate_variant(data, cfg)
        rows.append(summary)
        dfs[cfg.name] = df

    hdr = (
        f"{'Variant':32s} | {'N':>3s} {'HD':>4s} {'WR%':>5s} {'Avg%':>6s} {'PF':>4s} {'$PF':>4s} "
        f"| {'2Y%':>7s} {'DD%':>6s} {'R/DD':>4s} "
        f"| {'IS%':>7s} {'OOS%':>7s} {'OOS_DD':>6s} {'OPF':>4s} "
        f"| {'ZN':>2s} {'ZAvg%':>6s} | {'LowATR$':>7s} {'HighATR$':>8s}"
    )
    print("\n=== 2Y ZERO-LOOK-AHEAD 6-SLOT PORTFOLIO COMPARISON (ZOMBIE EXIT & LOW-ATR CALIBRATION) ===")
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        print(
            f"{r['Variant']:32s} | {r['Trades']:3d} {r['Avg_Hold_d']:4.1f} {r['WinRate_Pct']:5.1f} "
            f"{r['Avg_Ret_Pct']:+6.2f} {r['PF']:4.2f} {r['Dollar_PF']:4.2f} "
            f"| {r['Cum_Ret_Pct']:+7.2f} {r['Max_DD_Pct']:6.2f} {r['Ret_DD']:4.2f} "
            f"| {r['IS_Ret_Pct']:+7.2f} {r['OOS_Ret_Pct']:+7.2f} {r['OOS_DD_Pct']:6.2f} {r['OOS_PF']:4.2f} "
            f"| {r['Zombie_Exits']:2d} {r['Zombie_Avg_Pct']:+6.2f} | {r['LowATR_PnL_Pct']:+7.2f} {r['HighATR_PnL_Pct']:+8.2f}"
        )

    # Pick best among V6/V7/V8 by Cum_Ret_Pct
    best_alt = max(["V6_21d_Zombie_LowATR_FixedTP", "V7_21d_Zombie_ATR_Scaled_StepUp", "V8_21d_Zombie_Ride45_CapVol1.0"],
                   key=lambda k: next(x["Cum_Ret_Pct"] for x in rows if x["Variant"] == k))
    print("\n=== EXIT REASON BREAKDOWN (KEY VARIANTS) ===")
    for k in ("V2_21d_Hard_1B", "V3_21d_Zombie_Ride45_1B", best_alt):
        df = dfs[k]
        print(f"\n--- {k} (total_pnl={df['pnl'].sum()*100:+.2f}%) ---")
        g = df.groupby("exit_reason").agg(
            cnt=("net_ret", "count"),
            avg_ret_pct=("net_ret", lambda x: x.mean() * 100.0),
            sum_pnl_pct=("pnl", lambda x: x.sum() * 100.0),
            avg_hd=("hold_days", "mean"),
        )
        print(g.round(2))

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(OUT_CSV, index=False, encoding="utf-8-sig")
    print(f"\n[ZOMBIE-BT] Saved results to {OUT_CSV}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
