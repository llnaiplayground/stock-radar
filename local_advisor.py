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
import sys
import time
from datetime import datetime, time as dt_time
from zoneinfo import ZoneInfo

import yfinance as yf

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

import daily_scanner as ds  # noqa: E402
from analyzer import compute_reward_risk_ratio, normalize_ticker_for_yf  # noqa: E402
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
EARNINGS_SKIP_DAYS = 7
CORE_ETF_TICKERS = frozenset({"2800.HK", "QQQ", "SPY", "SOXX", "CIBR", "SGOV"})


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

    # 止蝕價：技術支持下方 3%（港股另受 -8% 硬上限約束）
    tech_stop = round(sup1_v * 0.97, 2) if sup1_v > 0 else round(entry_px * 0.92, 2)
    if market == "HK":
        hard_stop = round(entry_px * 0.92, 2)
        stop_px = max(tech_stop, hard_stop) if tech_stop < entry_px else hard_stop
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
    }


def evaluate_holdings_traffic_light(cache_data: dict) -> list[dict]:
    """對現有港美股持倉進行紅黃綠燈主動巡檢，直接產出操作提示與富途止蝕/止賺參考價"""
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

        if is_etf:
            if below_mid and total_score <= 4.0:
                light, badge = "YELLOW", "🟡 ETF偏弱"
                action = f"核心ETF跌穿中軌 ({total_score:.1f}/10)，留意大市倉位；防守1 {s1:.2f}"
            else:
                light, badge = "GREEN", "🟢 正常續抱"
                action = f"核心ETF不推主動止賺（防守1 {s1:.2f}）"
        elif (s1 > 0 and close_v < s1) or (stop_dist_pct <= 2.0) or (below_mid and not trend_ok and total_score <= 5.0):
            light, badge = "RED", "🔴 紅燈警戒"
            why = "已破防守1" if (s1 > 0 and close_v < s1) else (f"距止蝕位僅 {stop_dist_pct:.1f}%" if stop_dist_pct <= 2.0 else "跌穿中軌且評分轉弱")
            action = f"{why}！即查 Stop-Limit 觸發 {stop_ref:.2f} / 限價 {stop_limit_ref:.2f}（{stop_session}）或考慮賣弱換強"
        elif below_mid and trend_ok:
            light, badge = "YELLOW", "🟡 黃燈回踩觀察"
            action = f"短線回踩20日線但 Trend+RS 仍在：暫唔使賣，只核對止蝕 Stop-Limit {stop_ref:.2f}（收復中軌 {r1:.2f} 再看｜{stop_session}）"
        elif any(("阻力1" in t or "超買" in t or "頂背離" in t or "縮量" in t) for t in triggers):
            light, badge = "YELLOW", "🟡 黃燈止賺/上移"
            action = f"接近阻力或超買：可掛 Limit {r1:.2f} 止賺 1/3–1/2（{tp_session}），或上移 Stop-Limit 至 {stop_ref:.2f}"
        elif triggers:
            light, badge = "YELLOW", "🟡 黃燈轉弱留意"
            action = f"觸發 {'、'.join(triggers)}：核對 Stop-Limit {stop_ref:.2f}（{stop_session}）"
        else:
            light, badge = "GREEN", "🟢 綠燈續抱"
            dist_txt = f"距防守1 {abs(sup1_pct):.1f}%" if s1 > 0 else "趨勢正常"
            action = f"走勢健康暫無須操作（{dist_txt}，防守1 {s1:.2f}）"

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
        })

    order = {"RED": 0, "YELLOW": 1, "GRAY": 2, "GREEN": 3}
    results.sort(key=lambda r: (order.get(r["light"], 9), r["ticker"]))
    return results


def format_holdings_traffic_light_telegram(cache_data: dict, rows: list[dict], now_hk: str) -> str:
    """組裝精簡持倉紅黃綠燈 Telegram 快訊（每隻持倉之間以空行分隔，綠燈亦顯示完整漲跌、評分與防守位）"""
    regime = cache_data.get("market_regime", {})
    us_reg = regime.get("US", "SPY [暫無數據]")
    hk_reg = regime.get("HK", "02800.HK [暫無數據]")
    red_count = sum(1 for r in rows if r["light"] == "RED")
    yellow_count = sum(1 for r in rows if r["light"] == "YELLOW")
    green_count = sum(1 for r in rows if r["light"] == "GREEN")

    lines = [
        f"🚦 【持倉紅黃綠燈巡檢】{now_hk}",
        f"大市：美股 {us_reg}｜港股 {hk_reg}",
        f"狀態：🔴 {red_count} 警戒｜🟡 {yellow_count} 留意｜🟢 {green_count} 正常",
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


def _compute_traffic_signature(rows: list[dict]) -> str:
    relevant = [
        f"{r['ticker']}:{r['light']}:{','.join(r.get('triggers') or [])}"
        for r in rows
        if r["light"] in ("RED", "YELLOW")
    ]
    raw = "|".join(relevant)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16] if raw else ""


def send_holdings_traffic_light_telegram(
    cache_data: dict,
    force_send: bool = False,
    state_path: str = HOLDINGS_STATE_PATH,
    now_dt: datetime | None = None,
) -> bool:
    """僅在出現紅/黃燈且狀態與今日上次通知不同（或 force_send=True）時發送 Telegram"""
    ref_dt = now_dt or datetime.now(ZoneInfo("Asia/Hong_Kong"))
    now_hk = ref_dt.strftime("%Y-%m-%d %H:%M HKT")
    today_str = ref_dt.strftime("%Y-%m-%d")

    rows = evaluate_holdings_traffic_light(cache_data)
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

    if (not force_send) and last_state.get("date") == today_str and last_state.get("signature") == sig:
        print("[INFO] 今日持倉紅黃綠燈狀態無變化且已通知，略過重複發送。")
        return False

    msg = format_holdings_traffic_light_telegram(cache_data, rows, now_hk)
    ok = _post_telegram_message(msg)
    if ok and state_path:
        try:
            os.makedirs(os.path.dirname(state_path), exist_ok=True)
            merged = dict(last_state)
            merged.update({"date": today_str, "signature": sig, "updated_at": now_hk})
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
    """判斷是否處於港股或美股交易／收盤巡檢時段（週一至週五 09:30–16:15 或 21:30–05:15 HKT）"""
    if now_dt.weekday() >= 5:
        return False
    t = now_dt.time()
    return (dt_time(9, 30) <= t <= dt_time(16, 15)) or (t >= dt_time(21, 30)) or (t <= dt_time(5, 15))


def collect_daily_swing_picks(
    cache_data: dict,
    equity_hkd: float,
    cash_hkd: float,
    check_earnings: bool = True,
    now_dt: datetime | None = None,
) -> tuple[list[dict], list[str]]:
    """從雙軌快取精選最多 2 隻新波段標的（美股 RS63+VCP 最多 1 隻 ＋ 港股不封頂四關>=8.0 最多 1 隻）"""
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
        and float(it.get("total_score") or 0.0) >= 8.0
    ]
    if not hk_picks:
        hk_picks = [
            it for it in wk_hk_all
            if not ds._is_excluded_digest_candidate(it, "HK", held_set)
            and float(it.get("total_score") or 0.0) >= 8.0
        ]

    us_picks, skipped_notes = _select_us_dual_picks(us_leaders, ref_dt, check_earnings)
    # 每個市場取最優 1 隻（合計最多 2 隻，優先選非 RSI 過熱、貼近中軌標的）
    selected: list[dict] = []
    if us_picks:
        us_candidates = sorted(
            us_picks,
            key=lambda tup: (
                0 if float(tup[0].get("rsi1") or 0.0) < 72.0 else 1,
                0 if "貼中軌" in tup[1] else 1,
            ),
        )
        us_item, us_tag, earn_days = us_candidates[0]
        plan = compute_position_plan(us_item, "US", equity_hkd, cash_hkd)
        if plan["ok"]:
            selected.append({"item": us_item, "market": "US", "reason": us_tag, "earnings_days": earn_days, "plan": plan})

    if hk_picks:
        hk_item = hk_picks[0]
        plan = compute_position_plan(hk_item, "HK", equity_hkd, cash_hkd)
        if plan["ok"]:
            selected.append({"item": hk_item, "market": "HK", "reason": "港股四關轉勢>=8.0", "earnings_days": None, "plan": plan})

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
            blocks.append(
                f"• {sym}({it.get('name', sym)})｜{action_tag}\n"
                f"  倉位：{plan['risk_tier']}｜{er_txt}｜{badge_str}\n"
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
    ok = _post_telegram_message(msg)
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
        if close_v > 0 and boll_mid > 0 and abs(close_v - boll_mid) / boll_mid <= 0.05:
            near_mid_pool.append(it)
    near_mid_pool.sort(
        key=lambda it: (1 if it.get("vcp_tight") else 0, float(it.get("rs_value") or 0.0)),
        reverse=True,
    )

    picks: list[tuple[dict, str, int | None]] = []
    picked_syms: set[str] = set()
    checked_risky: set[str] = set()

    for it in near_mid_pool:
        sym = normalize_ticker_for_yf(it.get("ticker", ""))
        if _is_earnings_risky(it):
            checked_risky.add(sym)
            continue
        picked_syms.add(sym)
        picks.append((it, "貼中軌可部署", _get_days(it)))
        break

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
        and float(it.get("total_score") or 0.0) >= 8.0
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
    parser.add_argument("--equity", type=float, default=400_000.0, help="總資產 (HKD)")
    parser.add_argument("--cash", type=float, default=220_000.0, help="可用現金 (HKD)")
    parser.add_argument("--refresh", action="store_true", help="先執行 daily_scanner --force --market ALL 更新全市場快取")
    parser.add_argument("--holdings-only", action="store_true", help="僅極速更新現有持倉與大市基準（約 3–5 秒）")
    parser.add_argument("--telegram", action="store_true", help="當持倉出現 🔴 紅燈／🟡 黃燈變化時自動推播 Telegram")
    parser.add_argument("--send-picks", action="store_true", help="連同現有快取內「每日雙引擎新波段精選（最多1-2隻）」一併推播至 Telegram")
    parser.add_argument("--force-telegram", action="store_true", help="強制發送持倉紅黃綠燈總覽與新波段精選至 Telegram（忽略去重）")
    parser.add_argument("--watch", action="store_true", help="啟動背景持倉紅黃綠燈定時巡檢（於交易時段自動刷新並去重推播）")
    parser.add_argument("--interval", type=int, default=1800, help="--watch 巡檢間隔秒數（預設 1800 秒 / 30 分鐘）")
    parser.add_argument("--no-earnings", action="store_true", help="略過 yfinance 美股財報日查詢")
    args = parser.parse_args(argv)

    if args.watch:
        print(f"[WATCH] 啟動持倉紅黃綠燈主動監察（每 {args.interval} 秒於開市時段極速巡檢現倉，出現紅/黃燈變動即推 Telegram；Ctrl+C 停止）")
        while True:
            now_dt = datetime.now(ZoneInfo("Asia/Hong_Kong"))
            now_hk = now_dt.strftime("%Y-%m-%d %H:%M HKT")
            if _is_any_market_watch_window(now_dt):
                try:
                    cache_data = refresh_holdings_only_cache()
                    send_holdings_traffic_light_telegram(cache_data, force_send=False, now_dt=now_dt)
                except Exception as exc:
                    print(f"[{now_hk}] [WARN] 持倉巡檢異常：{exc}")
            else:
                print(f"[{now_hk}] 非港美股交易巡檢時段，待命休眠 {args.interval}s...")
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
        equity_hkd=args.equity,
        cash_hkd=args.cash,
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
                equity_hkd=args.equity,
                cash_hkd=args.cash,
                check_earnings=not args.no_earnings,
                force_send=args.force_telegram,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
