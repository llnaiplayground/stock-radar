# -*- coding: utf-8 -*-
"""
local_advisor.py - 本機實戰交易行動顧問（0 Grok Token 版）
功能：
1. 讀取 scan_cache.json（或加 --refresh 本機重掃），套用 P1.7 最新邏輯：
   - 港股：更新版四關雙軌（不封頂 6.5，達 HK_MidTrend_RS20 加 +0.5）
   - 美股：P1.6-B 實證勝出「純趨勢 + RS63 + VCP 加權」龍頭排序
2. 自動查詢美股未來 14 日財報日（yfinance，可加 --no-earnings 跳過）及對照港股每手股數
3. 自動為現有持倉做紅黃綠燈巡檢，並依 --cash / --equity 以損定量計算富途落單行動卡
4. 輸出至終端及 local_brief.txt（已列入 .gitignore 保護私隱）
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import date, datetime, time as dt_time, timedelta
from zoneinfo import ZoneInfo

import yfinance as yf

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

import daily_scanner as ds  # noqa: E402
from analyzer import (  # noqa: E402
    compute_reward_risk_ratio,
    compute_us_atr_risk_parity,
    estimate_atr14_pct_from_chart_bars,
    normalize_ticker_for_yf,
)
from hk_intraday_radar import _post_telegram_message  # noqa: E402

LOCAL_BRIEF_PATH = os.path.join(PROJECT_DIR, "local_brief.txt")
HOLDINGS_STATE_PATH = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "stock-radar",
    "holdings_alert_state.json",
)

# 常用港股標準每手股數（Lot Size）對照表；未收錄股會標註「待核實每手股數」
HK_LOT_SIZES: dict[str, int] = {
    "0005.HK": 400,
    "0011.HK": 100,
    "0027.HK": 1000,
    "0175.HK": 1000,
    "0241.HK": 2000,
    "0268.HK": 1000,
    "0285.HK": 500,
    "0300.HK": 100,
    "0388.HK": 100,
    "0669.HK": 500,
    "0700.HK": 100,
    "0968.HK": 2000,
    "0981.HK": 500,
    "0992.HK": 2000,
    "1024.HK": 100,
    "1211.HK": 500,
    "1810.HK": 200,
    "2015.HK": 100,
    "2269.HK": 500,
    "2382.HK": 100,
    "2800.HK": 500,
    "3690.HK": 100,
    "3888.HK": 1000,
    "6078.HK": 200,
    "6181.HK": 100,
    "6869.HK": 500,
    "9618.HK": 50,
    "9660.HK": 600,
    "9868.HK": 100,
    "9888.HK": 50,
    "9988.HK": 100,
    "9999.HK": 100,
}

USD_TO_HKD = 7.78
EARNINGS_SKIP_DAYS = 14
CORE_ETF_TICKERS = frozenset({"2800.HK", "QQQ", "SPY", "SOXX", "CIBR", "SGOV"})
US_TIME_REVIEW_TRADING_DAYS = 21


def fetch_upcoming_earnings_days(ticker: str, now_dt: datetime | None = None) -> int | None:
    """用 yfinance 查詢美股距離下次財報日數（查無資料或異常回傳 None）"""
    if ticker.endswith(".HK"):
        return None
    ref_dt = now_dt or datetime.now(ZoneInfo("Asia/Hong_Kong"))
    try:
        cal = yf.Ticker(ticker).calendar
        if not isinstance(cal, dict):
            return None
        ed_raw = cal.get("Earnings Date")
        if isinstance(ed_raw, (list, tuple)) and ed_raw:
            first_ed = ed_raw[0]
        else:
            first_ed = ed_raw
        if first_ed is None:
            return None
        ed_date = first_ed.date() if hasattr(first_ed, "date") else datetime.fromisoformat(str(first_ed)[:10]).date()
        return (ed_date - ref_dt.date()).days
    except Exception:
        return None


def compute_position_plan(
    item: dict,
    market: str,
    equity_hkd: float,
    cash_hkd: float,
    lot_sizes: dict[str, int] | None = None,
) -> dict:
    """依 Grok 第 5 條「以損定量＋整手換算＋20% 上限」計算建議下單參數"""
    sym = normalize_ticker_for_yf(item.get("ticker", ""))
    close_v = float(item.get("close") or 0.0)
    boll_mid = float(item.get("boll_mid") or 0.0)
    sup1_v = float(item.get("sup1_price") or 0.0)
    res1_v = float(item.get("res1_price") or 0.0)
    trend_ok = bool(item.get("trend_ok"))

    if close_v <= 0:
        return {"ok": False, "reason": "無有效價格"}

    # 買入價：貼近中軌 <=3% 用現價，偏離 >5% 預埋中軌+1%
    if boll_mid > 0 and ((close_v - boll_mid) / boll_mid * 100.0) > 5.0:
        entry_px = round(boll_mid * 1.01, 2)
        entry_mode = "預埋低吸(中軌+1%)"
    else:
        entry_px = round(close_v, 2)
        entry_mode = "現價附近限價"

    # 止蝕價：港股沿用技術支持下方 3% 與 -8% 硬上限；美股優先套用 2.5x ATR14% 動態防掃止蝕 [5%-12%]
    us_rp = None
    if market == "US":
        atr_pct = item.get("atr14_pct")
        if atr_pct is None:
            atr_pct = estimate_atr14_pct_from_chart_bars(item.get("chart_bars"))
        us_rp = compute_us_atr_risk_parity(entry_px, atr_pct)

    tech_stop = round(sup1_v * 0.97, 2) if sup1_v > 0 else round(entry_px * 0.92, 2)
    if market == "HK":
        hard_stop = round(entry_px * 0.92, 2)
        stop_px = max(tech_stop, hard_stop) if tech_stop < entry_px else hard_stop
    elif us_rp:
        stop_px = us_rp["stop_px"]
    else:
        stop_px = tech_stop if tech_stop < entry_px else round(entry_px * 0.92, 2)

    stop_trigger_px = round(stop_px, 2)
    stop_limit_px = round(stop_trigger_px * 0.992, 2)
    stop_pct = max(0.02, (entry_px - stop_trigger_px) / entry_px)

    risk_pct = 0.01 if trend_ok else 0.005
    risk_budget_hkd = equity_hkd * risk_pct
    max_pos_hkd = min(equity_hkd * 0.20, cash_hkd)
    target_pos_hkd = min(risk_budget_hkd / stop_pct, max_pos_hkd)

    if market == "HK":
        lot_map = lot_sizes if lot_sizes is not None else HK_LOT_SIZES
        lot = lot_map.get(sym)
        raw_shares = int(target_pos_hkd // entry_px)
        if lot:
            lots = raw_shares // lot
            if lots < 1:
                one_lot_risk = lot * entry_px * stop_pct
                if one_lot_risk > risk_budget_hkd * 1.3 or lot * entry_px > max_pos_hkd:
                    return {"ok": False, "reason": f"1手({lot}股)約${lot*entry_px:.0f}風險超標，建議放棄"}
                lots = 1
            shares = lots * lot
            qty_label = f"買入 {lots} 手，共 {shares} 股（每手 {lot} 股）"
        else:
            shares = max(0, raw_shares)
            qty_label = f"參考約 {shares} 股（待核實港交所每手股數後向下取整）"
    else:
        pos_usd = target_pos_hkd / USD_TO_HKD
        shares = int(pos_usd // entry_px)
        if shares < 1:
            return {"ok": False, "reason": "可用現金不足 1 股或風險預算過低"}
        qty_label = f"買入 {shares} 股（約 ${shares * entry_px:.0f} USD）"

    if us_rp:
        tp_px = us_rp["tp_px"]
    else:
        tp_px = round(res1_v, 2) if res1_v > entry_px * 1.03 else max(round(float(item.get("res2_price") or 0.0), 2), round(entry_px * 1.10, 2))
    rr_est = compute_reward_risk_ratio(entry_px, tp_px, stop_trigger_px)
    return {
        "ok": True,
        "entry_px": entry_px,
        "entry_mode": entry_mode,
        "stop_trigger_px": stop_trigger_px,
        "stop_limit_px": stop_limit_px,
        "stop_pct": round(stop_pct * 100.0, 1),
        "tp_px": tp_px,
        "rr_est": rr_est,
        "risk_tier": "標準主攻倉(1%風險)" if trend_ok else "半注波段倉(0.5%風險)",
        "qty_label": qty_label,
        "atr14_pct": us_rp["atr14_pct"] if us_rp else None,
        "size_mult": us_rp["size_mult"] if us_rp else 1.0,
    }


def _is_market_regime_red(regime_str: str) -> bool:
    """判定該市場基準燈號是否處於『🔴 深度偏弱／暫停日線新倉』紅燈狀態。"""
    s = str(regime_str or "")
    return any(tok in s for tok in ("🔴", "深度偏弱", "深度轉弱", "暫停日線新倉"))


def evaluate_red_light_profit_lock_signal(
    item: dict,
    mkt: str,
    open_trade: dict | None,
    market_regime_str: str = "",
) -> dict | None:
    """
    大市紅燈高位鎖半利（E2｜2 年零未來函數美港雙市場全勝實證）：
    - 美股 (503 股)：2Y +28.74% (vs E0 +27.23%) / $PF 1.53 (vs 1.49) / R/DD 2.54 / 離場後 10 日均 -3.35%
    - 港股 (85 股)：2Y +23.97% (vs E0 +20.57%) / DD -9.13% (vs -10.34%) / $PF 1.46 / 離場後 10 日均 -0.52%
    僅於所屬市場亮紅燈且非 ETF 持倉浮盈 >= +5.0% 時觸發；嚴禁對虧損股或破 20MA 股無差別恐慌清倉。
    """
    if not isinstance(open_trade, dict) or open_trade.get("status") != "OPEN":
        return None
    sym = normalize_ticker_for_yf(str(item.get("ticker") or open_trade.get("ticker") or ""))
    if sym in CORE_ETF_TICKERS:
        return None
    if not _is_market_regime_red(market_regime_str):
        return None
    try:
        entry_px = float(open_trade.get("entry_price") or 0.0)
    except (TypeError, ValueError):
        return None
    close_v = float(item.get("close") or 0.0)
    if entry_px <= 0 or close_v <= 0:
        return None
    gain_pct = (close_v - entry_px) / entry_px * 100.0
    if gain_pct < 5.0:
        return None
    breakeven_sl = round(entry_px * 1.01, 2)
    if mkt == "HK":
        note = (
            f"大市紅燈且浮盈已達 {gain_pct:+.1f}%（2年實證E2：2Y +23.97% / DD -9.13%）！"
            f"若持有 ≥2 手先沽一半落袋、餘半 OCO 止蝕移至 {breakeven_sl:.2f}(+1%保本)；"
            f"若僅持 1 手無法拆半，直接將 OCO 止蝕上移至 {breakeven_sl:.2f}(E1保本+1%)"
        )
    else:
        note = (
            f"大市紅燈且浮盈已達 {gain_pct:+.1f}%（2年實證E2：2Y +28.74% / $PF 1.53 / 走後10日均-3.35%）！"
            f"建議先沽一半落袋，餘半 OCO 止蝕上移至 {breakeven_sl:.2f}(+1%保本｜僅限正規盤RTH)"
        )
    return {
        "stage": "RED_TRIM_HALF_E2",
        "direction": "PROTECT",
        "badge": "🛡️ 紅燈高位鎖半利(E2)",
        "gain_pct": round(gain_pct, 2),
        "entry_px": round(entry_px, 2),
        "breakeven_sl": breakeven_sl,
        "market": mkt,
        "note": note,
    }


def evaluate_dynamic_oco_signal(
    item: dict,
    mkt: str,
    open_trade: dict | None,
    ref_dt: datetime | None = None,
) -> dict | None:
    """
    依 2 年零未來函數 IS+OOS 獨立拆測實證（選項 1B / S3_StepUpOnly_L1_10pct，201 筆美股：2Y PF 1.50 / 累積 +92.6% / 回撤 -14.4% / OOS PF 1.27）：
    - 港美統一「只做強勢階梯上調（鎖利 +5%），停用純技術破線／縮量砍弱」：
      ① 浮盈 >= +10% 且企穩 20MA ➔ 一階上調 OCO 止賺至 +24%，止損推至成本 +5.0%（保留 4.5% 正常回踩呼吸空間防被震走）
      ② 浮盈 >= +18% 且企穩 20MA ➔ 二階上調 OCO 止賺至 +38%，止損鎖定至少 +8%（或貼近中軌/現價-4%）
    - 下調止賺僅由 Grok 20:30 新聞巡邏查獲實質基本面不利消息（配股／減持／盈警／大客砍單等）時觸發；不再因第 3 日普通技術破線/縮量收緊止損破壞 ATR 2.5x 防洗盤保護。
    """
    if not open_trade or open_trade.get("status") != "OPEN":
        return None
    try:
        entry_px = float(open_trade.get("entry_price") or 0.0)
    except (TypeError, ValueError):
        return None
    close_v = float(item.get("close") or 0.0)
    if entry_px <= 0 or close_v <= 0:
        return None

    boll_mid = float(item.get("boll_mid") or 0.0)
    gain_pct = (close_v - entry_px) / entry_px * 100.0
    above_20 = (boll_mid <= 0) or (close_v >= boll_mid)

    if gain_pct >= 18.0 and above_20:
        new_tp = round(entry_px * 1.38, 2)
        mid_floor = boll_mid * 1.01 if boll_mid > 0 else entry_px * 1.08
        new_sl = round(max(entry_px * 1.08, min(close_v * 0.96, mid_floor)), 2)
        return {
            "stage": "STEP_UP_L2",
            "direction": "UP",
            "badge": "🚀 二階上調OCO(+38%)",
            "gain_pct": round(gain_pct, 2),
            "entry_px": round(entry_px, 2),
            "new_tp": new_tp,
            "new_sl": new_sl,
        }

    if gain_pct >= 10.0 and above_20:
        new_tp = round(entry_px * 1.24, 2)
        new_sl = round(entry_px * 1.05, 2)
        return {
            "stage": "STEP_UP_L1",
            "direction": "UP",
            "badge": "🚀 一階上調OCO(+24%+鎖利5%)",
            "gain_pct": round(gain_pct, 2),
            "entry_px": round(entry_px, 2),
            "new_tp": new_tp,
            "new_sl": new_sl,
        }

    return None


def _count_trading_days_held(entry_date_str: str, ref_dt: datetime | None = None) -> int | None:
    """委派至 trade_ledger.count_trading_days_held，確保全系統共用單一持倉日數計算標準。"""
    from trade_ledger import count_trading_days_held  # noqa: PLC0415

    return count_trading_days_held(entry_date_str, ref_dt=ref_dt)


def evaluate_us_time_review_signal(
    item: dict,
    mkt: str,
    open_trade: dict | None,
    ref_dt: datetime | None = None,
    min_trading_days: int = US_TIME_REVIEW_TRADING_DAYS,
) -> dict | None:
    """
    美股非 ETF 滿 21 交易日溫柔到期評估鬧鐘（選項 B）：
    依 503 隻美股 2 年 6 格有限資金實證（V2：+27.23% / PF 1.69 / OOS +7.39% vs 死揸 45 日 +2.05%），
    僅發出到期評估提醒，絕不自動改 OCO、不轉紅燈、亦不觸發額外 Grok Webhook。
    """
    if mkt != "US" or not isinstance(open_trade, dict) or open_trade.get("status") != "OPEN":
        return None
    sym = normalize_ticker_for_yf(str(item.get("ticker") or open_trade.get("ticker") or ""))
    if sym in CORE_ETF_TICKERS:
        return None
    held_days = _count_trading_days_held(str(open_trade.get("entry_date") or ""), ref_dt=ref_dt)
    if held_days is None or held_days < min_trading_days:
        return None
    try:
        entry_px = float(open_trade.get("entry_price") or 0.0)
    except (TypeError, ValueError):
        return None
    close_v = float(item.get("close") or 0.0)
    if entry_px <= 0 or close_v <= 0:
        return None
    gain_pct = round((close_v - entry_px) / entry_px * 100.0, 1)
    return {
        "held_trading_days": held_days,
        "entry_date": str(open_trade.get("entry_date") or "")[:10],
        "gain_pct": gain_pct,
        "badge": f"⏰ 滿{held_days}交易日到期評估",
        "note": (
            f"持倉滿 {held_days} 交易日（{gain_pct:+.1f}%），"
            "按 V2 回測宜評估落袋或換馬新強股（保留原 OCO，不自動改單）"
        ),
    }


def evaluate_holdings_traffic_light(
    cache_data: dict,
    open_trades: list[dict] | None = None,
    now_dt: datetime | None = None,
) -> list[dict]:
    """對現有港美股持倉進行紅黃綠燈＋富途動態 OCO 上調/下調主動巡檢"""
    from trade_ledger import load_trades

    ref_dt = now_dt or datetime.now(ZoneInfo("Asia/Hong_Kong"))
    if open_trades is None:
        ledger_p = os.path.join(PROJECT_DIR, "trades_ledger.csv")
        all_tr = load_trades(ledger_p) if os.path.exists(ledger_p) else []
        open_trades = [t for t in all_tr if t.get("status") == "OPEN"]
    open_by_tk = {normalize_ticker_for_yf(str(t.get("ticker") or "")): t for t in (open_trades or []) if t.get("ticker")}

    held_set = {
        normalize_ticker_for_yf(s)
        for s in (ds.MY_HOLDINGS_US + ds.MY_HOLDINGS_HK)
        if str(s).strip()
    }
    us_all = cache_data.get("US", {}).get("all_items") or cache_data.get("US", {}).get("items", [])
    hk_all = cache_data.get("HK", {}).get("all_items") or cache_data.get("HK", {}).get("items", [])
    daily_map = {normalize_ticker_for_yf(x.get("ticker", "")): x for x in (us_all + hk_all) if x.get("ticker")}

    results: list[dict] = []
    for sym in sorted(held_set):
        it = daily_map.get(sym)
        if not it:
            results.append({
                "ticker": sym,
                "name": sym,
                "market": "HK" if sym.endswith(".HK") else "US",
                "close": 0.0,
                "chg_pct": 0.0,
                "total_score": 0.0,
                "light": "GRAY",
                "badge": "⚪ 暫無數據",
                "triggers": [],
                "action": "快取暫無日線數據，請跑 --holdings-only 或 --refresh 更新",
                "is_etf": sym in CORE_ETF_TICKERS,
                "time_review": None,
            })
            continue

        mkt = "HK" if sym.endswith(".HK") else "US"
        is_etf = sym in CORE_ETF_TICKERS
        close_v = float(it.get("close") or 0.0)
        chg_pct = float(it.get("chg_pct") or 0.0)
        total_score = float(it.get("total_score") or 0.0)
        r1 = float(it.get("res1_price") or 0.0)
        s1 = float(it.get("sup1_price") or 0.0)
        sup1_pct = ((s1 - close_v) / close_v * 100.0) if (close_v > 0 and s1 > 0) else -99.0
        triggers = ds._evaluate_holding_triggers(it, mkt, "日線 1D")
        below_mid = any("跌穿中軌" in t for t in triggers)
        trend_ok = bool(it.get("trend_ok"))
        stop_ref = round(max(s1 * 0.97, close_v * 0.92), 2) if mkt == "HK" else round(s1 * 0.97, 2)
        stop_limit_ref = round(stop_ref * 0.992, 2)
        stop_dist_pct = ((close_v - stop_ref) / close_v * 100.0) if (close_v > 0 and stop_ref > 0) else 99.0
        stop_session = "GTC【嚴禁夜盤】" if mkt == "US" else "GTC正規盤"
        tp_session = "GTC【必選盤前盤後+夜盤】" if mkt == "US" else "GTC正規盤"

        dyn_oco = None
        red_profit_lock = None
        time_review = None
        hk_runway = None
        needs_grok_oco = False
        mkt_regime_str = str((cache_data.get("market_regime") or {}).get(mkt) or "")
        if not is_etf:
            dyn_oco = evaluate_dynamic_oco_signal(it, mkt, open_by_tk.get(sym), ref_dt=ref_dt)
            red_profit_lock = evaluate_red_light_profit_lock_signal(
                it, mkt, open_by_tk.get(sym), market_regime_str=mkt_regime_str
            )
            if mkt == "US":
                time_review = evaluate_us_time_review_signal(it, mkt, open_by_tk.get(sym), ref_dt=ref_dt)
            else:
                try:
                    from trade_ledger import evaluate_hk_holding_runway  # noqa: PLC0415

                    hk_runway = evaluate_hk_holding_runway(it)
                except Exception:
                    hk_runway = None

        if is_etf:
            if below_mid and total_score <= 4.0:
                light, badge = "YELLOW", "🟡 ETF偏弱"
                action = f"【純知會・免操作】核心ETF跌穿中軌 ({total_score:.1f}/10)，留意大市倉位；防守1 {s1:.2f}"
            else:
                light, badge = "GREEN", "🟢 正常續抱"
                action = f"核心ETF不推主動止賺（防守1 {s1:.2f}）"
        elif (s1 > 0 and close_v < s1) or (stop_dist_pct <= 2.0) or (below_mid and not trend_ok and total_score <= 5.0):
            light, badge = "RED", "🔴 紅燈警戒"
            why = "已破防守1" if (s1 > 0 and close_v < s1) else (f"距止蝕位僅 {stop_dist_pct:.1f}%" if stop_dist_pct <= 2.0 else "跌穿中軌且評分轉弱")
            action = f"🚨 {why}！【已自動通知 Grok 查新聞定去留，請睇 Grok 建議】（富途 OCO 止損參考 {stop_ref:.2f}｜{stop_session}）"
        elif dyn_oco is not None:
            light, badge = "YELLOW", dyn_oco["badge"]
            needs_grok_oco = True
            triggers = list(triggers) + [dyn_oco["stage"]]
            if dyn_oco["direction"] == "UP":
                action = (
                    f"🚀 浮盈已達 {dyn_oco['gain_pct']:+.1f}% 企穩均線！【⏳ 待 Grok 核對富途現單，以 Grok 回覆為準】"
                    f"理論鎖利位：止賺 {dyn_oco['new_tp']:.2f}／止損 {dyn_oco['new_sl']:.2f}（鎖利+5%防回吐；若富途已改妥可忽略）"
                )
            else:
                action = (
                    f"⚠️ 觸發不利消息下調參考（帳面 {dyn_oco['gain_pct']:+.1f}%）！【⏳ 待 Grok 核對富途現單，以 Grok 回覆為準】"
                    f"理論快閃位：止賺 {dyn_oco['new_tp']:.2f}／止損 {dyn_oco['new_sl']:.2f}（若富途已改妥可忽略）"
                )
            if red_profit_lock is not None:
                safe_sl = max(float(dyn_oco["new_sl"]), float(red_profit_lock["breakeven_sl"]))
                action = f"{action}｜🛡️ 大市紅燈(E2)：可同步先沽一半落袋，餘半止蝕守 {safe_sl:.2f}"
        elif red_profit_lock is not None:
            light, badge = "YELLOW", red_profit_lock["badge"]
            needs_grok_oco = True
            triggers = list(triggers) + [red_profit_lock["stage"]]
            action = f"🛡️ {red_profit_lock['note']}【⏳ 待 AI 核對富途現單與股數】"
        elif below_mid and trend_ok:
            light, badge = "YELLOW", "🟡 黃燈回踩觀察"
            action = f"【純知會・已有富途 OCO 免操作】短線回踩20日線但 Trend+RS 仍在（未觸發 Grok；OCO 止損參考 {stop_ref:.2f}，收復 {r1:.2f} 轉強）"
        elif any(("阻力1" in t or "超買" in t or "頂背離" in t or "縮量" in t) for t in triggers):
            light, badge = "YELLOW", "🟡 黃燈止賺/上移"
            action = (
                f"【免改單・守實原 OCO】升近阻力 {r1:.2f} 或短線超買，"
                f"未達 +10% 升階門檻，按 1B 規則交由原設 OCO 處理，勿提前收緊止蝕"
            )
        elif triggers:
            light, badge = "YELLOW", "🟡 黃燈轉弱留意"
            action = f"【純知會・已有富途 OCO 免操作】觸發 {'、'.join(triggers)}（未觸發 Grok；確認富途 OCO 止損 {stop_ref:.2f} 在位即可）"
        else:
            light, badge = "GREEN", "🟢 綠燈續抱"
            dist_txt = f"距防守1 {abs(sup1_pct):.1f}%" if s1 > 0 else "趨勢正常"
            if mkt == "US":
                action = f"走勢健康暫無須操作（上日正盤收市，{dist_txt}，防守1 {s1:.2f}；盤前異動見22:00雷達）"
            else:
                action = f"走勢健康暫無須操作（{dist_txt}，防守1 {s1:.2f}）"

        if time_review is not None:
            action = f"{action}｜⏰ {time_review['note']}"

        results.append({
            "ticker": sym,
            "name": it.get("name", sym),
            "market": mkt,
            "close": close_v,
            "chg_pct": chg_pct,
            "total_score": total_score,
            "light": light,
            "badge": badge,
            "triggers": triggers,
            "action": action,
            "is_etf": is_etf,
            "needs_grok_oco": needs_grok_oco,
            "dynamic_oco": dyn_oco,
            "red_profit_lock": red_profit_lock,
            "time_review": time_review,
            "hk_runway": hk_runway,
        })

    order = {"RED": 0, "YELLOW": 1, "GRAY": 2, "GREEN": 3}
    results.sort(key=lambda r: (order.get(r["light"], 9), r["ticker"]))
    return results


def _is_ticker_in_active_grok_red_window(ticker: str, now_dt: datetime) -> bool:
    """僅於該市場交易／盤前時段允許紅燈喚醒 Grok（防港股日頭用美股昨收舊價反覆轟炸）"""
    if now_dt.weekday() >= 5:
        return False
    t = now_dt.time()
    if str(ticker or "").strip().upper().endswith(".HK"):
        return dt_time(9, 30) <= t <= dt_time(16, 15)
    return dt_time(21, 30) <= t < dt_time(23, 45)


FREE_PYTHON_RADAR_BANNER = "⚙️ 【Stock-Radar 免費數據雷達｜純掃描・非 AI 建議】"


def format_holdings_traffic_light_telegram(
    cache_data: dict,
    rows: list[dict],
    now_hk: str,
    now_dt: datetime | None = None,
) -> str:
    """組裝精簡持倉紅黃綠燈 Telegram 快訊（每隻持倉之間以空行分隔，綠燈亦顯示完整漲跌、評分與防守位）"""
    regime = cache_data.get("market_regime", {})
    us_reg = regime.get("US", "SPY [暫無數據]")
    hk_reg = regime.get("HK", "02800.HK [暫無數據]")
    ref_dt = now_dt or datetime.now(ZoneInfo("Asia/Hong_Kong"))
    red_count = sum(1 for r in rows if r["light"] == "RED")
    active_red_count = sum(
        1 for r in rows if r["light"] == "RED" and _is_ticker_in_active_grok_red_window(r["ticker"], ref_dt)
    )
    oco_count = sum(1 for r in rows if r.get("needs_grok_oco"))
    yellow_count = sum(1 for r in rows if r["light"] == "YELLOW")
    green_count = sum(1 for r in rows if r["light"] == "GREEN")

    if active_red_count > 0:
        guidance_line = "📣 行動指引：🚨 有紅燈破位股【已自動轉交 Grok 查新聞審核】，請直接睇 Grok 對話框最終指令！"
    elif red_count > 0:
        guidance_line = "📣 行動指引：⏸️ 美股現正休市（已於 05:30 早報覆核，將於 21:30 美股盤前由 Grok 核查）—— 已有富途 OCO 暫無須日頭改單！"
    elif oco_count > 0:
        guidance_line = "📣 行動指引：🚀 有持倉觸發【動態 OCO 止賺上調／下調】，已自動轉交 Grok 核對新聞與富途掛單出改單卡！"
    else:
        guidance_line = "📣 行動指引：🙌 純狀態知會（無紅燈・未觸發 Grok）—— 如已設妥富途 OCO 止盈止損單，無須任何操作！"

    lines = [
        FREE_PYTHON_RADAR_BANNER,
        f"🚦 【持倉紅黃綠燈巡檢】{now_hk}",
        f"大市：美股 {us_reg}｜港股 {hk_reg}",
        f"狀態：🔴 {red_count} 警戒｜🟡 {yellow_count} 留意｜🟢 {green_count} 正常",
        guidance_line,
        "────────────────────",
    ]
    blocks = []
    for r in rows:
        if r["light"] in ("RED", "YELLOW", "GREEN"):
            blocks.append(
                f"{r['badge']} {r['ticker']}({r['name']}) 現:{r['close']:.2f} ({r['chg_pct']:+.2f}%) 分:{r['total_score']:.1f}/10\n"
                f"  👉 {r['action']}"
            )
        else:
            blocks.append(f"{r['badge']} {r['ticker']}：{r['action']}")

    if blocks:
        lines.append("\n\n".join(blocks))
    return "\n".join(lines)


def _normalize_trigger_category(trigger: str) -> str:
    """移除觸發條件括號內隨盤中價格跳動之數字（例如 '轉弱(4.5/10)' -> '轉弱'），避免重複轟炸"""
    return re.sub(r"\([^)]*\)", "", str(trigger or "")).strip()


def _ticker_red_level(row_obj: dict) -> int:
    """紅燈嚴重分級：2 = 跌穿防守1或逼近硬止蝕位 (SEVERE_STOP)，1 = 一般紅燈警戒 (RED_BASE)"""
    act = str(row_obj.get("action") or "")
    return 2 if ("距止蝕位僅" in act or "已破防守1" in act) else 1


def _stored_red_level(val: object) -> int:
    """兼容舊版 hash 字串狀態，防止升級當日重複補推已通知過之股票"""
    if val is None or val == "" or val is False or val == 0:
        return 0
    s = str(val).strip().upper()
    if s in ("2", "SEVERE_STOP"):
        return 2
    # 1 / RED_BASE / 舊版非空 hash 一律視為當日已推過一般紅燈
    return 1


def _compute_traffic_signature(rows: list[dict]) -> str:
    relevant = []
    for r in rows:
        if r["light"] in ("RED", "YELLOW"):
            cats = sorted({_normalize_trigger_category(t) for t in (r.get("triggers") or []) if _normalize_trigger_category(t)})
            lvl = _ticker_red_level(r) if r["light"] == "RED" else 0
            relevant.append(f"{r['ticker']}:{r['light']}:{lvl}:{','.join(cats)}")
    raw = "|".join(relevant)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16] if raw else ""


def _load_live_futu_orders_map(
    futu_snapshot: dict | None = None,
    fetch_if_none: bool = False,
) -> tuple[dict[str, dict], bool]:
    """解析富途雲端 MCP 脫敏持倉快照，統一港股 4 碼代號並提取有效止蝕／止賺價"""
    snap = futu_snapshot
    if snap is None and fetch_if_none:
        try:
            import futu_mcp_client  # noqa: PLC0415

            snap = futu_mcp_client.fetch_sanitized_portfolio_snapshot()
        except Exception as exc:
            print(f"[WARN] 無法讀取富途雲端 MCP 實單（退回保守提示模式）：{exc}")
            return {}, False
    if not isinstance(snap, dict) or not isinstance(snap.get("holdings"), list):
        return {}, False

    orders_map: dict[str, dict] = {}
    for h in snap.get("holdings") or []:
        if not isinstance(h, dict) or not h.get("ticker"):
            continue
        sym = normalize_ticker_for_yf(str(h["ticker"]))
        sl_prices: list[float] = []
        tp_prices: list[float] = []
        for od in h.get("active_orders") or []:
            if not isinstance(od, dict):
                continue
            if str(od.get("side") or "").upper() != "SELL":
                continue
            otype = str(od.get("order_type") or "").upper()
            if otype in ("STOP", "STOP_LIMIT"):
                raw_px = od.get("aux_price") if od.get("aux_price") is not None else od.get("price")
                if raw_px not in (None, ""):
                    try:
                        sl_prices.append(float(raw_px))
                    except (TypeError, ValueError):
                        pass
            elif otype == "LIMIT":
                raw_px = od.get("price")
                if raw_px not in (None, ""):
                    try:
                        tp_prices.append(float(raw_px))
                    except (TypeError, ValueError):
                        pass
        orders_map[sym] = {
            "ticker": sym,
            "has_sl_order": bool(h.get("has_sl_order")) or bool(sl_prices),
            "has_tp_order": bool(h.get("has_tp_order")) or bool(tp_prices),
            "sl_px": max(sl_prices) if sl_prices else None,
            "tp_px": max(tp_prices) if tp_prices else None,
            "pl_ratio_pct": float(h["pl_ratio_pct"]) if h.get("pl_ratio_pct") is not None else None,
            "cost_price": float(h["cost_price"]) if h.get("cost_price") is not None else None,
            "current_price": float(h["current_price"]) if h.get("current_price") is not None else None,
        }
    return orders_map, bool(orders_map)


def _is_futu_oco_compliant(futu_row: dict | None, dyn_oco: dict | None) -> bool:
    """核實富途實單是否已符合 1B 動態階梯上調（容許 0.5% 碎位誤差，避免誤報改單）"""
    if not isinstance(futu_row, dict) or not isinstance(dyn_oco, dict):
        return False
    if str(dyn_oco.get("direction") or "").upper() != "UP":
        return False
    sl_px = futu_row.get("sl_px")
    tp_px = futu_row.get("tp_px")
    req_sl = float(dyn_oco.get("new_sl") or 0.0)
    req_tp = float(dyn_oco.get("new_tp") or 0.0)
    sl_ok = (sl_px is not None) and (req_sl <= 0 or float(sl_px) >= req_sl * 0.995)
    tp_ok = (tp_px is not None) and (req_tp <= 0 or float(tp_px) >= req_tp * 0.995)
    return bool(sl_ok and tp_ok)


def _parse_digest_candidate_blocks(
    digest_path: str | None = None,
    max_us: int = 4,
    max_hk: int = 2,
) -> tuple[list[str], str]:
    """從權威 ai_digest.txt（第 3 / 4 區）擷取最新港美候選池，杜絕本機過期快取彈出淘汰股"""
    path = digest_path or os.path.join(PROJECT_DIR, "ai_digest.txt")
    if not path or not os.path.exists(path):
        return [], ""
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read()
    except Exception:
        return [], ""

    ts_match = re.search(r"=== STOCK-RADAR AI DIGEST \(([^)]+)\) ===", raw)
    digest_ts = ts_match.group(1).strip() if ts_match else ""

    def _extract_section(header_prefix: str) -> str:
        pat = rf"\[{re.escape(header_prefix)}[^\]]*\]\s*\n(.*?)(?=\n\[[0-9]+\.|\Z)"
        m = re.search(pat, raw, flags=re.DOTALL)
        return m.group(1).strip() if m else ""

    def _parse_entries(sec_text: str, limit: int, mkt_tag: str) -> list[str]:
        if not sec_text or "暫無" in sec_text.splitlines()[0]:
            return []
        entries: list[dict[str, str]] = []
        cur: dict[str, str] | None = None
        for line in sec_text.splitlines():
            s = line.strip()
            if not s:
                continue
            head_m = re.match(r"^\d+\.\s+([A-Za-z0-9._-]+)\(([^)]*)\)\s*\|\s*現價:([^\s|]+)\s*\(([^)]+)\)(.*)$", s)
            if head_m:
                if cur:
                    entries.append(cur)
                cur = {
                    "ticker": head_m.group(1).strip(),
                    "name": head_m.group(2).strip()[:22],
                    "price": head_m.group(3).strip(),
                    "chg": head_m.group(4).strip(),
                    "rest": head_m.group(5).strip(),
                    "details": "",
                }
            elif cur is not None:
                cur["details"] = f"{cur['details']} | {s}" if cur["details"] else s
        if cur:
            entries.append(cur)

        blocks: list[str] = []
        for idx, e in enumerate(entries[:limit], start=1):
            det = e["details"]
            all_txt = f"{e['rest']} | {det}"
            tags: list[str] = []
            rs_m = re.search(r"RS\s*([+\-]?\d+(?:\.\d+)?%)", all_txt)
            if rs_m:
                tags.append(f"RS {rs_m.group(1)}")
            if "VCP波動收縮" in all_txt:
                tags.append("VCP")
            if "RS線近" in all_txt:
                tags.append("RS線近頂")
            if "高層增持" in all_txt:
                tags.append("高層增持")
            dist_m = re.search(r"貼近(?:20日線\([^)]+\)|中軌\([^)]+\))", all_txt)
            if dist_m:
                tags.append(dist_m.group(0))
            tag_line = "｜".join(tags) if tags else mkt_tag

            sl_m = re.search(r"建議OCO止蝕:([0-9.]+\s*\([^)]+\))", det)
            tp_m = re.search(r"初始止賺:([0-9.]+\s*\([^)]+\))", det)
            sz_m = re.search(r"注碼係數:([0-9.]+x)", det)
            plan_parts: list[str] = []
            if sl_m:
                plan_parts.append(f"止蝕 {sl_m.group(1)}")
            if tp_m:
                plan_parts.append(f"止賺 {tp_m.group(1)}")
            if sz_m:
                plan_parts.append(f"注碼 {sz_m.group(1)}")
            warns: list[str] = []
            if "近Call牆" in det:
                cw_m = re.search(r"\[(🧱近Call牆[^]]+)\]", det)
                warns.append(cw_m.group(1) if cw_m else "近Call牆")
            if "高波幅" in det:
                hw_m = re.search(r"\[(⚠️高波幅[^]]+)\]", det)
                warns.append(hw_m.group(1) if hw_m else "高波幅")

            lines_out = [
                f"{idx}. {e['ticker']} ({e['name']})｜現 {e['price']} ({e['chg']})",
                f"   標籤：{tag_line}",
            ]
            if plan_parts:
                plan_str = "｜".join(plan_parts)
                if warns:
                    plan_str += f"｜{'、'.join(warns)}"
                lines_out.append(f"   {plan_str}")
            blocks.append("\n".join(lines_out))
        return blocks

    us_blocks = _parse_entries(_extract_section("3. 美股日線動能領頭羊精選"), max_us, "美股動能領頭羊")
    hk_blocks = _parse_entries(_extract_section("4. 港股日線順勢精選"), max_hk, "港股順勢")
    return us_blocks + hk_blocks, digest_ts


def send_holdings_traffic_light_telegram(
    cache_data: dict,
    force_send: bool = False,
    state_path: str = HOLDINGS_STATE_PATH,
    now_dt: datetime | None = None,
    open_trades: list[dict] | None = None,
    futu_snapshot: dict | None = None,
) -> bool:
    """僅在出現紅/黃燈且狀態與今日上次通知不同（或 force_send=True）時發送 Telegram"""
    ref_dt = now_dt or datetime.now(ZoneInfo("Asia/Hong_Kong"))
    now_hk = ref_dt.strftime("%Y-%m-%d %H:%M HKT")
    today_str = ref_dt.strftime("%Y-%m-%d")

    rows = evaluate_holdings_traffic_light(cache_data, open_trades=open_trades, now_dt=ref_dt)
    has_alert = any(r["light"] in ("RED", "YELLOW") for r in rows)
    if not has_alert and not force_send:
        print("[INFO] 全部持倉為 🟢 綠燈正常狀態，無須發送 Telegram 打擾。")
        return False

    sig = _compute_traffic_signature(rows)
    last_state = {}
    if state_path and os.path.exists(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                last_state = json.load(f)
        except Exception:
            last_state = {}

    already_sent_tg = (
        (not force_send)
        and last_state.get("date") == today_str
        and last_state.get("signature") == sig
    )

    # 選項 A：僅於該市場交易／盤前時段，且「逐隻股票每日去重」確定未曾就該紅燈組合問過 Grok 時，才推送 Grok Webhook
    red_rows = [r for r in rows if r["light"] == "RED"]
    eligible_red_rows = [
        r for r in red_rows if (force_send or _is_ticker_in_active_grok_red_window(r["ticker"], ref_dt))
    ]
    prev_red_map: dict[str, str] = (
        dict(last_state.get("red_grok_tickers") or {})
        if last_state.get("red_grok_date") == today_str
        else {}
    )

    # 紅燈去重採「去數字化單調分級鎖」：每隻持倉每日一般紅燈最多推 1 次，僅於升級至逼近硬止蝕位 (<=2%) 時才允許再推 1 次
    new_red_rows = [
        r for r in eligible_red_rows
        if force_send or _ticker_red_level(r) > _stored_red_level(prev_red_map.get(r["ticker"]))
    ]

    # 動態 OCO 止賺上調／下調自動轉交 Grok（按「股票代號 -> 已通知階段」跨日去重；若富途實單已到位則跳過免打擾）
    futu_map, has_futu = _load_live_futu_orders_map(futu_snapshot, fetch_if_none=False)
    prev_oco_stages = dict(last_state.get("oco_grok_stages") or {})
    new_oco_rows = []
    for r in rows:
        if r.get("needs_grok_oco") and isinstance(r.get("dynamic_oco"), dict):
            if has_futu and _is_futu_oco_compliant(futu_map.get(r["ticker"]), r["dynamic_oco"]):
                continue
            stg = str(r["dynamic_oco"].get("stage") or "")
            if force_send or prev_oco_stages.get(r["ticker"]) != stg:
                new_oco_rows.append(r)

    if already_sent_tg and not new_red_rows and not new_oco_rows:
        print("[INFO] 今日持倉紅黃綠燈狀態無變化且已通知，略過重複發送。")
        return False

    ok = False
    if not already_sent_tg:
        msg = format_holdings_traffic_light_telegram(cache_data, rows, now_hk, now_dt=ref_dt)
        tg_msg = msg
        try:
            from pnl_report import append_local_fee_reminder  # noqa: PLC0415

            tg_msg = append_local_fee_reminder(msg, now_dt=ref_dt)
        except Exception:
            tg_msg = msg
        ok = _post_telegram_message(tg_msg)

    red_sig = ""
    grok_pushed = False
    if eligible_red_rows:
        red_raw = "|".join(f"{r['ticker']}:{','.join(r.get('triggers') or [])}" for r in eligible_red_rows)
        red_sig = hashlib.sha256(red_raw.encode("utf-8")).hexdigest()[:16]
    if new_red_rows:
        from grok_bridge import write_and_sync_live_signals

        red_body = "\n\n".join(
            f"🔴 {r['ticker']}({r['name']}) 現:{r['close']:.2f} ({r['chg_pct']:+.2f}%) 分:{r['total_score']:.1f}/10\n  👉 {r['action']}"
            for r in new_red_rows
        )
        write_and_sync_live_signals("持倉紅燈緊急去留審核", red_body)
        for r in new_red_rows:
            next_lvl = max(_ticker_red_level(r), _stored_red_level(prev_red_map.get(r["ticker"])))
            prev_red_map[r["ticker"]] = "SEVERE_STOP" if next_lvl >= 2 else "RED_BASE"
        grok_pushed = True

    oco_pushed = False
    if new_oco_rows:
        from grok_bridge import write_and_sync_live_signals

        oco_body = "\n\n".join(
            f"{r['badge']} {r['ticker']}({r['name']}) 現:{r['close']:.2f} (帳面 {r['dynamic_oco']['gain_pct']:+.2f}%)\n"
            f"  👉 建議新富途 OCO 止賺：{r['dynamic_oco']['new_tp']:.2f} ｜ 建議新 OCO 止損：{r['dynamic_oco']['new_sl']:.2f}\n"
            f"  👉 觸發原因：{r['action']}"
            for r in new_oco_rows
        )
        write_and_sync_live_signals("持倉動態OCO止賺止損調整審核", oco_body)
        for r in new_oco_rows:
            prev_oco_stages[r["ticker"]] = str(r["dynamic_oco"].get("stage") or "")
        oco_pushed = True

    if (ok or grok_pushed or oco_pushed) and state_path:
        try:
            os.makedirs(os.path.dirname(state_path), exist_ok=True)
            merged = dict(last_state)
            if ok:
                merged.update({"date": today_str, "signature": sig, "updated_at": now_hk})
            if grok_pushed:
                merged.update({
                    "red_grok_date": today_str,
                    "red_grok_sig": red_sig,
                    "red_grok_tickers": prev_red_map,
                })
            if oco_pushed:
                merged["oco_grok_stages"] = prev_oco_stages
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump(merged, f, ensure_ascii=False, indent=2)
        except Exception as exc:
            print(f"[WARN] 寫入持倉警報狀態失敗：{exc}")
    return ok


def refresh_holdings_only_cache() -> dict:
    """極速僅更新現有持倉（MY_HOLDINGS_US + MY_HOLDINGS_HK）與大市基準至 scan_cache.json（約 3–5 秒）"""
    cache_data = ds.load_cache()
    name_cache = cache_data.setdefault("name_cache", {})
    bench_close_map = ds._get_benchmark_close_map(name_cache)

    holdings_by_mkt = [
        ("US", [normalize_ticker_for_yf(t) for t in ds.MY_HOLDINGS_US if str(t).strip()]),
        ("HK", [normalize_ticker_for_yf(t) for t in ds.MY_HOLDINGS_HK if str(t).strip()]),
    ]
    now_hk = datetime.now(ZoneInfo("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M HKT")

    for mkt, syms in holdings_by_mkt:
        bucket = cache_data.setdefault(mkt, {"updated_at": now_hk, "items": [], "all_items": []})
        all_items = list(bucket.get("all_items") or bucket.get("items") or [])
        by_sym = {normalize_ticker_for_yf(x.get("ticker", "")): x for x in all_items if x.get("ticker")}

        for sym in syms:
            disp_name = ds.resolve_stock_name(sym, market=mkt, name_cache=name_cache)
            print(f"[HOLDINGS] 極速巡檢 {sym} ({disp_name})...")
            try:
                res = ds.evaluate_stock(sym, display_name=disp_name, market=mkt, name_cache=name_cache, timeframe="1d")
                if res:
                    ds._attach_trend_rs_vcp(res, mkt, bench_close_map)
                    clean_item = {k: v for k, v in res.items() if k != "df"}
                    by_sym[sym] = clean_item
            except Exception as exc:
                print(f"[WARN] 更新持倉 {sym} 失敗：{exc}")

        merged = list(by_sym.values())
        merged.sort(key=lambda x: (x.get("total_score", 0.0), x.get("macd_score", 0.0)), reverse=True)
        bucket["updated_at"] = now_hk
        bucket["all_items"] = merged
        bucket["items"] = [r for r in merged if float(r.get("total_score") or 0.0) >= ds.MIN_PUBLIC_SCORE]

    ds._update_market_regime_cache(cache_data, bench_close_map)
    ds.save_cache(cache_data)
    return cache_data


def _is_any_market_watch_window(now_dt: datetime) -> bool:
    """判斷是否處於日間／睡前持倉巡檢時段（週一至五 09:30–16:15 或 21:30–23:44 HKT；23:45–05:29 睡眠靜音免打擾）"""
    if now_dt.weekday() >= 5:
        return False
    t = now_dt.time()
    return (dt_time(9, 30) <= t <= dt_time(16, 15)) or (dt_time(21, 30) <= t < dt_time(23, 45))


def is_morning_summary_window(now_dt: datetime) -> bool:
    """判斷是否處於清晨 05:30–06:30 HKT 晨間美股收市總結窗口（週二至週六早上，對應週一至週五美股收市）"""
    if now_dt.weekday() not in (1, 2, 3, 4, 5):
        return False
    t = now_dt.time()
    return dt_time(5, 30) <= t <= dt_time(6, 30)


def fetch_overnight_us_spillover_lines() -> list[str]:
    """
    抓取隔夜美股關鍵跨市場風向籃子收市升跌，並依 857 日（3.5 年）歷史回測規律給出今日港股開市操作提示：
    - 商品定價板塊（石油能源 +1.5% / 黃金有色 +2.0%）：回測唯一具 09:30 開市後盤中順勢延續力（勝率 55.3%~60.4%）
    - 科技／晶片／生科板塊：回測 90%+ 升幅於 09:30 跳空反映，開市追入勝率僅 37.5%~44.3%，宜趁高開鎖利勿追高
    """
    import requests

    baskets = [
        ("石油能源", ["NYSE:XOM", "NYSE:CVX", "NYSE:COP"], 1.5, "commodity", "三桶油(0883/0857)"),
        ("黃金有色", ["NYSE:NEM", "NYSE:FCX"], 2.0, "commodity", "紫金/山東黃金/宏橋"),
        ("電動車", ["NASDAQ:TSLA"], 3.0, "ev", "港股電車(1211/2015/9868)"),
        ("晶片半導體", ["NASDAQ:NVDA", "NASDAQ:AMD", "NASDAQ:AVGO", "NASDAQ:MU"], 2.0, "gap_fade", "中芯/華虹/硬件股"),
        ("大型科網", ["NASDAQ:META", "NASDAQ:AMZN", "NASDAQ:GOOGL", "NASDAQ:MSFT"], 1.5, "gap_fade", "騰訊/阿里/美團/小米"),
        ("生科醫藥", ["NYSE:LLY", "NASDAQ:VRTX", "NASDAQ:REGN", "NASDAQ:AMGN"], 1.2, "gap_fade", "信達/藥明/海吉亞"),
    ]
    all_tv_syms = ["AMEX:SPY"] + [s for _, syms, _, _, _ in baskets for s in syms]
    payload = {
        "symbols": {"tickers": all_tv_syms, "query": {"types": []}},
        "columns": ["name", "close", "change"],
    }
    chg_map: dict[str, float] = {}
    try:
        resp = requests.post(
            "https://scanner.tradingview.com/america/scan",
            json=payload,
            headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"},
            timeout=12,
        )
        resp.raise_for_status()
        for row in resp.json().get("data", []):
            cols = row.get("d", [])
            if len(cols) >= 3 and cols[0] and cols[2] is not None:
                chg_map[str(cols[0]).upper()] = round(float(cols[2]), 2)
    except Exception:
        return ["⚪ 暫未能連線讀取隔夜美股分板塊升跌快照。"]

    if not chg_map:
        return ["⚪ 暫無隔夜美股分板塊收市快照。"]

    lines: list[str] = []
    spy_chg = chg_map.get("SPY")
    if spy_chg is not None:
        if spy_chg >= 1.0:
            lines.append(f"• 美股 SPY {spy_chg:+.2f}%：預告港股早盤高開（857日回測高開後追指數勝率僅 47%，勿用競價盤追高）")
        elif spy_chg <= -1.0:
            lines.append(f"• 美股 SPY {spy_chg:+.2f}%：預告港股早盤低開受壓（留意持倉防守位，低開勿恐慌殺跌）")
        else:
            lines.append(f"• 美股 SPY {spy_chg:+.2f}%：隔夜大市窄幅震盪，港股以個別板塊表現為主")

    for b_name, tv_syms, thresh, kind, hk_peers in baskets:
        vals = [chg_map[s.split(":")[1]] for s in tv_syms if s.split(":")[1] in chg_map]
        if not vals:
            continue
        avg_c = round(sum(vals) / len(vals), 2)
        if kind == "commodity":
            if avg_c >= thresh:
                lines.append(f"• 🟢 {b_name} 隔夜均升 {avg_c:+.2f}%：回測具真盤中延續力(勝率55-60%)，可留意 {hk_peers} 順勢機會")
            elif avg_c <= -thresh:
                lines.append(f"• 🔴 {b_name} 隔夜均跌 {avg_c:+.2f}%：回測港股 {hk_peers} 全日易跟跌，今日宜避開")
        elif kind == "ev":
            if avg_c >= thresh:
                lines.append(f"• 🟡 美股 TSLA {avg_c:+.2f}%：{hk_peers} 早盤偏多（回測開市後勝率 54%，只宜貼均線看）")
        else:
            if avg_c >= thresh:
                lines.append(f"• ⚠️ 美股{b_name} 均升 {avg_c:+.2f}%：{hk_peers} 易高開低走（回測09:30追入勝率僅38-44%），有貨宜趁高開鎖利、切勿開市盲追")
            elif avg_c <= -thresh:
                lines.append(f"• ⚪ 美股{b_name} 均跌 {avg_c:+.2f}%：{hk_peers} 早盤或低開，惟回測低開後多有企穩反彈，持倉守止蝕即可")

    if len(lines) == 1:
        lines.append("• 隔夜美股各主要板塊升跌溫和，無極端跨市場跳空訊號。")
    return lines


def collect_daily_swing_picks(
    cache_data: dict,
    equity_hkd: float,
    cash_hkd: float,
    check_earnings: bool = True,
    now_dt: datetime | None = None,
    max_per_market: int = 1,
) -> tuple[list[dict], list[str]]:
    """從雙軌快取精選新波段標的（預設每市場 1 隻；早報／Grok 排雷模式可取每市場 2 隻共最多 4 隻）"""
    ref_dt = now_dt or datetime.now(ZoneInfo("Asia/Hong_Kong"))
    held_set = {
        normalize_ticker_for_yf(s)
        for s in (ds.MY_HOLDINGS_US + ds.MY_HOLDINGS_HK)
        if str(s).strip()
    }
    us_all = cache_data.get("US", {}).get("all_items") or cache_data.get("US", {}).get("items", [])
    hk_all = cache_data.get("HK", {}).get("all_items") or cache_data.get("HK", {}).get("items", [])
    wk_hk_all = cache_data.get("WEEKLY_HK", {}).get("all_items") or cache_data.get("WEEKLY_HK", {}).get("items", [])

    us_leaders = [
        it for it in us_all
        if not ds._is_excluded_digest_candidate(it, "US", held_set)
        and it.get("trend_ok") is True and it.get("rs_value") is not None and float(it["rs_value"]) > 0
    ]
    us_leaders.sort(
        key=lambda it: (float(it["rs_value"]) + (5.0 if it.get("vcp_tight") else 0.0), float(it.get("total_score") or 0.0)),
        reverse=True,
    )
    hk_picks = [
        it for it in hk_all
        if not ds._is_excluded_digest_candidate(it, "HK", held_set)
        and (float(it.get("total_score") or 0.0) >= 8.0 or bool(it.get("hk_early_breakout")))
    ]
    if not hk_picks:
        hk_picks = [
            it for it in wk_hk_all
            if not ds._is_excluded_digest_candidate(it, "HK", held_set)
            and float(it.get("total_score") or 0.0) >= 8.0
        ]

    us_picks, skipped_notes = _select_us_dual_picks(us_leaders, ref_dt, check_earnings)
    selected: list[dict] = []
    if us_picks:
        us_candidates = sorted(
            us_picks,
            key=lambda tup: (
                1 if is_suspected_buyout_flatline(tup[0])[0] else 0,
                0 if float(tup[0].get("rsi1") or 0.0) < 72.0 else 1,
                0 if "貼中軌" in tup[1] else 1,
            ),
        )
        us_added = 0
        for us_item, us_tag, earn_days in us_candidates:
            if us_added >= max_per_market:
                break
            if is_suspected_buyout_flatline(us_item)[0] and len(us_candidates) > 1:
                continue
            plan = compute_position_plan(us_item, "US", equity_hkd, cash_hkd)
            if plan["ok"]:
                selected.append({"item": us_item, "market": "US", "reason": us_tag, "earnings_days": earn_days, "plan": plan})
                us_added += 1

    if hk_picks:
        hk_added = 0
        for hk_item in hk_picks:
            if hk_added >= max_per_market:
                break
            plan = compute_position_plan(hk_item, "HK", equity_hkd, cash_hkd)
            if plan["ok"]:
                selected.append({"item": hk_item, "market": "HK", "reason": "港股四關轉勢>=8.0", "earnings_days": None, "plan": plan})
                hk_added += 1

    return selected, skipped_notes


def format_daily_picks_telegram(
    cache_data: dict,
    selected: list[dict],
    skipped_notes: list[str],
    now_hk: str,
) -> str:
    """組裝每日雙引擎新波段精選（最多 2 隻）Telegram 落單卡"""
    regime = cache_data.get("market_regime", {})
    us_reg = regime.get("US", "SPY [暫無數據]")
    hk_reg = regime.get("HK", "02800.HK [暫無數據]")
    lines = [
        FREE_PYTHON_RADAR_BANNER,
        f"🎯 【每日雙引擎新波段精選】{now_hk}",
        f"大市：美股 {us_reg}｜港股 {hk_reg}",
        "────────────────────",
    ]
    if not selected:
        lines.append("今日暫無同時符合嚴格門檻且避開財報雷區之新波段標的（現金留力更安全）。")
    else:
        blocks = []
        for entry in selected:
            it = entry["item"]
            mkt = entry["market"]
            plan = entry["plan"]
            sym = normalize_ticker_for_yf(it.get("ticker", ""))
            close_v = float(it.get("close") or 0.0)
            rsi1 = float(it.get("rsi1") or 0.0)
            er_days = entry.get("earnings_days")
            er_txt = f"距財報 {er_days} 日" if er_days is not None else "無財報衝突"
            if plan["entry_mode"].startswith("預埋低吸"):
                action_tag = "⏳ 預埋低吸（勿現價追入）"
                entry_line = f"現價 {close_v:.2f} 偏高，預埋 Limit {plan['entry_px']}｜{plan['qty_label']}"
            elif rsi1 >= 72.0:
                action_tag = f"👀 等回穩（RSI {rsi1:.1f} 偏熱）"
                entry_line = f"參考 Limit {plan['entry_px']}｜{plan['qty_label']}"
            else:
                action_tag = "✅ 貼中軌可考慮部署"
                entry_line = f"Limit {plan['entry_px']}｜{plan['qty_label']}"

            stop_sess = "GTC【嚴禁夜盤】" if mkt == "US" else "GTC正規盤"
            tp_sess = "GTC【必選盤前盤後+夜盤】" if mkt == "US" else "GTC正規盤"
            badge_str = it.get("badge_text") or entry["reason"]
            is_flat, bw_pct = is_suspected_buyout_flatline(it)
            flat_txt = f"｜⚠️疑似併購鎖價(BOLL寬{bw_pct:.1f}%)" if is_flat else ""
            blocks.append(
                f"• {sym}({it.get('name', sym)})｜{action_tag}\n"
                f"  倉位：{plan['risk_tier']}｜{er_txt}｜{badge_str}{flat_txt}\n"
                f"  買入：{entry_line}\n"
                f"  止蝕：Stop-Limit {plan['stop_trigger_px']} / 限價 {plan['stop_limit_px']} (-{plan['stop_pct']}%)｜{stop_sess}\n"
                f"  止賺：參考 Limit {plan['tp_px']} (R:R 1:{plan['rr_est']:.1f})｜{tp_sess}"
            )
        lines.append("\n\n".join(blocks))

    if skipped_notes:
        lines.append("────────────────────")
        lines.append("⚠️ 已自動避開財報雷區：" + "；".join(s.replace("- [已自動避險跳過] ", "") for s in skipped_notes[:3]))
    return "\n".join(lines)


def send_daily_picks_telegram(
    cache_data: dict,
    equity_hkd: float,
    cash_hkd: float,
    check_earnings: bool = True,
    force_send: bool = False,
    state_path: str = HOLDINGS_STATE_PATH,
    now_dt: datetime | None = None,
) -> bool:
    """每日最多推送一次雙引擎新波段精選至 Telegram（依日期與標的組合去重）"""
    ref_dt = now_dt or datetime.now(ZoneInfo("Asia/Hong_Kong"))
    now_hk = ref_dt.strftime("%Y-%m-%d %H:%M HKT")
    today_str = ref_dt.strftime("%Y-%m-%d")

    selected, skipped = collect_daily_swing_picks(
        cache_data,
        equity_hkd=equity_hkd,
        cash_hkd=cash_hkd,
        check_earnings=check_earnings,
        now_dt=ref_dt,
    )
    if not selected and not force_send:
        print("[INFO] 今日暫無符合嚴格條件之新波段精選，略過推播。")
        return False

    sig_raw = "|".join(f"{e['market']}:{normalize_ticker_for_yf(e['item'].get('ticker', ''))}:{e['plan']['entry_px']}" for e in selected)
    picks_sig = hashlib.sha256(sig_raw.encode("utf-8")).hexdigest()[:16] if sig_raw else "NONE"

    last_state = {}
    if state_path and os.path.exists(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                last_state = json.load(f)
        except Exception:
            last_state = {}

    if (not force_send) and last_state.get("picks_date") == today_str and last_state.get("picks_sig") == picks_sig:
        print("[INFO] 今日新波段精選已推播過，略過重複發送。")
        return False

    msg = format_daily_picks_telegram(cache_data, selected, skipped, now_hk)
    tg_msg = msg
    try:
        from pnl_report import append_local_fee_reminder  # noqa: PLC0415

        tg_msg = append_local_fee_reminder(msg, now_dt=ref_dt)
    except Exception:
        tg_msg = msg
    ok = _post_telegram_message(tg_msg)
    if ok:
        from grok_bridge import write_and_sync_live_signals

        write_and_sync_live_signals("每日雙引擎新波段精選", msg)
    if ok and state_path:
        try:
            os.makedirs(os.path.dirname(state_path), exist_ok=True)
            merged = dict(last_state)
            merged.update({"picks_date": today_str, "picks_sig": picks_sig, "picks_updated_at": now_hk})
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump(merged, f, ensure_ascii=False, indent=2)
        except Exception as exc:
            print(f"[WARN] 寫入精選警報狀態失敗：{exc}")
    return ok


def build_morning_summary_telegram(
    cache_data: dict,
    equity_hkd: float,
    cash_hkd: float,
    spillover_lines: list[str] | None = None,
    check_earnings: bool = True,
    now_dt: datetime | None = None,
    futu_snapshot: dict | None = None,
    digest_path: str | None = None,
) -> str:
    """組裝 05:30 HKT 起床專用：隔夜美股啟示 ＋ 富途實單核對清單 ＋ 最新 ai_digest.txt 候選池"""
    ref_dt = now_dt or datetime.now(ZoneInfo("Asia/Hong_Kong"))
    now_hk = ref_dt.strftime("%Y-%m-%d %H:%M HKT")
    spill = spillover_lines if spillover_lines is not None else fetch_overnight_us_spillover_lines()
    rows = evaluate_holdings_traffic_light(cache_data, now_dt=ref_dt)
    futu_map, has_futu = _load_live_futu_orders_map(futu_snapshot, fetch_if_none=False)

    digest_blocks: list[str] = []
    digest_ts = ""
    if digest_path is not None:
        digest_blocks, digest_ts = _parse_digest_candidate_blocks(digest_path=digest_path)

    selected: list[dict] = []
    if not digest_blocks:
        selected, _ = collect_daily_swing_picks(
            cache_data,
            equity_hkd=equity_hkd,
            cash_hkd=cash_hkd,
            check_earnings=check_earnings,
            now_dt=ref_dt,
            max_per_market=2,
        )

    red_n = sum(1 for r in rows if r["light"] == "RED")
    yel_n = sum(1 for r in rows if r["light"] == "YELLOW")
    grn_n = sum(1 for r in rows if r["light"] == "GREEN")

    is_sat_morning = ref_dt.weekday() == 5
    header_title = (
        "🌅 【05:30 週六美股收市總結（週末休市・下週一開市前參考）】"
        if is_sat_morning
        else "🌅 【05:30 晨間美股收市總結 ＆ 今日港美部署早報】"
    )
    lines = [
        FREE_PYTHON_RADAR_BANNER,
        header_title,
        f"🕒 {now_hk}",
        "━━━━━━━━━━━━━━",
        "🌎 【1. 隔夜美股對今日港股啟示（857日回測規律）】",
    ]
    lines.extend(spill)

    try:
        from grok_bridge import load_macro_events_cache

        macro_info = load_macro_events_cache()
        m_alert = macro_info.get("tonight_alert", "").strip()
        m_events = macro_info.get("events") or []
        if m_alert or m_events:
            lines.extend(["", "━━━━━━━━━━━━━━", "📅 【未來 7 日市場大事件 ＆ 波動預警（Grok 閒時雷達）】"])
            if m_alert:
                lines.append(f"⚡ 今晚高波動提醒：{m_alert}")
            for ev in m_events[:3]:
                lines.append(f"• {ev}")
    except Exception:
        pass

    try:
        from daily_review import build_morning_review_brief_lines

        rev_lines = build_morning_review_brief_lines()
        if rev_lines:
            lines.extend(["", "━━━━━━━━━━━━━━"] + rev_lines[1:])
    except Exception:
        pass

    if has_futu:
        must_modify_blocks: list[str] = []
        red_watch_lines: list[str] = []
        red_profit_lock_lines: list[str] = []
        time_review_lines: list[str] = []
        hk_switch_lines: list[str] = []
        ok_locked_tks: list[str] = []
        ok_hold_tks: list[str] = []
        no_tp_fyi: list[str] = []
        us_reg_str = str((cache_data.get("market_regime") or {}).get("US") or "")
        us_is_green = ("偏強" in us_reg_str) or ("STRONG" in us_reg_str.upper())

        for r in rows:
            sym = r["ticker"]
            fr = futu_map.get(sym)
            dyn = r.get("dynamic_oco") if isinstance(r.get("dynamic_oco"), dict) else None
            rpl_info = r.get("red_profit_lock") if isinstance(r.get("red_profit_lock"), dict) else None
            tr_info = r.get("time_review") if isinstance(r.get("time_review"), dict) else None
            rw_info = r.get("hk_runway") if isinstance(r.get("hk_runway"), dict) else None
            if rpl_info:
                sl_cur_rpl = f"{fr['sl_px']:.2f}" if (fr and fr.get("sl_px") is not None) else "未掛"
                red_profit_lock_lines.append(
                    f"• 🛡️ {sym}({r['name']}) 浮盈 {rpl_info['gain_pct']:+.1f}%（現止蝕 {sl_cur_rpl}）｜{rpl_info['note']}"
                )
            if tr_info:
                time_review_lines.append(
                    f"• ⏰ {sym}({r['name']}) 滿 {tr_info['held_trading_days']} 交易日（{tr_info['gain_pct']:+.1f}%）"
                    "｜宜評估落袋或換馬新強股（保留原 OCO，不自動改單）"
                )
            if rw_info and rw_info.get("status") == "HARD_TARGET" and us_is_green:
                hk_switch_lines.append(f"• 🔄 {sym}({r['name']})｜{rw_info['note']}")
            sl_cur = f"{fr['sl_px']:.2f}" if (fr and fr.get("sl_px") is not None) else "未掛"
            tp_cur = f"{fr['tp_px']:.2f}" if (fr and fr.get("tp_px") is not None) else "未掛"

            if fr and not fr.get("has_sl_order"):
                stop_ref = round(r["close"] * 0.92, 2) if r["market"] == "HK" else round(r["close"] * 0.93, 2)
                must_modify_blocks.append(
                    f"📌 {sym}({r['name']})｜🚨 漏掛硬止蝕\n"
                    f"• 止蝕：現 未掛 ➔ 立即補掛 {stop_ref:.2f}（STOP_LIMIT）\n"
                    f"• 依據：硬風控鐵律（100% 持倉必備止蝕）"
                )
            elif dyn and str(dyn.get("direction") or "").upper() == "UP" and fr and not _is_futu_oco_compliant(fr, dyn):
                stg_lbl = "二階鎖利(+8%/+38%)" if dyn.get("stage") == "STEP_UP_L2" else "一階鎖利(+5%/+24%)"
                must_modify_blocks.append(
                    f"📌 {sym}({r['name']})｜🚀 {stg_lbl}\n"
                    f"• 止蝕：現 {sl_cur} ➔ 改 {dyn['new_sl']:.2f}\n"
                    f"• 止賺：現 {tp_cur} ➔ 改 {dyn['new_tp']:.2f}\n"
                    f"• 依據：浮盈 {dyn['gain_pct']:+.1f}% 企穩 20MA（1B 階梯規則）"
                )
            elif r["light"] == "RED":
                red_watch_lines.append(f"• 🔴 {sym}({r['name']}) 現:{r['close']:.2f}｜富途止蝕 {sl_cur} 在位（等 AI 排雷）")
            else:
                if dyn and str(dyn.get("direction") or "").upper() == "UP" and fr and _is_futu_oco_compliant(fr, dyn):
                    ok_locked_tks.append(f"{sym}(+{dyn['gain_pct']:.1f}%)")
                else:
                    ok_hold_tks.append(sym)
                    if fr and (not fr.get("has_tp_order")) and (not r.get("is_etf")):
                        no_tp_fyi.append(sym)

        lines.extend(["", "━━━━━━━━━━━━━━", "🚦 【2. 富途實單核對 ＆ 今日操作清單】"])
        if must_modify_blocks:
            lines.append(f"🔧 今日必須改單（{len(must_modify_blocks)} 隻）：")
            lines.append("\n\n".join(must_modify_blocks))
        else:
            lines.append("✅ 今日 0 隻要改單（全倉止蝕／止賺已按 1B 規則到位）")

        if red_watch_lines:
            lines.append("")
            lines.append(f"🔴 紅燈警戒（只守止蝕・等 AI 新聞排雷｜{len(red_watch_lines)} 隻）：")
            lines.extend(red_watch_lines)

        if red_profit_lock_lines:
            lines.append("")
            lines.append(f"🛡️ 大市紅燈高位鎖半利（E2 實證・不強制全清｜{len(red_profit_lock_lines)} 隻）：")
            lines.extend(red_profit_lock_lines)

        if time_review_lines:
            lines.append("")
            lines.append(f"⏰ 美股滿 {US_TIME_REVIEW_TRADING_DAYS} 交易日到期評估（不改 OCO・按 V2 回測防拖單回吐｜{len(time_review_lines)} 隻）：")
            lines.extend(time_review_lines)

        if hk_switch_lines:
            lines.append("")
            lines.append(f"🔄 港股難達 +15% ➔ 可評估轉移美股（雙條件成立・美股偏強・不改 OCO｜{len(hk_switch_lines)} 隻）：")
            lines.extend(hk_switch_lines)

        ok_total = len(ok_locked_tks) + len(ok_hold_tks)
        if ok_total > 0:
            lines.append("")
            lines.append(f"✅ 已到位免改（{ok_total} 隻）：")
            if ok_locked_tks:
                lines.append("• 已鎖利(+5%/+24%)：" + "、".join(ok_locked_tks))
            if ok_hold_tks:
                lines.append("• 止蝕在位續抱：" + "、".join(ok_hold_tks))
            if no_tp_fyi:
                lines.append("• 備註：未掛止賺單（已有止蝕）：" + "、".join(no_tp_fyi))
    else:
        lines.extend([
            "",
            "━━━━━━━━━━━━━━",
            f"🚦 【2. 現有持倉收市狀態（🔴{red_n} 警戒｜🟡{yel_n} 留意｜🟢{grn_n} 正常）】",
        ])
        h_blocks = [
            f"{r['badge']} {r['ticker']}({r['name']}) 現:{r['close']:.2f} ({r['chg_pct']:+.2f}%)\n  👉 {r['action']}"
            for r in rows
        ]
        lines.append("\n\n".join(h_blocks) if h_blocks else "暫無持倉資料")

    sec3_title = (
        f"🎯 【3. 今日港美候選池（同步最新掃描 {digest_ts}）】"
        if digest_blocks and digest_ts
        else "🎯 【3. 今日港美候選池（Top 3–4 隻供排雷／汰弱留強）】"
    )
    lines.extend(["", "━━━━━━━━━━━━━━", sec3_title])
    if digest_blocks:
        lines.append("\n\n".join(digest_blocks))
    elif not selected:
        lines.append("今日暫無新增達標波段候選，以管理現有持倉為主。")
    else:
        p_blocks = []
        for idx, entry in enumerate(selected, start=1):
            it = entry["item"]
            plan = entry["plan"]
            sym = normalize_ticker_for_yf(it.get("ticker", ""))
            p_blocks.append(
                f"{idx}. {sym} ({it.get('name', sym)})｜現 {it.get('close')}\n"
                f"   {entry['reason']}｜參考入市 {plan['entry_px']} ({plan['entry_mode']})｜止蝕 {plan['stop_trigger_px']}｜目標 {plan['tp_px']}"
            )
        lines.append("\n\n".join(p_blocks))

    return "\n".join(lines)


def send_morning_summary_telegram(
    cache_data: dict,
    equity_hkd: float,
    cash_hkd: float,
    force_send: bool = False,
    state_path: str = HOLDINGS_STATE_PATH,
    now_dt: datetime | None = None,
    spillover_lines: list[str] | None = None,
    check_earnings: bool = True,
    futu_snapshot: dict | None = None,
    digest_path: str | None = None,
) -> bool:
    """每日清晨最多發送一次 05:30 晨間總結至 Telegram，直連富途 MCP 核單並同步最新 ai_digest.txt"""
    from grok_bridge import write_and_sync_live_signals

    ref_dt = now_dt or datetime.now(ZoneInfo("Asia/Hong_Kong"))
    today_str = ref_dt.strftime("%Y-%m-%d")

    last_state = {}
    if state_path and os.path.exists(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                last_state = json.load(f)
        except Exception:
            last_state = {}

    if (not force_send) and last_state.get("morning_date") == today_str:
        return False

    live_snap = futu_snapshot
    if live_snap is None:
        try:
            import futu_mcp_client  # noqa: PLC0415

            live_snap = futu_mcp_client.fetch_sanitized_portfolio_snapshot()
        except Exception as exc:
            print(f"[WARN] 早報暫未連上富途雲端 MCP（退回保守提示模式）：{exc}")
            live_snap = None

    eff_digest = digest_path or os.path.join(PROJECT_DIR, "ai_digest.txt")
    msg = build_morning_summary_telegram(
        cache_data,
        equity_hkd=equity_hkd,
        cash_hkd=cash_hkd,
        spillover_lines=spillover_lines,
        check_earnings=check_earnings,
        now_dt=ref_dt,
        futu_snapshot=live_snap,
        digest_path=eff_digest,
    )
    tg_msg = msg
    try:
        from pnl_report import append_local_fee_reminder  # noqa: PLC0415

        tg_msg = append_local_fee_reminder(msg, now_dt=ref_dt)
    except Exception:
        tg_msg = msg
    ok = _post_telegram_message(tg_msg)
    if ok:
        write_and_sync_live_signals("05:30 晨間美股收市總結與今日候選早報", msg)
        if state_path:
            try:
                os.makedirs(os.path.dirname(state_path), exist_ok=True)
                merged = dict(last_state)
                merged["morning_date"] = today_str
                with open(state_path, "w", encoding="utf-8") as f:
                    json.dump(merged, f, ensure_ascii=False, indent=2)
            except Exception:
                pass
    return ok


def is_suspected_buyout_flatline(item: dict) -> tuple[bool, float]:
    """偵測布林通道異常極窄（< 3.0%）或近 14 日 ATR 波幅極低（< 0.8%），常見於現金收購鎖價（假 VCP）"""
    b_mid = float(item.get("boll_mid") or 0.0)
    b_up = float(item.get("boll_up") or 0.0)
    b_low = float(item.get("boll_low") or 0.0)
    if b_mid > 0 and b_up > b_low > 0:
        bw_pct = (b_up - b_low) / b_mid * 100.0
        if bw_pct < 3.0:
            return True, round(bw_pct, 1)
    atr_pct = item.get("atr14_pct")
    if atr_pct is None:
        atr_pct = estimate_atr14_pct_from_chart_bars(item.get("chart_bars"))
    try:
        if atr_pct is not None and 0.0 < float(atr_pct) < 0.8:
            return True, round(float(atr_pct), 2)
    except (TypeError, ValueError):
        pass
    return False, 0.0


def _select_us_dual_picks(
    us_leaders: list[dict],
    now_dt: datetime,
    check_earnings: bool,
) -> tuple[list[tuple[dict, str, int | None]], list[str]]:
    """美股挑選最多 2 隻安全標的（自動跳過 <=7 日財報雷區）：1) 貼中軌可即時部署；2) 最強 RS63 低吸"""
    skipped_notes: list[str] = []
    earnings_cache: dict[str, int | None] = {}

    def _get_days(it: dict) -> int | None:
        sym = normalize_ticker_for_yf(it.get("ticker", ""))
        if not check_earnings:
            return None
        if sym not in earnings_cache:
            earnings_cache[sym] = fetch_upcoming_earnings_days(sym, now_dt)
        return earnings_cache[sym]

    def _is_earnings_risky(it: dict) -> bool:
        days = _get_days(it)
        if days is not None and 0 <= days <= EARNINGS_SKIP_DAYS:
            sym = normalize_ticker_for_yf(it.get("ticker", ""))
            skipped_notes.append(f"- [已自動避險跳過] {sym}({it.get('name', sym)})：距財報僅 {days} 日（避免績前跳空風險）")
            return True
        return False

    near_mid_pool = []
    for it in us_leaders:
        close_v = float(it.get("close") or 0.0)
        boll_mid = float(it.get("boll_mid") or 0.0)
        if close_v > 0 and boll_mid > 0 and -0.02 <= (close_v - boll_mid) / boll_mid <= 0.05:
            near_mid_pool.append(it)
    near_mid_pool.sort(
        key=lambda it: (
            0 if is_suspected_buyout_flatline(it)[0] else 1,
            1 if it.get("vcp_tight") else 0,
            float(it.get("rs_value") or 0.0),
        ),
        reverse=True,
    )

    picks: list[tuple[dict, str, int | None]] = []
    picked_syms: set[str] = set()
    checked_risky: set[str] = set()
    has_non_flat_near = any(not is_suspected_buyout_flatline(x)[0] for x in near_mid_pool)

    for it in near_mid_pool:
        if len(picks) >= 2:
            break
        if has_non_flat_near and is_suspected_buyout_flatline(it)[0] and len(picks) >= 1:
            continue
        sym = normalize_ticker_for_yf(it.get("ticker", ""))
        if _is_earnings_risky(it):
            checked_risky.add(sym)
            continue
        picked_syms.add(sym)
        picks.append((it, "貼中軌可部署", _get_days(it)))

    if len(picks) < 2:
        for it in us_leaders:
            sym = normalize_ticker_for_yf(it.get("ticker", ""))
            if sym in picked_syms or sym in checked_risky:
                continue
            if _is_earnings_risky(it):
                checked_risky.add(sym)
                continue
            picks.append((it, "最強RS63龍頭", _get_days(it)))
            break
    return picks, skipped_notes


def _format_buy_card(
    item: dict,
    mkt: str,
    reason_tag: str,
    equity_hkd: float,
    cash_hkd: float,
    earnings_days: int | None = None,
) -> str:
    """產出直接、不易誤解的買入／低吸／觀察行動卡"""
    sym = normalize_ticker_for_yf(item.get("ticker", ""))
    close_v = float(item.get("close") or 0.0)
    plan = compute_position_plan(item, mkt, equity_hkd, cash_hkd)
    if not plan["ok"]:
        return f"- {sym}({item.get('name', sym)})：{plan['reason']}"

    notes = []
    if earnings_days is not None and 0 <= earnings_days <= 14:
        notes.append(f"⚠️距財報僅{earnings_days}日")
    elif earnings_days is not None:
        notes.append(f"距財報{earnings_days}日")
    rsi1 = float(item.get("rsi1") or 0.0)
    if rsi1 >= 72.0:
        notes.append(f"⚠️RSI偏高({rsi1:.1f})")
    is_flat, bw_pct = is_suspected_buyout_flatline(item)
    if is_flat:
        notes.append(f"⚠️疑似併購鎖價(BOLL寬{bw_pct:.1f}%<3%，須查有否收購封頂)")
    note_str = f"（{'｜'.join(notes)}）" if notes else ""

    if plan["entry_mode"].startswith("預埋低吸"):
        action_label = "[預埋低吸掛單｜勿現價追入]"
        price_line = f"現價 {close_v:.2f} 偏高，只預埋限價 Limit {plan['entry_px']}（等回落先買，未到價唔買）｜{plan['qty_label']}"
    elif rsi1 >= 72.0:
        action_label = "[觀察等回調｜短線過熱勿急買]"
        price_line = f"現價 {close_v:.2f} 雖貼中軌但短線過熱，建議等回穩先落單｜參考 Limit {plan['entry_px']}｜{plan['qty_label']}"
    else:
        action_label = "[可部署限價買入]"
        price_line = f"現價 {close_v:.2f} 貼近中軌，可考慮掛限價單 Limit {plan['entry_px']}｜{plan['qty_label']}"

    buy_session = "勾選盤前盤後（低吸可加夜盤）" if mkt == "US" else "正規盤（嚴禁競價單 AO/ALO）"
    return (
        f"- **動作與標的**：{action_label} 波段 {sym}({item.get('name', sym)})｜{plan['risk_tier']}{note_str}\n"
        f"- **數量與價位**：{price_line}\n"
        f"- **時段與效期**：GTC｜{buy_session}\n"
        f"- **止蝕／止賺配套及理由**：止蝕 Stop-Limit {plan['stop_trigger_px']} / 限價 {plan['stop_limit_px']} (-{plan['stop_pct']}%)｜"
        f"目標止賺 {plan['tp_px']} (R:R 1:{plan['rr_est']:.1f})｜{reason_tag} {item.get('badge_text') or ''}"
    )


def build_local_brief(
    cache_data: dict,
    equity_hkd: float,
    cash_hkd: float,
    check_earnings: bool = True,
) -> str:
    """根據 scan_cache.json 生成與 Grok 第 8 條同格式的極簡富途行動報告（0 LLM Token）"""
    now_dt = datetime.now(ZoneInfo("Asia/Hong_Kong"))
    now_hk = now_dt.strftime("%Y-%m-%d %H:%M HKT")
    regime = cache_data.get("market_regime", {})
    us_reg = regime.get("US", "SPY [暫無數據]")
    hk_reg = regime.get("HK", "02800.HK [暫無數據]")

    held_set = {
        normalize_ticker_for_yf(s)
        for s in (ds.MY_HOLDINGS_US + ds.MY_HOLDINGS_HK)
        if str(s).strip()
    }

    us_all = cache_data.get("US", {}).get("all_items") or cache_data.get("US", {}).get("items", [])
    hk_all = cache_data.get("HK", {}).get("all_items") or cache_data.get("HK", {}).get("items", [])
    wk_hk_all = cache_data.get("WEEKLY_HK", {}).get("all_items") or cache_data.get("WEEKLY_HK", {}).get("items", [])

    # 第一區：持倉巡檢警報（區分核心 ETF、跌穿中軌但 Trend 仍在、與真正觸及止盈）
    daily_map = {normalize_ticker_for_yf(x.get("ticker", "")): x for x in (us_all + hk_all) if x.get("ticker")}
    alerts: list[str] = []
    holding_cards: list[str] = []
    for sym in sorted(held_set):
        it = daily_map.get(sym)
        if not it:
            alerts.append(f"- {sym}：快取暫無日線數據（建議跑 --refresh 更新）")
            continue
        mkt = "HK" if sym.endswith(".HK") else "US"
        triggers = ds._evaluate_holding_triggers(it, mkt, "日線 1D")
        if not triggers:
            continue

        etf_tag = " [核心ETF不推止賺]" if sym in CORE_ETF_TICKERS else ""
        alerts.append(f"- {sym}({it.get('name', sym)}) 現價:{it.get('close')} | 觸發：{'、'.join(triggers)}{etf_tag}")
        if sym in CORE_ETF_TICKERS:
            continue

        r1 = float(it.get("res1_price") or 0.0)
        s1 = float(it.get("sup1_price") or 0.0)
        stop_ref = round(max(s1 * 0.97, float(it.get("close") or 0) * 0.92), 2) if mkt == "HK" else round(s1 * 0.97, 2)
        below_mid = any("跌穿中軌" in t for t in triggers)
        stop_session = "嚴禁勾選夜盤（正規盤為主）" if mkt == "US" else "正規盤"

        if below_mid:
            if it.get("trend_ok"):
                holding_cards.append(
                    f"- **動作與標的**：[觀察防守｜暫唔使郁] 波段 {sym}({it.get('name', sym)})\n"
                    f"- **數量與價位**：暫時唔使買賣｜只核對富途有冇掛好止蝕 Stop-Limit {stop_ref:.2f}（收復中軌 {r1:.2f} 再看）\n"
                    f"- **時段與效期**：GTC｜{stop_session}\n"
                    f"- **止蝕／止賺配套及理由**：大趨勢 Trend+RS 仍在，只屬短期回踩中軌下方"
                )
            elif float(it.get("total_score") or 0.0) <= 5.0:
                holding_cards.append(
                    f"- **動作與標的**：[轉弱警戒｜核對止蝕] 波段 {sym}({it.get('name', sym)})\n"
                    f"- **數量與價位**：檢查止蝕單 Stop-Limit {stop_ref:.2f}（若走勢繼續轉弱，可考慮賣弱換強）\n"
                    f"- **時段與效期**：GTC｜{stop_session}\n"
                    f"- **止蝕／止賺配套及理由**：防守1 {s1:.2f}｜{'、'.join(triggers)}"
                )
        elif any("阻力1" in t or "超買" in t or "頂背離" in t for t in triggers):
            tp_session = "必須勾選盤前盤後 + 夜盤（止蝕單嚴禁勾選美股夜盤）" if mkt == "US" else "正規盤"
            holding_cards.append(
                f"- **動作與標的**：[考慮掛止賺／上移止蝕] 波段 {sym}({it.get('name', sym)})\n"
                f"- **數量與價位**：逼近阻力位，可先掛限價單 Limit {r1:.2f} 止賺 1/3–1/2（或上調止蝕至 {stop_ref:.2f}）\n"
                f"- **時段與效期**：GTC｜{tp_session}\n"
                f"- **止蝕／止賺配套及理由**：防守1 {s1:.2f}｜{'、'.join(triggers)}"
            )

    # 第二區：美股 (貼中軌即時部署 + 最強RS63低吸) ＋ 港股 (更新版四關 >= 8.0)
    us_leaders = [
        it for it in us_all
        if not ds._is_excluded_digest_candidate(it, "US", held_set)
        and it.get("trend_ok") is True and it.get("rs_value") is not None and float(it["rs_value"]) > 0
    ]
    us_leaders.sort(
        key=lambda it: (float(it["rs_value"]) + (5.0 if it.get("vcp_tight") else 0.0), float(it.get("total_score") or 0.0)),
        reverse=True,
    )
    hk_picks = [
        it for it in hk_all
        if not ds._is_excluded_digest_candidate(it, "HK", held_set)
        and (float(it.get("total_score") or 0.0) >= 8.0 or bool(it.get("hk_early_breakout")))
    ]
    if not hk_picks:
        hk_picks = [
            it for it in wk_hk_all
            if not ds._is_excluded_digest_candidate(it, "HK", held_set)
            and float(it.get("total_score") or 0.0) >= 8.0
        ]

    buy_cards: list[str] = []
    us_picks, skipped_notes = _select_us_dual_picks(us_leaders, now_dt, check_earnings)
    alerts.extend(skipped_notes)
    for us_item, us_tag, earn_days in us_picks:
        buy_cards.append(_format_buy_card(us_item, "US", us_tag, equity_hkd, cash_hkd, earnings_days=earn_days))
    if hk_picks:
        buy_cards.append(_format_buy_card(hk_picks[0], "HK", "港股更新版四關強勢", equity_hkd, cash_hkd, earnings_days=None))

    out = [
        f"=== STOCK-RADAR 本機行動報告 ({now_hk}) ===",
        f"資金設定：總資產 HK${equity_hkd:,.0f}｜可用現金 HK${cash_hkd:,.0f}｜現金比率 {cash_hkd / max(equity_hkd, 1) * 100:.1f}%",
        "",
        "【第一區：大市定調與持倉警報】",
        f"大市狀態：美股 {us_reg}｜港股 {hk_reg}",
    ]
    out.extend(alerts or ["全部持倉掛單與趨勢正常（或尚待重新整理快取）。"])
    out.extend(["", "【第二區：今日富途落單行動卡】"])
    out.extend(holding_cards)
    out.extend(buy_cards or ["今日無新增符合條件之開倉標的。"])
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stock-Radar 本機零 Token 實戰顧問")
    parser.add_argument("--equity", type=float, default=None, help="總資產 (HKD，未指定時自動讀取本機 portfolio_state.json)")
    parser.add_argument("--cash", type=float, default=None, help="可用現金 (HKD，未指定時自動讀取本機 portfolio_state.json)")
    parser.add_argument("--refresh", action="store_true", help="先執行 daily_scanner --force --market ALL 更新全市場快取")
    parser.add_argument("--holdings-only", action="store_true", help="僅極速更新現有持倉與大市基準（約 3–5 秒）")
    parser.add_argument("--telegram", action="store_true", help="當持倉出現 🔴 紅燈／🟡 黃燈變化時自動推播 Telegram")
    parser.add_argument("--send-picks", action="store_true", help="連同現有快取內「每日雙引擎新波段精選（最多1-2隻）」一併推播至 Telegram")
    parser.add_argument("--force-telegram", action="store_true", help="強制發送持倉紅黃綠燈總覽與新波段精選至 Telegram（忽略去重）")
    parser.add_argument("--watch", action="store_true", help="啟動背景持倉紅黃綠燈定時巡檢（於交易時段自動刷新並去重推播）")
    parser.add_argument("--morning", action="store_true", help="立即產生並推播一次 05:30 晨間美股收市總結與港美部署早報")
    parser.add_argument("--interval", type=int, default=1800, help="--watch 巡檢間隔秒數（預設 1800 秒 / 30 分鐘）")
    parser.add_argument("--no-earnings", action="store_true", help="略過 yfinance 美股財報日查詢")
    args = parser.parse_args(argv)

    from grok_bridge import load_portfolio_state, poll_remote_futu_sync_url, poll_telegram_for_futu_sync, upload_file_to_github_api

    p_state = load_portfolio_state(default_equity_hkd=400_000.0, default_cash_hkd=220_000.0)
    eff_equity = float(args.equity if args.equity is not None else (p_state.get("equity_hkd") or 400_000.0))
    eff_cash = float(args.cash if args.cash is not None else (p_state.get("cash_hkd") or 220_000.0))

    if args.morning:
        cache_data = refresh_holdings_only_cache() if args.holdings_only else ds.load_cache()
        send_morning_summary_telegram(
            cache_data,
            equity_hkd=eff_equity,
            cash_hkd=eff_cash,
            force_send=True,
            check_earnings=not args.no_earnings,
        )
        return 0

    if args.watch:
        print(
            f"[WATCH] 啟動全自動作息巡檢（00:00–05:29 靜音免打擾 ｜ 05:30 晨間總結早報 ｜ "
            f"09:30–16:15 & 21:30–23:45 持倉紅黃綠燈＋自動接收 TG FUTU_SYNC；Ctrl+C 停止）"
        )
        while True:
            now_dt = datetime.now(ZoneInfo("Asia/Hong_Kong"))
            now_hk = now_dt.strftime("%Y-%m-%d %H:%M HKT")
            try:
                import importlib
                from grok_bridge import poll_remote_grok_decisions

                poll_remote_grok_decisions()
                poll_remote_futu_sync_url()
                poll_telegram_for_futu_sync()
                # 熱重載 daily_scanner，確保長開黑框視窗即時生效最新持倉名單（不會再報已平倉舊股如 VRSK）
                importlib.reload(ds)
                p_state = load_portfolio_state(default_equity_hkd=400_000.0, default_cash_hkd=220_000.0)
                eff_equity = float(args.equity if args.equity is not None else (p_state.get("equity_hkd") or 400_000.0))
                eff_cash = float(args.cash if args.cash is not None else (p_state.get("cash_hkd") or 220_000.0))
            except Exception:
                pass

            if is_morning_summary_window(now_dt):
                try:
                    cache_data = refresh_holdings_only_cache()
                    if send_morning_summary_telegram(
                        cache_data,
                        equity_hkd=eff_equity,
                        cash_hkd=eff_cash,
                        force_send=False,
                        now_dt=now_dt,
                        check_earnings=not args.no_earnings,
                    ):
                        for fn in ("ai_digest.txt", "index.html"):
                            fp = os.path.join(PROJECT_DIR, fn)
                            if os.path.exists(fp):
                                upload_file_to_github_api(fp, fn)
                except Exception as exc:
                    print(f"[{now_hk}] [WARN] 05:30 晨間早報異常：{exc}")
            elif _is_any_market_watch_window(now_dt):
                try:
                    from grok_bridge import poll_and_push_hk_daytime_picks

                    cache_data = refresh_holdings_only_cache()
                    _live_snap = None
                    try:
                        import futu_mcp_client  # noqa: PLC0415

                        _live_snap = futu_mcp_client.fetch_sanitized_portfolio_snapshot()
                    except Exception:
                        _live_snap = None
                    send_holdings_traffic_light_telegram(
                        cache_data, force_send=False, now_dt=now_dt, futu_snapshot=_live_snap
                    )
                    poll_and_push_hk_daytime_picks(now_dt=now_dt)
                except Exception as exc:
                    print(f"[{now_hk}] [WARN] 持倉巡檢異常：{exc}")
            else:
                print(f"[{now_hk}] 睡眠靜音或休市待命時段（00:00-05:29 靜音），休眠 {args.interval}s...")
            time.sleep(max(60, args.interval))

    if args.refresh:
        ds.main(["--force", "--market", "ALL", "--timeframe", "1d"])
        cache_data = ds.load_cache()
    elif args.holdings_only:
        cache_data = refresh_holdings_only_cache()
    else:
        cache_data = ds.load_cache()

    traffic_rows = evaluate_holdings_traffic_light(cache_data)
    brief = build_local_brief(
        cache_data,
        equity_hkd=eff_equity,
        cash_hkd=eff_cash,
        check_earnings=not args.no_earnings,
    )
    tl_header = ["", "【持倉紅黃綠燈總覽】"] + [
        f"- {r['badge']} {r['ticker']}({r['name']}) 現:{r['close']:.2f} ({r['chg_pct']:+.2f}%) 分:{r['total_score']:.1f}/10｜{r['action']}"
        for r in traffic_rows
    ]
    full_brief = brief + "\n".join(tl_header) + "\n"
    print(full_brief)
    with open(LOCAL_BRIEF_PATH, "w", encoding="utf-8") as f:
        f.write(full_brief)
    print(f"[OK] 已儲存至 {LOCAL_BRIEF_PATH}")

    if args.telegram or args.force_telegram or args.send_picks:
        send_holdings_traffic_light_telegram(cache_data, force_send=args.force_telegram)
        if args.refresh or args.force_telegram or args.send_picks:
            send_daily_picks_telegram(
                cache_data,
                equity_hkd=eff_equity,
                cash_hkd=eff_cash,
                check_earnings=not args.no_earnings,
                force_send=args.force_telegram,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
