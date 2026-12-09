# -*- coding: utf-8 -*-
"""
us_open_hunter.py - 美股開市首兩小時（09:30–11:30 ET / 冬令 22:30–00:30 HKT）5 日波段獵手
依據 502 隻美股近 60 日 15m 實測結論（PF 1.20–1.33, 勝率 55%–56.6%）：
1. 僅於美股開市首兩小時（09:30–11:30 ET，自動適應冬夏令）偵測放量初段突破
2. 條件：股價 >= $10、市值 >= $20億、升幅 +2%~+15%、RVOL >= 2.5x（可調）、成交額 >= $1,000萬、VWAP 乖離 0%~3.5%
3. 自動排除已持有倉位、核心 ETF 與未來 7 日內有財報之標的（防財報跳空雷）
4. 每日限推播最強前 2 隻至 Telegram，直接給出富途 Limit / Stop-Limit（5日波段 SL -7% / TP +10%~+15%）參數
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, time as dt_time
from zoneinfo import ZoneInfo

import requests

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

import daily_scanner as ds  # noqa: E402
from analyzer import normalize_ticker_for_yf  # noqa: E402
from hk_intraday_radar import DEFAULT_EQUITY_HKD, _post_telegram_message  # noqa: E402
from local_advisor import CORE_ETF_TICKERS, USD_TO_HKD, fetch_upcoming_earnings_days  # noqa: E402

US_TZ = ZoneInfo("America/New_York")
HK_TZ = ZoneInfo("Asia/Hong_Kong")

MIN_PRICE_USD = 10.0
MIN_MARKET_CAP_USD = 2_000_000_000
MIN_CHG_PCT = 2.0
MAX_CHG_PCT = 15.0
DEFAULT_MIN_RVOL = 2.5
TIER_A_MIN_RVOL = 3.0
MIN_TURNOVER_USD = 10_000_000
MAX_VWAP_DIFF_PCT = 3.5

STOP_LOSS_PCT = 7.0
STOP_LIMIT_BUFFER_PCT = 0.5
TP1_PCT = 10.0
TP2_PCT = 15.0
HOLD_TRADING_DAYS = 5
DEFAULT_MAX_DAILY_ALERTS = 2
EARNINGS_AVOID_DAYS = 7


def is_us_first2h_session(now_dt: datetime) -> bool:
    """判斷是否處於美股開市首兩小時窗口（09:30–11:30 ET，自動適應冬令 22:30–00:30 HKT / 夏令 21:30–23:30 HKT）"""
    et_dt = now_dt.astimezone(US_TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=HK_TZ).astimezone(US_TZ)
    if et_dt.weekday() >= 5:
        return False
    t = et_dt.time()
    return dt_time(9, 30) <= t <= dt_time(11, 30)


def _minutes_left_in_first2h(now_dt: datetime) -> int:
    et_dt = now_dt.astimezone(US_TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=HK_TZ).astimezone(US_TZ)
    cutoff = et_dt.replace(hour=11, minute=30, second=0, microsecond=0)
    return int((cutoff - et_dt).total_seconds() // 60)


def classify_us_tier(rvol_val: float, vwap_diff: float) -> tuple[str, float]:
    """依 RVOL 與 VWAP 乖離判定倉位分級（Tier A 10% / Tier B 5%）"""
    if rvol_val >= TIER_A_MIN_RVOL and 0.0 <= vwap_diff <= MAX_VWAP_DIFF_PCT:
        return "Tier A", 0.10
    if rvol_val >= 2.0 and 0.0 <= vwap_diff <= MAX_VWAP_DIFF_PCT:
        return "Tier B", 0.05
    return "Tier C", 0.0


ALLOWED_US_EXCHANGES = frozenset({"NYSE", "NASDAQ"})


def fetch_us_open_movers(min_rvol: float = DEFAULT_MIN_RVOL, max_scan: int = 100) -> list[dict]:
    """從 TradingView Scanner 抓取 NYSE/NASDAQ 美股開市高動能候選並過濾 VWAP 乖離 0%~3.5%"""
    url = "https://scanner.tradingview.com/america/scan"
    payload = {
        "filter": [
            {"left": "type", "operation": "equal", "right": "stock"},
            {"left": "close", "operation": "egreater", "right": MIN_PRICE_USD},
            {"left": "market_cap_basic", "operation": "egreater", "right": MIN_MARKET_CAP_USD},
            {"left": "change", "operation": "in_range", "right": [MIN_CHG_PCT, MAX_CHG_PCT]},
            {"left": "relative_volume_10d_calc", "operation": "egreater", "right": min_rvol},
            {"left": "Value.Traded", "operation": "egreater", "right": MIN_TURNOVER_USD},
        ],
        "options": {"lang": "zh"},
        "markets": ["america"],
        "symbols": {"query": {"types": []}, "tickers": []},
        "columns": [
            "name",
            "description",
            "close",
            "change",
            "relative_volume_10d_calc",
            "Value.Traded",
            "VWAP",
            "market_cap_basic",
            "exchange",
        ],
        "sort": {"sortBy": "relative_volume_10d_calc", "sortOrder": "desc"},
        "range": [0, max_scan],
    }

    resp = requests.post(
        url,
        json=payload,
        headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"},
        timeout=15,
    )
    resp.raise_for_status()
    rows = resp.json().get("data", [])

    held_us = {normalize_ticker_for_yf(t) for t in getattr(ds, "MY_HOLDINGS_US", [])}
    out: list[dict] = []

    for item in rows:
        raw_sym = str(item.get("s", ""))
        cols = item.get("d", [])
        if len(cols) < 7:
            continue
        code, name, close, chg, rvol, turnover, vwap = cols[:7]
        exch_raw = str(cols[8] if len(cols) > 8 and cols[8] else (raw_sym.split(":")[0] if ":" in raw_sym else "")).upper()
        if exch_raw and exch_raw not in ALLOWED_US_EXCHANGES:
            continue
        ticker = normalize_ticker_for_yf(raw_sym or str(code or ""))
        if not ticker or ticker in held_us or ticker in CORE_ETF_TICKERS:
            continue
        if close is None or vwap is None or float(vwap) <= 0 or float(close) < float(vwap):
            continue

        close_v = float(close)
        vwap_v = float(vwap)
        vwap_diff = round((close_v - vwap_v) / vwap_v * 100.0, 2)
        if not (0.0 <= vwap_diff <= MAX_VWAP_DIFF_PCT):
            continue

        rvol_v = round(float(rvol or 0.0), 2)
        tier_label, alloc = classify_us_tier(rvol_v, vwap_diff)
        if tier_label == "Tier C":
            continue

        out.append({
            "Ticker": ticker,
            "Name": str(name or ticker),
            "Close": round(close_v, 2),
            "Chg_Pct": round(float(chg or 0.0), 2),
            "RVOL": rvol_v,
            "VWAP": round(vwap_v, 2),
            "VWAP_Diff_Pct": vwap_diff,
            "Turnover_M": round(float(turnover or 0.0) / 1_000_000.0, 1),
            "Signal_Tier": tier_label,
            "Alloc": alloc,
        })

    out.sort(key=lambda x: (-x["RVOL"], x["VWAP_Diff_Pct"]))
    return out


def filter_candidates_with_earnings(
    candidates: list[dict],
    check_earnings: bool = True,
    now_dt: datetime | None = None,
    max_pick: int = DEFAULT_MAX_DAILY_ALERTS,
) -> tuple[list[dict], list[str]]:
    """過濾 7 日內財報股，並保留最強前 max_pick 隻"""
    picked: list[dict] = []
    skipped_reasons: list[str] = []

    for item in candidates:
        if len(picked) >= max_pick:
            break
        tk = item["Ticker"]
        days_to_er = fetch_upcoming_earnings_days(tk, now_dt=now_dt) if check_earnings else None
        if days_to_er is not None and -1 <= days_to_er <= EARNINGS_AVOID_DAYS:
            skipped_reasons.append(f"{tk}（距財報 {days_to_er} 日，自動避雷）")
            continue
        item_copy = dict(item)
        item_copy["Earnings_Days"] = days_to_er
        picked.append(item_copy)

    return picked, skipped_reasons


def build_us_swing_telegram_message(
    picked: list[dict],
    now_dt: datetime,
    equity_hkd: float = DEFAULT_EQUITY_HKD,
) -> str:
    """組裝美股開市首兩小時 5 日短波段 Telegram 行動卡"""
    hk_dt = now_dt.astimezone(HK_TZ) if now_dt.tzinfo else now_dt.replace(tzinfo=HK_TZ)
    et_dt = hk_dt.astimezone(US_TZ)
    if et_dt.time() < dt_time(9, 30):
        win_note = "尚未開市（盤前預覽模式；首2H窗口為 09:30–11:30 ET）"
    else:
        mins_left = _minutes_left_in_first2h(hk_dt)
        win_note = f"首2H窗口餘 {mins_left} 分鐘（09:30–11:30 ET）" if mins_left > 0 else "已過首2H窗口（09:30–11:30 ET）"

    lines = [
        "【🦅 美股開市首2H｜5日短波段買入訊號（非即日平倉）】",
        f"⚡ 時間：{hk_dt.strftime('%Y-%m-%d %H:%M HKT')}（美東 {et_dt.strftime('%H:%M ET')}）",
        f"⏱️ {win_note}",
        "────────────────────",
    ]

    for row in picked:
        px = float(row["Close"])
        alloc = float(row.get("Alloc") or 0.05)
        pos_usd = (equity_hkd * alloc) / USD_TO_HKD
        shares = max(1, int(pos_usd // px))
        actual_usd = shares * px
        sl_trig = round(px * (1.0 - STOP_LOSS_PCT / 100.0), 2)
        sl_lim = round(px * (1.0 - (STOP_LOSS_PCT + STOP_LIMIT_BUFFER_PCT) / 100.0), 2)
        tp1 = round(px * (1.0 + TP1_PCT / 100.0), 2)
        tp2 = round(px * (1.0 + TP2_PCT / 100.0), 2)
        er_days = row.get("Earnings_Days")
        er_text = f"距財報 {er_days} 日" if er_days is not None else "財報日安全/未定"

        lines.append(
            f"• {row['Ticker']} ({row['Name']})｜現價 ${px:.2f} ({row['Chg_Pct']:+.2f}%)\n"
            f"  {row['Signal_Tier']} ({int(alloc*100)}%倉)｜RVOL {row['RVOL']:.2f}x｜VWAP乖離 {row['VWAP_Diff_Pct']:+.2f}%｜{er_text}\n"
            f"  買入：{shares} 股（約 US${actual_usd:,.0f}）｜Limit ${px:.2f} GTC（可選盤前盤後）\n"
            f"  止蝕：Stop-Limit 觸發 ${sl_trig:.2f} / 限價 ${sl_lim:.2f} (-{STOP_LOSS_PCT:.0f}%)｜GTC【嚴禁夜盤】\n"
            f"  止賺：Limit ${tp1:.2f} (+{TP1_PCT:.0f}%) / ${tp2:.2f} (+{TP2_PCT:.0f}%)｜GTC【必選盤前盤後+夜盤】"
        )

    lines.append("────────────────────")
    lines.append(f"波段紀律：首日跌穿VWAP勿急斬，給予 {HOLD_TRADING_DAYS} 個交易日行出波段；第5日未觸發SL/TP於收市前平倉。")
    return "\n".join(lines)


def run_once(
    equity_hkd: float = DEFAULT_EQUITY_HKD,
    min_rvol: float = DEFAULT_MIN_RVOL,
    max_daily: int = DEFAULT_MAX_DAILY_ALERTS,
    check_earnings: bool = True,
    send_telegram: bool = True,
    force_scan: bool = False,
) -> list[dict]:
    now_dt = datetime.now(HK_TZ)
    et_dt = now_dt.astimezone(US_TZ)
    in_window = is_us_first2h_session(now_dt)

    if not in_window and not force_scan:
        print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')} / {et_dt.strftime('%H:%M ET')}] 非美股開市首兩小時（09:30–11:30 ET），略過掃描。")
        return []

    raw_candidates = fetch_us_open_movers(min_rvol=min_rvol)
    picked, skipped = filter_candidates_with_earnings(
        raw_candidates,
        check_earnings=check_earnings,
        now_dt=now_dt,
        max_pick=max_daily,
    )
    if skipped:
        print(f"[INFO] 財報排雷已跳過：{', '.join(skipped)}")

    if not picked:
        print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] 暫無符合美股開市首2H條件之標的。")
        return []

    msg = build_us_swing_telegram_message(picked, now_dt=now_dt, equity_hkd=equity_hkd)
    print("\n" + msg)
    if send_telegram:
        _post_telegram_message(msg)
    return picked


def run_local_loop(
    interval_seconds: int = 120,
    equity_hkd: float = DEFAULT_EQUITY_HKD,
    min_rvol: float = DEFAULT_MIN_RVOL,
    max_daily: int = DEFAULT_MAX_DAILY_ALERTS,
    check_earnings: bool = True,
    max_cycles: int = 0,
) -> None:
    """本機美股開市首兩小時輪詢（每日最多推播 max_daily 隻，同日不重複通知）"""
    alerted_by_day: dict[str, set[str]] = {}
    cycle = 0
    print(
        f"[LOOP] 啟動美股開市首2H 5日波段獵手（每 {interval_seconds}s 掃描｜09:30–11:30 ET｜"
        f"RVOL>={min_rvol:.1f}x｜每日上限 {max_daily} 隻｜總資產 HK${equity_hkd:,.0f}；Ctrl+C 停止）"
    )

    while max_cycles <= 0 or cycle < max_cycles:
        cycle += 1
        now_dt = datetime.now(HK_TZ)
        et_dt = now_dt.astimezone(US_TZ)
        et_day = et_dt.strftime("%Y-%m-%d")
        sent_today = alerted_by_day.setdefault(et_day, set())

        if not is_us_first2h_session(now_dt):
            print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')} / {et_dt.strftime('%H:%M ET')}] 非美股首2H窗口（09:30–11:30 ET），待命 {interval_seconds}s...")
        elif len(sent_today) >= max_daily:
            print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] 今日（{et_day} ET）已達到 {max_daily} 隻推播上限（{sorted(sent_today)}），今日不再追單。")
        else:
            try:
                raw_candidates = fetch_us_open_movers(min_rvol=min_rvol)
                unseen = [c for c in raw_candidates if c["Ticker"] not in sent_today]
                remaining_slots = max_daily - len(sent_today)
                picked, skipped = filter_candidates_with_earnings(
                    unseen,
                    check_earnings=check_earnings,
                    now_dt=now_dt,
                    max_pick=remaining_slots,
                )
                if skipped:
                    print(f"[{now_dt.strftime('%H:%M HKT')}] 財報排雷跳過：{', '.join(skipped)}")
                if picked:
                    msg = build_us_swing_telegram_message(picked, now_dt=now_dt, equity_hkd=equity_hkd)
                    if _post_telegram_message(msg):
                        for item in picked:
                            sent_today.add(item["Ticker"])
                        print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] 已推播 {[p['Ticker'] for p in picked]}（今日累計 {len(sent_today)}/{max_daily}）")
                else:
                    print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] 首2H掃描完成：暫無新增達標標的（今日已推 {len(sent_today)}/{max_daily}）")
            except Exception as exc:
                print(f"[{now_dt.strftime('%Y-%m-%d %H:%M HKT')}] [WARN] 輪詢掃描異常：{exc}")

        if max_cycles > 0 and cycle >= max_cycles:
            break
        time.sleep(max(15, interval_seconds))


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description="美股開市首兩小時 5 日波段獵手")
    parser.add_argument("--loop", action="store_true", help="啟動持續輪詢模式（僅於美股 09:30–11:30 ET 掃描）")
    parser.add_argument("--interval", type=int, default=120, help="輪詢間隔秒數（預設 120 秒）")
    parser.add_argument("--equity", type=float, default=DEFAULT_EQUITY_HKD, help="總資產 HKD（預設 400000）")
    parser.add_argument("--min-rvol", type=float, default=DEFAULT_MIN_RVOL, help="最低量比門檻（預設 2.5）")
    parser.add_argument("--max-daily", type=int, default=DEFAULT_MAX_DAILY_ALERTS, help="每日最多推播隻數（預設 2）")
    parser.add_argument("--no-earnings", action="store_true", help="略過 yfinance 財報日排雷")
    parser.add_argument("--force", action="store_true", help="單次模式強制立即掃描測試（不限時段）")
    parser.add_argument("--no-telegram", action="store_true", help="僅終端預覽不發送 Telegram")
    args = parser.parse_args(argv)

    if args.loop:
        run_local_loop(
            interval_seconds=args.interval,
            equity_hkd=args.equity,
            min_rvol=args.min_rvol,
            max_daily=args.max_daily,
            check_earnings=not args.no_earnings,
        )
    else:
        run_once(
            equity_hkd=args.equity,
            min_rvol=args.min_rvol,
            max_daily=args.max_daily,
            check_earnings=not args.no_earnings,
            send_telegram=not args.no_telegram,
            force_scan=args.force,
        )


if __name__ == "__main__":
    main()
